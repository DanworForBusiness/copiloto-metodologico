"""cartelera_service.py — reglas de negocio de CARTELERA VIRTUAL (Capital Humano): ediciones mensuales, secciones y contenidos, proyectos del
mes, programación y publicación, cumpleaños y contenido institucional.

Decisiones ratificadas que gobiernan este módulo (ver `_handoffs/CARTELERA_VIRTUAL_DECISIONES_20261125.md`, sección R):
  - F1  administra quien está admitido a Capital Humano (MISMA frontera que Staffing); sin allowlists ni roles nuevos.
  - F3  publicación inmediata o programada; la VISIBILIDAD se resuelve SIEMPRE acá (servidor), con la hora corporativa de Buenos Aires y
        persistencia en UTC.
  - F6  la publicación EFECTIVA (inmediata o al vencer la programación) dispara el aviso por correo del servicio existente del Hub, con clave
        idempotente; el disparo no depende de que alguien visite la cartelera (lo ejecuta el programador del proceso, ver `run_due`).
  - F8  el proyecto del mes se identifica desde las fuentes gobernadas de Operaciones (id + nombre de proyecto y cliente); el texto editorial
        es libre. No se guardan datos comerciales, contractuales ni financieros.
  - F4  cumpleaños propios de la Cartelera: día y mes (nunca el año), autorización de publicación y ocultamiento.
  - F5  recursos documentales (imágenes, flyers, fotos de la galería): SharePoint es la fuente de verdad. Hasta verificar el acceso a la carpeta
        NO se simula esa integración: los campos de recursos se muestran como pendientes. El ORGANIGRAMA no es un documento: como en la app
        original, es contenido estructurado (cajas Persona / Área / Puesto que dependen unas de otras) que Capital Humano administra acá.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timezone

from webapp.services import cartelera_media as media, cartelera_repository as repo, cartelera_rich as rich
from webapp.services.busqueda_repository import BUSINESS_TZ

MONTHS = ("Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre")

# Secciones de cada edición (orden por defecto). `kind`: general (ítems con título, texto y enlace) · projects (proyectos del mes) ·
# birthdays (calendario automático, sin ítems) · links (ítems + accesos directos globales, siempre al final).
SECTIONS = (
    {"key": "comunicados", "title": "Nota principal", "kind": "general"},          # clave histórica: solo cambia el título visible
    {"key": "proyectos", "title": "Novedades de proyectos", "kind": "projects"},
    {"key": "bienestar", "title": "Bienestar y calidad de vida", "kind": "general"},
    {"key": "aprendizaje", "title": "Aprendizaje e innovación", "kind": "general"},
    {"key": "cumpleanos", "title": "Cumpleaños del mes", "kind": "birthdays"},
    {"key": "otros", "title": "Otros contenidos de interés", "kind": "general"},
    {"key": "beneficios", "title": "Beneficios e información útil", "kind": "links"},
)
SECTION_BY_KEY = {s["key"]: s for s in SECTIONS}

STATE_LABELS = {"draft": "Borrador", "scheduled": "Programada", "published": "Publicada", "withdrawn": "Retirada"}
GENERAL_FIELDS = ("title", "body", "link", "link_label", "image")          # image = id del servicio multimedia (opcional)
# + `body_rich` (opcional): cuerpo con formato básico como bloques constreñidos (`cartelera_rich`); `body` se DERIVA de él en el servidor.
# Distribución horizontal: un contenido general puede llevar `"beside": True` = «a la derecha del anterior». Es preferencia de composición:
# solo aplica en secciones SIN ancho completo (ahí la sección pasa a ocupar la fila y sus contenidos van en dos columnas); con ancho completo
# se ignora pero se conserva. Efectiva solo si hay un anterior que no esté ya a la derecha (`beside_layout`).


def beside_layout(items: list[dict]) -> list[str]:
    """Posición de cada contenido en la distribución de dos columnas: "full" (fila completa), "left" (izquierda de un par) o "right"."""
    eff = []
    for i, it in enumerate(items or []):
        eff.append(bool(it.get("beside")) and i > 0 and not eff[i - 1])
    return ["right" if e else ("left" if i + 1 < len(eff) and eff[i + 1] else "full") for i, e in enumerate(eff)]
# Tamaño de PRESENTACIÓN de la imagen de un contenido general (`image_scale`, % del tamaño de siempre): solo se guarda si es menor a 100.
# El archivo nunca cambia: la escala es una preferencia visual que el portal aplica con CSS (mismas reglas en edición, vista previa y portal).
IMAGE_SCALE_MIN, IMAGE_SCALE_STEP = 30, 5
IMAGE_MAX_HEIGHT = 520                                                     # alto máximo de siempre de `.item-img` (cartelera_portal.css)
# Distribución de la sección de proyectos (`layout`): ausente = automática (la de siempre); "balanced" = filas parejas de hasta 3 tiles
# que ocupan todo el ancho; "2" / "3" = columnas fijas. En pantallas chicas siempre se apila.
PROJECT_LAYOUTS = {"balanced": "Equilibrada", "2": "2 por fila", "3": "3 por fila"}


def image_scale(value) -> int:
    """Escala válida (30–100, de a 5); cualquier otro valor → 100 (tamaño de siempre)."""
    try:
        v = int(round(float(value) / IMAGE_SCALE_STEP) * IMAGE_SCALE_STEP)
    except (TypeError, ValueError):
        return 100
    return v if IMAGE_SCALE_MIN <= v <= 100 else 100


def _image_scale_field(row: dict, image: str) -> dict:
    v = image_scale(row.get("image_scale")) if image else 100
    return {"image_scale": v} if v < 100 else {}


def image_figure(item: dict) -> dict:
    """Presentación de la imagen de un contenido: escala y dimensiones de la representación `display` (para que el contenedor mida lo mismo
    que la imagen escalada, sin bandas vacías). Sin escala (o sin metadatos) → presentación de siempre."""
    s = image_scale(item.get("image_scale")) if item.get("image") else 100
    dims = media.display_dims(item["image"]) if item.get("image") else None
    if s >= 100 or not dims:
        return {"scale": 100, "style": ""}
    w, h = dims
    return {"scale": s, "style": f"--s:{s / 100:.2f};--ar:{w / h:.4f};--nw:{w}"}


def project_layout(value) -> str:
    return value if value in PROJECT_LAYOUTS else ""


def balanced_spans(n: int) -> list[int]:
    """Equilibrada: filas parejas de hasta 3 (4 → 2+2, 5 → 3+2, 7 → 3+2+2, 8 → 3+3+2) sobre una grilla de 6 columnas: cada tile ocupa
    6 / (tiles de su fila), así ocupan todo el ancho. Espejo de `balancedSpans` en `cartelera_canvas.js`."""
    if n <= 0:
        return []
    rows = -(-n // 3)
    base, extra = divmod(n, rows)
    sizes = [base + 1] * extra + [base] * (rows - extra)
    return [6 // k for k in sizes for _ in range(k)]


PROJECT_FIELDS = ("project_id", "project_name", "client_name", "kind", "service", "tech", "body", "team", "thanks", "link")
_MONTH = re.compile(r"^(20\d{2})-(0[1-9]|1[0-2])$")
_URL = re.compile(r"^https://[^\s<>\"]+$")
MAX_TEXT = 4000


class CarteleraValidationError(ValueError):
    """Dato inválido: el mensaje es apto para mostrar."""


# ── tiempo ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def local_input_to_utc(value: str) -> datetime:
    """`datetime-local` del formulario (hora de Buenos Aires) → instante UTC."""
    try:
        naive = datetime.fromisoformat(str(value).strip())
    except ValueError:
        raise CarteleraValidationError("Ingresá una fecha y hora de publicación válidas.") from None
    return naive.replace(tzinfo=BUSINESS_TZ).astimezone(timezone.utc)


def fmt_local(value: str | datetime | None, *, with_time: bool = True) -> str:
    dt = parse_utc(value) if isinstance(value, str) or value is None else value
    if dt is None:
        return ""
    local = dt.astimezone(BUSINESS_TZ)
    return local.strftime("%d/%m/%Y %H:%M" if with_time else "%d/%m/%Y")


def to_local_input(value: str | None) -> str:
    dt = parse_utc(value)
    return dt.astimezone(BUSINESS_TZ).strftime("%Y-%m-%dT%H:%M") if dt else ""


def month_key(d: date | None = None) -> str:
    d = d or now_utc().astimezone(BUSINESS_TZ).date()
    return f"{d.year}-{d.month:02d}"


def month_label(key: str) -> str:
    m = _MONTH.match(key or "")
    return f"{MONTHS[int(m.group(2)) - 1]} {m.group(1)}" if m else key


def shift_month(key: str, delta: int) -> str:
    y, m = int(key[:4]), int(key[5:7])
    total = y * 12 + (m - 1) + delta
    return f"{total // 12}-{total % 12 + 1:02d}"


# ── validación de texto ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def _text(value, *, limit: int = MAX_TEXT) -> str:
    text = str(value or "").replace("\r\n", "\n").strip()
    if len(text) > limit:
        raise CarteleraValidationError(f"Un texto supera el máximo de {limit} caracteres.")
    return text


def _url(value) -> str:
    url = str(value or "").strip()
    if url and not _URL.match(url):
        raise CarteleraValidationError("Los enlaces tienen que empezar con https://")
    return url


# ── ediciones ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def effective_state(edition: dict, now: datetime | None = None) -> str:
    """Estado tal como lo ve el lector: una programada vencida YA está publicada (aunque el programador todavía no la haya consolidado)."""
    state = edition.get("state", "draft")
    if state == "scheduled":
        due = parse_utc(edition.get("publish_at"))
        if due and due <= (now or now_utc()):
            return "published"
    return state


def is_visible(edition: dict, now: datetime | None = None) -> bool:
    return effective_state(edition, now) == "published"


def _blank_sections() -> list[dict]:
    return [{"key": s["key"], "items": []} for s in SECTIONS]


def normalize_sections(sections) -> list[dict]:
    """Orden guardado + secciones nuevas al final de las generales; «links» siempre última; claves desconocidas descartadas."""
    seen, out = set(), []
    for sec in sections or []:
        key = (sec or {}).get("key")
        if key in SECTION_BY_KEY and key not in seen:
            seen.add(key)
            out.append({"key": key, "items": list(sec.get("items") or []), "wide": bool(sec.get("wide")),
                        **({"layout": sec["layout"]} if project_layout(sec.get("layout")) else {})})
    for s in SECTIONS:
        if s["key"] not in seen:
            out.append({"key": s["key"], "items": [], "wide": False})
    out.sort(key=lambda s: SECTION_BY_KEY[s["key"]]["kind"] == "links")
    return out


def list_editions() -> list[dict]:
    return sorted(repo.list_all("editions"), key=lambda e: e.get("id", ""), reverse=True)


def get_edition(month: str) -> dict | None:
    edition = repo.get("editions", month)
    if edition:
        edition["sections"] = normalize_sections(edition.get("sections"))
    return edition


EDIT_ACTION = "Editó el contenido"
_EDIT_COALESCE_SECONDS = 30 * 60


def _history(edition: dict | None, actor: str, action: str) -> list[dict]:
    """Historial de la edición. Los guardados de contenido sucesivos de la MISMA persona dentro de 30 minutos se agrupan en una sola entrada
    (se actualiza su hora y se cuenta cuántos fueron): el historial muestra hitos legibles, no cada clic en «Guardar»."""
    history = list((edition or {}).get("history") or [])
    now = repo.now_iso()
    if action == EDIT_ACTION and history:
        last = history[-1]
        last_at = parse_utc(last.get("at"))
        if (last.get("action") == EDIT_ACTION and last.get("actor") == actor and last_at
                and (now_utc() - last_at).total_seconds() <= _EDIT_COALESCE_SECONDS):
            history[-1] = {**last, "at": now, "count": int(last.get("count") or 1) + 1}
            return history[-100:]
    return [*history, {"at": now, "actor": actor, "action": action}][-100:]


def create_edition(month: str, actor: str, *, copy_previous: bool) -> dict:
    if not _MONTH.match(month or ""):
        raise CarteleraValidationError("Elegí un mes válido.")
    if repo.get("editions", month):
        raise CarteleraValidationError(f"Ya existe la edición de {month_label(month)}.")
    sections = _blank_sections()
    source = None
    if copy_previous:
        previous = [e for e in list_editions() if e["id"] < month]
        if previous:
            source = previous[0]
            sections = [{"key": s["key"], "wide": s.get("wide", False),
                         "items": [{**{k: it.get(k, "") for k in GENERAL_FIELDS}, **({"beside": True} if it.get("beside") else {}),
                                    "id": uuid.uuid4().hex[:12]}
                                   for it in s.get("items") or []] if SECTION_BY_KEY[s["key"]]["kind"] in ("general", "links") else []}
                        for s in normalize_sections(source.get("sections"))]
    fields = {"month": month, "title": "", "subtitle": "", "state": "draft", "publish_at": None, "published_at": None,
              "sections": sections, "history": _history(None, actor, "Creó la edición" + (f" a partir de {month_label(source['id'])}" if source else ""))}
    return repo.save("editions", month, fields, expected_revision=None)


# Textos editoriales de Inicio que NO salen de Novedades (el del tile Novedades es el título de portada): mensaje que acompaña al saludo del
# tile de bienvenida y bajadas de los tiles Comunidad y Nosotros. Viven en `edition["home"]`; ausentes o vacíos ⇒ estos predeterminados.
HOME_DEFAULTS = {"welcome": "Esto es lo que está pasando en Danwor.",
                 "community": "celebraciones, reconocimientos, proyectos e ideas.",
                 "about": "Nuestra misión, visión y valores."}
HOME_LIMIT = 160


def home_text(edition: dict | None, key: str) -> str:
    return str(((edition or {}).get("home") or {}).get(key) or "").strip() or HOME_DEFAULTS[key]


def _clean_home(home, clip=None) -> dict:
    clip = clip or (lambda v: _text(v, limit=HOME_LIMIT))
    return {k: clip(home.get(k)) for k in HOME_DEFAULTS if isinstance(home, dict) and k in home}


# Nosotros por edición: HERENCIA del contenido institucional («Nosotros y galería») con personalización opcional. `edition["about"]` guarda
# SOLO lo personalizado: {"title"?, "intro"?, "mission"?, "vision"?, "values_intro"?, "values"?: {clave: {"title"?, "text"?}}}. Los valores se
# identifican por su NOMBRE institucional normalizado (no por posición): si el institucional se renombra o se quita, la personalización deja de
# aplicarse y vuelve a heredarse. Vacío o igual al institucional ⇒ no se guarda (hereda). Organigrama, galería y enlaces: siempre globales.
ABOUT_TITLE = "Misión, visión y valores"
ABOUT_FIELDS = ("title", "intro", "mission", "vision", "values_intro")
ABOUT_LIMITS = {"title": 120, "intro": 1500, "mission": 1500, "vision": 1500, "values_intro": 1500, "value_title": 80, "value_text": 1200}


def value_key(title: str) -> str:
    return re.sub(r"\s+", " ", str(title or "").strip().lower())


def _norm(value) -> str:
    return str(value or "").replace("\r\n", "\n").strip()


def _about_base(inst: dict | None = None) -> dict:
    inst = inst or institutional()
    return {"title": ABOUT_TITLE, **{k: _norm(inst.get(k)) for k in ABOUT_FIELDS if k != "title"}}


def about_view(edition: dict | None) -> dict:
    """Nosotros tal como lo ve ESTA edición: cada texto es el personalizado (si existe) o el institucional vigente; `custom` marca qué se
    personalizó y `base` trae el institucional (el lienzo lo usa para marcar y restablecer)."""
    inst = institutional()
    base, ov = _about_base(inst), (edition or {}).get("about") or {}
    fields = {k: (_norm(ov.get(k)) or base[k]) for k in ABOUT_FIELDS}
    custom = {k for k in ABOUT_FIELDS if _norm(ov.get(k))}
    vov = ov.get("values") or {}
    values = []
    for v in inst.get("values") or []:
        key = value_key(v.get("title"))
        o = vov.get(key) or {}
        t, x = _norm(o.get("title")), _norm(o.get("text"))
        values.append({"key": key, "title": t or v.get("title", ""), "text": x or v.get("text", ""),
                       "base_title": _norm(v.get("title")), "base_text": _norm(v.get("text")), "custom_title": bool(t), "custom_text": bool(x)})
    return {"fields": fields, "base": base, "custom": custom, "values": values}


def _clean_about(about, clip=None) -> dict:
    """Solo personalizaciones válidas: campos conocidos, distintos del institucional vigente y no vacíos; valores que existen hoy."""
    if not isinstance(about, dict):
        return {}
    clip = clip or (lambda v, n: _text(v, limit=n))
    inst = institutional()
    base = _about_base(inst)
    out: dict = {}
    for k in ABOUT_FIELDS:
        val = _norm(clip(about.get(k), ABOUT_LIMITS[k])) if k in about else ""
        if val and val != base[k]:
            out[k] = val
    current = {value_key(v.get("title")): v for v in inst.get("values") or []}
    raw_values = about.get("values") if isinstance(about.get("values"), dict) else {}
    values = {}
    for key, o in raw_values.items():
        v = current.get(value_key(key))
        if v is None or not isinstance(o, dict):
            continue
        entry = {}
        for f, lim in (("title", "value_title"), ("text", "value_text")):
            val = _norm(clip(o.get(f), ABOUT_LIMITS[lim])) if f in o else ""
            if val and val != _norm(v.get(f)):
                entry[f] = val
        if entry:
            values[value_key(key)] = entry
    if values:
        out["values"] = values
    return out


def copy_edition(source_month: str, month: str, actor: str) -> dict:
    """Copia una edición como BORRADOR nuevo del mes `month`: conserva portada y contenidos (ítems y proyectos con ids nuevos, orden y ancho),
    nunca el estado de publicación, la programación, el aviso enviado ni el historial de la original."""
    if not _MONTH.match(month or ""):
        raise CarteleraValidationError("Elegí un mes válido.")
    source = get_edition(source_month)
    if source is None:
        raise repo.CarteleraNotFoundError(source_month)
    if repo.get("editions", month):
        raise CarteleraValidationError(f"Ya existe la edición de {month_label(month)}.")
    sections = [{"key": s["key"], "wide": bool(s.get("wide")), **({"layout": s["layout"]} if project_layout(s.get("layout")) else {}),
                 "items": [{**{k: v for k, v in it.items() if k != "id"}, "id": uuid.uuid4().hex[:12]} for it in s.get("items") or []]}
                for s in source["sections"]]
    fields = {"month": month, "title": source.get("title", ""), "subtitle": source.get("subtitle", ""), "state": "draft",
              "publish_at": None, "published_at": None, "sections": sections, "copied_from": source_month,
              "home": dict(source.get("home") or {}),
              "about": json.loads(json.dumps(source.get("about") or {})),
              "cover_image": source.get("cover_image") or "",                       # misma imagen (referencia compartida, no se duplica)          # solo personalizaciones: lo demás sigue heredándose
              "history": _history(None, actor, f"Creó la edición como copia de {month_label(source_month)}")}
    return repo.save("editions", month, fields, expected_revision=None)


def next_free_month() -> str:
    """Próximo período sin edición a partir del mes en curso (propuesta por defecto para crear o copiar; cualquier otro mes libre es válido)."""
    existing = {e["id"] for e in list_editions()}
    month = month_key()
    while month in existing:
        month = shift_month(month, 1)
    return month


def _items_from_form(kind: str, rows: list[dict]) -> list[dict]:
    items = []
    for row in rows:
        if kind == "projects":
            item = {k: _text(row.get(k), limit=MAX_TEXT if k == "body" else 300) for k in PROJECT_FIELDS if k != "link"}
            item["link"] = _url(row.get("link"))
            item["kind"] = "fin" if item.get("kind") == "fin" else "inicio"
            if not (item["project_id"] and item["project_name"]):
                raise CarteleraValidationError("Cada proyecto del mes tiene que elegirse desde Operaciones.")
        else:
            item = {"title": _text(row.get("title"), limit=200), **_general_body(row),
                    "link": _url(row.get("link")), "link_label": _text(row.get("link_label"), limit=120),
                    "image": media_ref(row.get("image"))}
            item.update(_image_scale_field(row, item["image"]))
            if not (item["title"] or item["body"]):
                continue                                                  # fila vacía: se descarta, no es un error
            if row.get("beside") is True:                                 # «a la derecha del anterior» (solo se guarda si está activo)
                item["beside"] = True
        item["id"] = str(row.get("id") or uuid.uuid4().hex[:12])[:24]
        items.append(item)
    return items


def _layout_field(meta: dict, sec: dict) -> dict:
    """Distribución elegida para la sección de proyectos (solo si no es la automática)."""
    v = project_layout(sec.get("layout")) if meta["kind"] == "projects" else ""
    return {"layout": v} if v else {}


def _general_body(row: dict) -> dict:
    """Cuerpo de un contenido general. Con `body_rich` (lista), el texto plano se DERIVA de ese mismo contenido (el `body` recibido se ignora:
    una sola fuente de verdad); sin formato efectivo se guarda solo `body`, igual que un artículo histórico. Sin `body_rich`, como siempre."""
    if not isinstance(row.get("body_rich"), list):
        return {"body": _text(row.get("body"))}
    try:
        blocks = rich.clean(row["body_rich"])
    except rich.RichLimitError as exc:
        raise CarteleraValidationError(str(exc)) from exc
    if rich.text_length(blocks) > MAX_TEXT:
        raise CarteleraValidationError(f"Un texto supera el máximo de {MAX_TEXT} caracteres.")
    body = rich.plain(blocks)
    return {"body": body} if rich.is_plain(blocks) else {"body": body, "body_rich": blocks}


def _draft_general_body(row: dict, clip) -> dict:
    """`_general_body` sin validar (borradores recuperados): recorta en lugar de rechazar."""
    blocks = rich.clean(row.get("body_rich"), strict=False)
    if blocks is None:
        return {"body": clip(row.get("body"))}
    body = clip(rich.plain(blocks))
    return {"body": body} if rich.is_plain(blocks) else {"body": body, "body_rich": blocks}


def save_content(month: str, revision: int, *, title: str, subtitle: str, sections: list[dict], actor: str, home: dict | None = None,
                 about: dict | None = None, cover: str | None = None) -> dict:
    """Guarda portada, textos de Inicio (`home`, si vienen) y secciones (orden, ancho e ítems). No cambia el estado de publicación."""
    edition = get_edition(month)
    if edition is None:
        raise repo.CarteleraNotFoundError(month)
    fields = {**_clean_content(title, subtitle, sections, home, edition, about, cover), "history": _history(edition, actor, EDIT_ACTION)}
    return repo.save("editions", month, fields, expected_revision=revision)


def _clean_content(title: str, subtitle: str, sections: list[dict], home: dict | None = None, edition: dict | None = None,
                   about: dict | None = None, cover: str | None = None) -> dict:
    clean = []
    for sec in sections:
        meta = SECTION_BY_KEY.get(sec.get("key"))
        if not meta:
            continue
        items = [] if meta["kind"] == "birthdays" else _items_from_form(meta["kind"], sec.get("items") or [])
        clean.append({"key": meta["key"], "wide": bool(sec.get("wide")) and meta["kind"] == "general", "items": items,
                      **_layout_field(meta, sec)})
    out = {"title": _text(title, limit=160), "subtitle": _text(subtitle, limit=300), "sections": normalize_sections(clean)}
    if home is not None:                                                    # sin `home` (p. ej. modo Ordenar) se conserva el guardado
        out["home"] = {**((edition or {}).get("home") or {}), **_clean_home(home)}
    if about is not None:                                                   # el lienzo envía TODAS las personalizaciones vigentes de Nosotros
        out["about"] = _clean_about(about)
    if cover is not None:                                                   # imagen de portada (servicio multimedia); "" = sin portada
        out["cover_image"] = media_ref(cover)
    return out


def draft_edition(month: str, *, title: str, subtitle: str, sections: list[dict], home: dict | None = None,
                  about: dict | None = None, cover: str | None = None) -> dict:
    """Edición con el borrador del lienzo SIN validar (para volver a dibujarlo en modo edición, p. ej. al recuperar cambios locales): los
    textos se recortan y se escapan al renderizar; los enlaces inválidos se conservan para que el editor los marque. Nunca se persiste."""
    edition = get_edition(month)
    if edition is None:
        raise repo.CarteleraNotFoundError(month)
    clip = lambda v, n=MAX_TEXT: str(v or "")[:n]                                          # noqa: E731
    clean = []
    for sec in sections or []:
        meta = SECTION_BY_KEY.get((sec or {}).get("key"))
        if not meta:
            continue
        fields = PROJECT_FIELDS if meta["kind"] == "projects" else GENERAL_FIELDS
        items = [] if meta["kind"] == "birthdays" else [
            {**{k: clip(row.get(k)) for k in fields}, "id": clip(row.get("id"), 24) or uuid.uuid4().hex[:12],
             **(_draft_general_body(row, clip) if meta["kind"] != "projects" else {}),
             **(_image_scale_field(row, clip(row.get("image"))) if meta["kind"] != "projects" else {}),
             **({"beside": True} if meta["kind"] != "projects" and row.get("beside") is True else {})}
            for row in (sec.get("items") or []) if isinstance(row, dict)]
        clean.append({"key": meta["key"], "wide": bool(sec.get("wide")) and meta["kind"] == "general", "items": items,
                      **_layout_field(meta, sec)})
    draft = {**edition, "title": clip(title, 160), "subtitle": clip(subtitle, 300), "sections": normalize_sections(clean)}
    if home is not None:
        draft["home"] = {**(edition.get("home") or {}), **_clean_home(home, lambda v: clip(v, HOME_LIMIT))}
    if about is not None:
        draft["about"] = _clean_about(about, lambda v, n: clip(v, n))
    if cover is not None:
        draft["cover_image"] = media_ref(cover)
    return draft


def preview_edition(month: str, *, title: str, subtitle: str, sections: list[dict], home: dict | None = None,
                    about: dict | None = None, cover: str | None = None) -> dict:
    """Edición tal como quedaría con el contenido EN PANTALLA del editor (sin guardar): MISMA validación que `save_content`, nada se persiste.
    Conserva estado y fechas de la guardada: la vista previa nunca cambia qué ven los colaboradores."""
    edition = get_edition(month)
    if edition is None:
        raise repo.CarteleraNotFoundError(month)
    return {**edition, **_clean_content(title, subtitle, sections, home, edition, about, cover)}


# Portada del CORREO de la edición (pieza gráfica terminada que entrega Capital Humano): es TODO el contenido visual del aviso por correo. Se
# confirma (ratifica o reemplaza) en el mismo paso de «Publicar ahora» / «Programar». Es independiente de la imagen del banner del portal
# (`cover_image`): misma carga y mismo servicio multimedia, otro uso. Sin portada confirmada no se publica ni se programa.
def mail_cover_ref(value) -> str:
    """Imagen válida para la portada del correo: existe en el servicio multimedia y es editorial de Novedades (la misma carga de Gestión)."""
    mid = media_ref(value)
    return mid if mid and (media.meta(mid) or {}).get("scope") == "novedades" else ""


def _confirmed_mail_cover(edition: dict, mail_cover: str | None, verb: str) -> str:
    cover = mail_cover_ref(edition.get("mail_cover") if mail_cover is None else mail_cover)
    if not cover:
        raise CarteleraValidationError(f"Confirmá la portada del correo antes de {verb}.")
    return cover


def publish_now(month: str, revision: int, actor: str, mail_cover: str | None = None) -> dict:
    edition = get_edition(month)
    if edition is None:
        raise repo.CarteleraNotFoundError(month)
    if not (edition.get("title") or "").strip():
        raise CarteleraValidationError("Completá el título de portada antes de publicar.")
    cover = _confirmed_mail_cover(edition, mail_cover, "publicar")
    published_at = repo.now_iso()
    saved = repo.save("editions", month, {"state": "published", "publish_at": published_at, "published_at": published_at, "mail_cover": cover,
                                          "history": _history(edition, actor, "Publicó la edición")}, expected_revision=revision)
    notify_published(saved)
    return saved


def schedule(month: str, revision: int, when_local: str, actor: str, mail_cover: str | None = None) -> dict:
    edition = get_edition(month)
    if edition is None:
        raise repo.CarteleraNotFoundError(month)
    if not (edition.get("title") or "").strip():
        raise CarteleraValidationError("Completá el título de portada antes de programar.")
    when = local_input_to_utc(when_local)
    if when <= now_utc():
        raise CarteleraValidationError("La fecha programada ya pasó: usá «Publicar ahora».")
    cover = _confirmed_mail_cover(edition, mail_cover, "programar")
    return repo.save("editions", month, {"state": "scheduled", "publish_at": when.isoformat(), "published_at": None, "mail_cover": cover,
                                         "history": _history(edition, actor, f"Programó la publicación para el {fmt_local(when)}")},
                     expected_revision=revision)


def to_draft(month: str, revision: int, actor: str, *, action: str) -> dict:
    edition = get_edition(month)
    if edition is None:
        raise repo.CarteleraNotFoundError(month)
    state = "withdrawn" if action == "withdraw" else "draft"
    label = "Retiró la edición" if action == "withdraw" else "Canceló la programación"
    return repo.save("editions", month, {"state": state, "publish_at": None, "history": _history(edition, actor, label)},
                     expected_revision=revision)


def delete_edition(month: str, actor: str) -> None:
    edition = get_edition(month)
    if edition is None:
        raise repo.CarteleraNotFoundError(month)
    if effective_state(edition) == "published":
        raise CarteleraValidationError("Una edición publicada no se elimina: primero retirala.")
    repo.delete("editions", month)


def run_due(now: datetime | None = None) -> int:
    """Programador: consolida como publicadas las programadas vencidas y dispara su aviso. Idempotente (la clave del aviso es estable) y seguro
    ante reinicios: si el proceso cae entre publicar y avisar, la siguiente pasada ve la edición publicada sin aviso registrado y lo emite."""
    now = now or now_utc()
    done = 0
    for edition in list_editions():
        if edition.get("state") == "scheduled":
            due = parse_utc(edition.get("publish_at"))
            if due and due <= now:
                try:
                    edition = repo.save("editions", edition["id"], {"state": "published", "published_at": edition["publish_at"],
                                                                    "history": _history(edition, "programador", "Publicación programada efectiva")},
                                        expected_revision=edition.get("revision", 1))
                except repo.CarteleraConcurrentModificationError:
                    continue                                              # alguien la editó en paralelo: la próxima pasada la reevalúa
                done += 1
        if edition.get("state") == "published" and edition.get("notified_key") != f"{edition['id']}:{edition.get('published_at') or ''}":
            notify_published(edition)
    return done


# URL INSTITUCIONAL de la Cartelera (enmascaramiento de dominio de danwor.com: su index.html con iframe abre el Hub en
# `/onedanwor?next=/cartelera/novedades[/<mes>]`). Es un contrato fijo de publicación, no configuración de entorno: el correo enlaza SIEMPRE a
# danwor.com con `?edicion=<mes>` y el ingreso, la autenticación y la visibilidad los resuelve el Hub con sus rutas y guardas de siempre.
INSTITUTIONAL_URL = "https://danwor.com/cchh/cartelera/"


def institutional_url(month: str | None = None) -> str:
    """Enlace público de la Cartelera: sin mes, la última edición vigente; con mes, esa edición (`?edicion=AAAA-MM`)."""
    from urllib.parse import urlencode
    return INSTITUTIONAL_URL + (f"?{urlencode({'edicion': month})}" if month else "")


def mail_data(edition: dict, cover: str | None = None) -> dict:
    """Datos del correo de la edición (los mismos para el envío y para su vista previa en Gestión)."""
    return {"label": month_label(edition["id"]), "cover": cover if cover is not None else (edition.get("mail_cover") or ""),
            "url": institutional_url(edition["id"])}                                     # danwor.com/cchh/cartelera/?edicion=<mes>


def notify_published(edition: dict) -> str:
    """Aviso por correo con el servicio existente (`notifications.emit`): clave «<mes>:<published_at>», nunca dos correos por la misma
    publicación efectiva. Registra en la edición la clave notificada para que el programador no vuelva a intentarlo. Una edición sin portada
    del correo (publicada antes de que existiera) no genera correo: el cuerpo es solo esa imagen."""
    from webapp.services import notifications
    key = f"{edition['id']}:{edition.get('published_at') or ''}"
    data = mail_data(edition)
    result = notifications.emit("human_capital.cartelera.published", key, data) if mail_cover_ref(data["cover"]) else "no_cover"
    try:
        repo.save("editions", edition["id"], {"notified_key": key, "notification_result": result}, expected_revision=edition.get("revision", 1))
    except Exception:                                                     # noqa: BLE001 — accesorio: la idempotencia la garantiza la clave
        pass
    return result


def current_edition(now: datetime | None = None) -> dict | None:
    """La edición VIGENTE: la última publicada efectivamente (ahora o por programación), sea del mes que sea. Publicar una nueva reemplaza a
    la anterior, que pasa al histórico. Empate (misma hora): la de mes más reciente."""
    now = now or now_utc()
    visible = [e for e in list_editions() if is_visible(e, now)]
    when = lambda e: parse_utc(e.get("published_at") or e.get("publish_at")) or datetime.min.replace(tzinfo=timezone.utc)  # noqa: E731
    chosen = max(visible, key=lambda e: (when(e), e["id"])) if visible else None
    if chosen:
        chosen["sections"] = normalize_sections(chosen.get("sections"))
    return chosen


def visible_editions(now: datetime | None = None) -> list[dict]:
    return [e for e in list_editions() if is_visible(e, now)]


# ── cumpleaños ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
# Modelo de cumpleaños: nombre, día, mes y AUTORIZACIÓN DE PUBLICACIÓN (único atributo de publicación). Autorizado ⇒ publicable; sin
# autorización ⇒ nunca aparece en la Cartelera. Cada cambio de autorización queda registrado (`authorization` + `authorization_log`).
CONSOLIDATION_ACTOR = "Consolidación del modelo (estaba oculto)"


def _consolidate(b: dict) -> dict:
    """Registros del modelo anterior (autorización + ocultamiento). Un cumpleaños que estaba OCULTO pasa a SIN AUTORIZACIÓN (nunca se
    vuelve visible por la simplificación), dejando la traza; el campo de ocultamiento desaparece. Se persiste en el primer uso y, si la
    escritura fallara, igual se devuelve consolidado: lo oculto jamás se publica."""
    if "hidden" not in b and "hidden_change" not in b:
        return b
    fields = {}
    if b.get("hidden") and b.get("authorized"):
        entry = {"value": False, "by": CONSOLIDATION_ACTOR, "at": repo.now_iso()}
        fields = {"authorized": False, "authorization": entry, "authorization_log": [*(b.get("authorization_log") or []), entry][-50:]}
    clean = {k: v for k, v in b.items() if k not in ("hidden", "hidden_change")}
    try:
        return repo.save("birthdays", b["id"], fields, expected_revision=b.get("revision"), drop=("hidden", "hidden_change"))
    except Exception:                                                     # noqa: BLE001 — la lectura nunca publica lo que estaba oculto
        return {**clean, **fields}


# PERSISTENCIA del registro: con `cartelera_birthdays_source.ENABLED` es el Excel de SharePoint (lectura y escritura); si no, el repositorio
# interno. Las reglas funcionales (validaciones, publicabilidad, saludos) son las MISMAS: solo cambia dónde se persiste. Las funciones de
# escritura reciben `write_token` (credencial delegada de escritura del usuario; el repositorio interno lo ignora).
# Los registros internos (`birthdays/`) no se borran mientras se homologa la nueva fuente.


def _sharepoint() -> bool:
    from webapp.services import cartelera_birthdays_source as sp
    return sp.ENABLED


def get_birthday(birthday_id: str) -> dict | None:
    if _sharepoint():
        from webapp.services import cartelera_birthdays_source as sp
        return sp.get(birthday_id)
    b = repo.get("birthdays", birthday_id)
    return _consolidate(b) if b else None


def list_birthdays() -> list[dict]:
    if _sharepoint():
        from webapp.services import cartelera_birthdays_source as sp
        return sp.rows()
    rows = [_consolidate(b) for b in repo.list_all("birthdays")]
    return sorted(rows, key=lambda b: (int(b.get("month", 0)), int(b.get("day", 0)), b.get("name", "").lower()))


def is_publishable(b: dict | None) -> bool:
    return bool(b and b.get("authorized"))


def _valid_day_month(day, month) -> tuple[int, int]:
    try:
        d, m = int(day), int(month)
        date(2024, m, d)                                                  # año bisiesto: admite 29/02
    except (TypeError, ValueError):
        raise CarteleraValidationError("Ingresá un día y un mes válidos.") from None
    return d, m


def _email_required() -> bool:
    if not _sharepoint():
        return False
    from webapp.services import cartelera_birthdays_source as sp
    return sp.email_required()


def save_birthday(birthday_id: str | None, revision: int | None, *, day, month, authorized: bool, actor: str, name: str = "",
                  first_name: str = "", last_name: str = "", email: str = "", write_token: str = "") -> dict:
    """Alta/edición. Nombre y Apellido son campos propios (la UX los muestra concatenados); `name` solo para cargas internas heredadas.
    Con un registro que se identifica por Email, el correo corporativo es obligatorio en el alta y nunca cambia en la edición."""
    first, last = _text(first_name, limit=80), _text(last_name, limit=80)
    if first or last:
        if not first:
            raise CarteleraValidationError("Completá el nombre.")
        if not last:
            raise CarteleraValidationError("Completá el apellido.")
        name = f"{first} {last}"
    name = _text(name, limit=120)
    if not name:
        raise CarteleraValidationError("Completá el nombre.")
    d, m = _valid_day_month(day, month)
    if _sharepoint():
        from webapp.services import cartelera_birthdays_source as sp
        return sp.save(birthday_id, revision, first_name=first or name, last_name=last, day=d, month=m, authorized=bool(authorized),
                       token=write_token, actor=actor, email=(email or "").strip().lower())
    current = get_birthday(birthday_id) if birthday_id else None
    fields = {"name": name, "first_name": first, "last_name": last, "day": d, "month": m, "authorized": bool(authorized)}
    if not current or bool(current.get("authorized")) != bool(authorized):
        entry = {"value": bool(authorized), "by": actor, "at": repo.now_iso()}
        fields["authorization"] = entry
        fields["authorization_log"] = [*((current or {}).get("authorization_log") or []), entry][-50:]
    return repo.save("birthdays", birthday_id or uuid.uuid4().hex, fields, expected_revision=revision if current else None)


IMPORT_FORMAT = "Nombre;Apellido;DD/MM"


def import_format() -> str:
    return IMPORT_FORMAT + (";Email" if _email_required() else "")


def _import_line(raw: str, email_required: bool) -> dict:
    """Una línea de la carga masiva: «Nombre;Apellido;DD/MM» (+ «;Email» si el registro se identifica por correo). También coma o
    tabulación. Nombre y apellido van cada uno en su campo: nunca se infiere la separación."""
    parts = [p.strip() for p in re.split(r"[;\t]|,(?=\s*\S)", raw)]
    expected = 4 if email_required else 3
    if len(parts) != expected or not re.match(r"^\d{1,2}[/\-.]\d{1,2}$", parts[2] or ""):
        return {"error": f"Formato esperado: {IMPORT_FORMAT}{';Email' if email_required else ''}"}
    first, last = parts[0][:80], parts[1][:80]
    if not first or not last:
        return {"error": "Falta el nombre o el apellido", "name": f"{first} {last}".strip()}
    try:
        d, mo = _valid_day_month(*re.split(r"[/\-.]", parts[2]))
    except CarteleraValidationError:
        return {"error": "Día o mes inválido", "name": f"{first} {last}"}
    email = parts[3].lower() if email_required else ""
    if email_required:
        from webapp.services import cartelera_birthdays_source as sp
        if not sp.valid_email(email):
            return {"error": "Correo corporativo inválido", "name": f"{first} {last}"}
    return {"first_name": first, "last_name": last, "name": f"{first} {last}", "day": d, "month": mo, "email": email}


def _import_key(item: dict, email_required: bool):
    return item["email"] if email_required else (item["name"].lower(), item["day"], item["month"])


def import_birthdays(text: str, actor: str, *, authorized: bool, write_token: str = "") -> tuple[int, list[str]]:
    """Carga masiva confirmada: una persona por línea (ver `_import_line`). Devuelve (creados, líneas rechazadas)."""
    by_email = _email_required()
    created, rejected, pending = 0, [], []
    existing = {(b.get("name", "").lower(), b.get("day"), b.get("month")) for b in list_birthdays()}
    if by_email:
        from webapp.services import cartelera_birthdays_source as sp
        existing = set(sp.emails().values())
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        item = _import_line(line, by_email)
        if "error" in item:
            rejected.append(line)
            continue
        key = _import_key(item, by_email)
        if key in existing:
            continue
        existing.add(key)
        if _sharepoint():
            pending.append({**item, "authorized": bool(authorized)})
            continue
        save_birthday(None, None, first_name=item["first_name"], last_name=item["last_name"], day=item["day"], month=item["month"],
                      authorized=authorized, actor=actor)
        created += 1
    if pending:                                                           # Excel: todas las filas nuevas en UNA escritura
        from webapp.services import cartelera_birthdays_source as sp
        created += sp.add_many(pending, token=write_token, actor=actor)
    return created, rejected


AUTH_FILTERS = {"si": "Autorizado", "no": "Sin autorización"}


def filter_birthdays(*, q: str = "", month: str = "", authorized: str = "") -> list[dict]:
    q = (q or "").strip().lower()
    out = []
    for b in list_birthdays():
        if q and q not in b.get("name", "").lower():
            continue
        if month and str(b.get("month")) != str(month):
            continue
        if authorized and is_publishable(b) != (authorized == "si"):
            continue
        out.append(b)
    return out


def preview_birthday_import(text: str) -> list[dict]:
    """Vista previa de la carga masiva (mismo flujo que la carga masiva de CVs: previsualizar, elegir, confirmar). Una fila por línea con
    estado `valid` · `duplicate` (ya cargado) · `invalid` y su mensaje. Nunca escribe."""
    by_email = _email_required()
    existing = {(b.get("name", "").lower(), int(b.get("day", 0)), int(b.get("month", 0))) for b in list_birthdays()}
    if by_email:
        from webapp.services import cartelera_birthdays_source as sp
        existing = set(sp.emails().values())
    seen, rows = set(), []
    for n, line in enumerate((text or "").splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        item = _import_line(raw, by_email)
        if "error" in item:
            rows.append({"line": n, "raw": raw, "name": item.get("name", ""), "status": "invalid", "message": item["error"]})
            continue
        key = _import_key(item, by_email)
        status, message = ("duplicate", "Ya está cargado") if key in existing or key in seen else ("valid", "Se incorpora")
        seen.add(key)
        rows.append({"line": n, "raw": raw, "name": item["name"], "day": item["day"], "month": item["month"], "status": status, "message": message})
    return rows


def public_birthdays() -> list[dict]:
    """Solo los que tienen autorización de publicación."""
    return [b for b in list_birthdays() if is_publishable(b)]


def birthdays_of_month(month: int) -> list[dict]:
    return [b for b in public_birthdays() if int(b.get("month", 0)) == month]


def home_birthdays(edition_month: str | None, today: date | None = None) -> dict:
    """Tile de cumpleaños de Inicio para el MES de la edición visualizada (mismas reglas de publicación: `public_birthdays`):
      - mes en curso: `today` = los de hoy; `upcoming` = los de días posteriores de ese mes (nunca fechas pasadas);
      - mes futuro: `upcoming` = todo el mes;
      - mes histórico: `month_list` = todo el mes (se rotula «Cumpleaños de <mes>», no como próximos).
    Todo en orden cronológico."""
    today = today or now_utc().astimezone(BUSINESS_TZ).date()
    current = f"{today.year:04d}-{today.month:02d}"
    month_key_ = edition_month if _MONTH.match(edition_month or "") else current
    month = int(month_key_[5:7])
    people = sorted(birthdays_of_month(month), key=lambda b: (int(b["day"]), (b.get("name") or "").lower()))
    out = {"month": month, "today": [], "upcoming": [], "month_list": [],
           "mode": "current" if month_key_ == current else ("future" if month_key_ > current else "past")}
    if out["mode"] == "current":
        out["today"] = [b for b in people if int(b["day"]) == today.day]
        out["upcoming"] = [b for b in people if int(b["day"]) > today.day]
    elif out["mode"] == "future":
        out["upcoming"] = people
    else:
        out["month_list"] = people
    return out


def upcoming_birthdays(days: int = 7, today: date | None = None) -> list[dict]:
    today = today or now_utc().astimezone(BUSINESS_TZ).date()
    out = []
    for b in public_birthdays():
        for offset in range(days + 1):
            day = date.fromordinal(today.toordinal() + offset)
            if day.day == int(b["day"]) and day.month == int(b["month"]):
                out.append({**b, "offset": offset})
                break
    return sorted(out, key=lambda b: b["offset"])


# ── saludos de cumpleaños («Preparar saludo») ───────────────────────────────────────────────────────────────────────────────────────
# En la app original, «Preparar saludo» abría el editor de una publicación de Comunidad con el título y el mensaje ya armados, para adjuntar
# el flyer y publicar (o programar); el saludo quedaba vinculado al cumpleaños de ESE año y el calendario y el Inicio llevaban a él.
# Acá el saludo es un activo propio de la Cartelera (Comunidad todavía no existe): una tarjeta con la identidad del portal, editable sobre su
# representación, con publicación inmediata o programada. Mismas reglas que las ediciones: la visibilidad la resuelve SIEMPRE el servidor
# (`effective_state` + persona autorizada y visible). No envía correos: la original tampoco lo hacía (el mail personal era externo).
GREETING_FIELDS = ("title", "body", "link", "link_label")


def greeting_id(birthday_id: str, year: int) -> str:
    return f"{birthday_id}-{int(year)}"


def birthday_date(b: dict, year: int) -> date:
    d, m = int(b["day"]), int(b["month"])
    try:
        return date(year, m, d)
    except ValueError:                                                    # 29/02 en un año no bisiesto: se saluda el 28/02
        return date(year, m, 28)


def next_birthday(b: dict, today: date | None = None) -> date:
    """Próxima fecha de cumpleaños (hoy incluido)."""
    today = today or now_utc().astimezone(BUSINESS_TZ).date()
    this_year = birthday_date(b, today.year)
    return this_year if this_year >= today else birthday_date(b, today.year + 1)


def greeting_defaults(b: dict) -> dict:
    name = b.get("name") or ""
    first = name.split(" ")[0]
    return {"title": f"¡Feliz cumpleaños, {first}!", "link": "", "link_label": "",
            "body": f"¡Feliz cumpleaños, {name}! Que tengas un gran día. Todo el equipo de Danwor te saluda."}


def get_greeting(gid: str) -> dict | None:
    return repo.get("greetings", gid)


def greeting_visible(g: dict | None, now: datetime | None = None) -> bool:
    """Lo ven los colaboradores: publicado (o programado vencido) Y la persona sigue autorizada."""
    if not g or not is_visible(g, now):
        return False
    return is_publishable(get_birthday(g.get("birthday_id", "")))


def greeting_status(b: dict, today: date | None = None) -> dict:
    """Estado del saludo para el PRÓXIMO cumpleaños de la persona (lo que muestra la gestión)."""
    when = next_birthday(b, today)
    g = get_greeting(greeting_id(b["id"], when.year))
    state = effective_state(g) if g else "none"
    return {"id": greeting_id(b["id"], when.year), "year": when.year, "date": when, "state": state, "greeting": g,
            "can_prepare": is_publishable(b)}


def live_greetings(year: int) -> set:
    """Ids de saludos visibles para colaboradores de un año (para enlazarlos desde el calendario y el Inicio)."""
    return {g["id"] for g in repo.list_all("greetings") if g.get("year") == int(year) and greeting_visible(g)}


def greeting_birthday(birthday_id: str) -> dict:
    """Cumpleaños para preparar o publicar su saludo: tiene que existir y estar autorizado y visible."""
    b = get_birthday(birthday_id)
    if b is None:
        raise repo.CarteleraNotFoundError(birthday_id)
    if not is_publishable(b):
        raise CarteleraValidationError("Para preparar el saludo, " + (b.get("name") or "la persona") + " tiene que tener la autorización de publicación.")
    return b


def _clean_greeting(data: dict) -> dict:
    fields = {"title": _text(data.get("title"), limit=160), "body": _text(data.get("body"), limit=1500),
              "link": _url(data.get("link")), "link_label": _text(data.get("link_label"), limit=120)}
    if not fields["link"]:
        fields["link_label"] = ""
    return fields


def draft_greeting(b: dict, year: int, data: dict | None = None) -> dict:
    """Saludo tal como se dibuja: el guardado o, si todavía no existe, el texto propuesto (sin persistir). Con `data`, el borrador en
    pantalla (sin validar: se escapa al renderizar; nunca se persiste por esta vía)."""
    g = get_greeting(greeting_id(b["id"], year))
    base = g or {"id": greeting_id(b["id"], year), "birthday_id": b["id"], "year": int(year), "state": "draft", **greeting_defaults(b)}
    if data is not None:
        base = {**base, **{k: str(data.get(k) or "")[:1500] for k in GREETING_FIELDS}}
    return base


def save_greeting(birthday_id: str, year: int, revision, data: dict, actor: str) -> dict:
    b = greeting_birthday(birthday_id)
    gid = greeting_id(birthday_id, year)
    current = get_greeting(gid)
    fields = {**_clean_greeting(data), "birthday_id": birthday_id, "year": int(year)}
    if not fields["title"]:
        raise CarteleraValidationError("El saludo necesita un título.")
    if current is None:
        fields.update({"state": "draft", "publish_at": None, "published_at": None,
                       "history": _history(None, actor, "Preparó el saludo de " + (b.get("name") or ""))})
        return repo.save("greetings", gid, fields, expected_revision=None)
    fields["history"] = _history(current, actor, EDIT_ACTION)
    return repo.save("greetings", gid, fields, expected_revision=revision)


def greeting_state(birthday_id: str, year: int, revision: int, action: str, when_local: str, actor: str):
    """publish · schedule · unschedule · withdraw · delete — mismas reglas que las ediciones."""
    gid = greeting_id(birthday_id, year)
    g = get_greeting(gid)
    if g is None:
        raise repo.CarteleraNotFoundError(gid)
    if action == "delete":
        if effective_state(g) == "published":
            raise CarteleraValidationError("Un saludo publicado no se elimina: primero retiralo.")
        repo.delete("greetings", gid)
        return None
    if action in ("publish", "schedule"):
        greeting_birthday(birthday_id)
    if action == "publish":
        at = repo.now_iso()
        return repo.save("greetings", gid, {"state": "published", "publish_at": at, "published_at": at,
                                            "history": _history(g, actor, "Publicó el saludo")}, expected_revision=revision)
    if action == "schedule":
        when = local_input_to_utc(when_local)
        if when <= now_utc():
            raise CarteleraValidationError("La fecha programada ya pasó: usá «Publicar ahora».")
        return repo.save("greetings", gid, {"state": "scheduled", "publish_at": when.isoformat(), "published_at": None,
                                            "history": _history(g, actor, "Programó el saludo para el " + fmt_local(when))},
                         expected_revision=revision)
    if action in ("unschedule", "withdraw"):
        state, label = ("withdrawn", "Retiró el saludo") if action == "withdraw" else ("draft", "Canceló la programación del saludo")
        return repo.save("greetings", gid, {"state": state, "publish_at": None, "history": _history(g, actor, label)},
                         expected_revision=revision)
    raise CarteleraValidationError("Acción desconocida.")


def delete_birthday(birthday_id: str, *, write_token: str = "", actor: str = "") -> None:
    """Elimina el cumpleaños y sus saludos (no quedan saludos huérfanos)."""
    if _sharepoint():
        from webapp.services import cartelera_birthdays_source as sp
        sp.delete(birthday_id, token=write_token, actor=actor)
    else:
        repo.delete("birthdays", birthday_id)
    for g in repo.list_all("greetings"):
        if g.get("birthday_id") == birthday_id:
            repo.delete("greetings", g["id"])


# ── contenido institucional y accesos ─────────────────────────────────────────────────────────────────────────────────────────────
# PISO = contenido institucional de la aplicación original (app-cartelera, vista «Nosotros»): mientras Capital Humano no lo modifique, el portal
# muestra exactamente esos textos, valores y enlaces. Cualquier campo guardado por Capital Humano tiene prioridad sobre el piso.
ORIGINAL_VALUES = [
    {"title": 'Integridad', "text": 'En Danwor, la integridad es el núcleo de todas nuestras acciones y decisiones. Creemos firmemente en la importancia de actuar con transparencia, haciendo de ella la guía de nuestro compromiso con la excelencia. Esto nos permite fomentar un entorno de confianza y respeto mutuo, esencial para nuestras relaciones internas y externas.'},
    {"title": 'Empatía', "text": 'La empatía es fundamental para nuestra cultura y nuestras prácticas diarias. Entender y valorar las perspectivas y sentimientos de los demás es esencial para construir relaciones sólidas y colaborativas. Elegimos ser empáticos porque nos permite crear un entorno de trabajo inclusivo y respetuoso, donde cada individuo se siente escuchado y valorado.'},
    {"title": 'Compromiso', "text": 'Nos esforzamos por cumplir con nuestras responsabilidades y mantenernos fieles a nuestras promesas, asegurando que cada proyecto y tarea se realice con la máxima dedicación y calidad. Este firme compromiso se extiende a nuestra relación con los clientes, socios y empleados, garantizando que todos trabajamos juntos hacia objetivos comunes y resultados sobresalientes.'},
    {"title": 'Humildad', "text": 'En Danwor, la humildad es un valor esencial que guía nuestra forma de trabajar y de relacionarnos. Reconocemos que siempre hay algo nuevo que aprender y que cada persona puede aportar una perspectiva valiosa. La humildad nos permite colaborar de manera efectiva, valorando las contribuciones de todos y fomentando un ambiente de respeto y crecimiento mutuo.'},
    {"title": 'Trabajo en equipo', "text": 'El verdadero potencial se alcanza cuando trabajamos juntos como un equipo unificado. Valoramos la diversidad de habilidades y experiencias de cada miembro, reconociendo que cada contribución es esencial para lograr nuestros objetivos comunes. Promovemos un ambiente de confianza y apoyo mutuo, donde cada persona se siente empoderada para compartir ideas, resolver problemas y colaborar en proyectos.'},
]
DEFAULT_INSTITUTIONAL = {
    "intro": ("Creemos en el poder transformador de la tecnología para mejorar procesos, optimizar resultados y crear nuevas oportunidades. Este "
              "compromiso es la base sobre la cual construimos nuestra misión y visión, guiándonos hacia un futuro de continuo progreso y crecimiento."),
    "mission": "Satisfacer las necesidades analíticas existentes en el mercado nacional e internacional generando un valor adicional para los clientes.",
    "vision": ("Ser reconocidos en el mercado como una compañía enfocada en el bienestar de sus colaboradores y a partir de eso entregar servicios de "
               "máxima calidad a sus clientes."),
    "values_intro": ("Fomentar la cultura de la empresa es un desafío y un componente vital para lograr nuestra misión. Nuestro objetivo de desarrollar "
                     "una cultura inclusiva y diversa no solo fortalece nuestro equipo, sino que también impulsa a nuestros empleados y clientes a "
                     "alcanzar logros extraordinarios."),
    "values": ORIGINAL_VALUES,
    "links": [{"label": "Sitio web", "url": "https://www.danwor.com/"}, {"label": "LinkedIn", "url": "https://www.linkedin.com/company/danwor/"}],
    "org": [                                                                           # organigrama base de la app original (DEFAULT_ORG)
        {"id": "ceo", "parent": "", "kind": "persona", "name": "Brian Jawor", "title": "CEO"},
        {"id": "vp", "parent": "", "kind": "persona", "name": "Gastón Jordan", "title": "VP"},
        {"id": "cp", "parent": "ceo", "kind": "area", "name": "", "title": "Client Partner"},
        {"id": "ops", "parent": "ceo", "kind": "area", "name": "", "title": "Operaciones"},
        {"id": "sdm", "parent": "ops", "kind": "puesto", "name": "", "title": "SDM"},
        {"id": "pm", "parent": "sdm", "kind": "puesto", "name": "", "title": "PM"},
        {"id": "cons", "parent": "pm", "kind": "puesto", "name": "", "title": "Consultores"},
        {"id": "pmo", "parent": "sdm", "kind": "puesto", "name": "", "title": "PMO"},
        {"id": "ch", "parent": "ceo", "kind": "area", "name": "", "title": "Capital Humano"},
        {"id": "hrbp", "parent": "ch", "kind": "puesto", "name": "", "title": "HRBP Partner"},
        {"id": "af", "parent": "ceo", "kind": "area", "name": "", "title": "Admin. y finanzas"},
        {"id": "cont", "parent": "af", "kind": "puesto", "name": "", "title": "Contador Sr."},
        {"id": "adm", "parent": "af", "kind": "puesto", "name": "", "title": "Administrativa"},
        {"id": "pv", "parent": "ceo", "kind": "area", "name": "", "title": "Pre-Venta"},
        {"id": "mkt", "parent": "ceo", "kind": "area", "name": "", "title": "Marketing"},
        {"id": "mc", "parent": "ceo", "kind": "area", "name": "", "title": "Manager Comercial"},
        {"id": "ae", "parent": "mc", "kind": "puesto", "name": "", "title": "Account Executive"},
        {"id": "ei", "parent": "vp", "kind": "area", "name": "", "title": "Estrategia e Innovación"},
    ],
    "albums": [], "org_chart_note": "",
}
ORG_KINDS = (("persona", "Persona"), ("area", "Área"), ("puesto", "Puesto"))
MAX_ORG_NODES = 120


def clean_org(nodes: list[dict]) -> list[dict]:
    """Mismas reglas que la app original: tipo válido, ninguna caja vacía, «depende de» una caja existente (o de Danwor) y sin ciclos."""
    if len(nodes) > MAX_ORG_NODES:
        raise CarteleraValidationError(f"El organigrama admite hasta {MAX_ORG_NODES} cajas.")
    out, ids = [], set()
    for n in nodes:
        nid = re.sub(r"[^A-Za-z0-9_-]", "", str(n.get("id") or ""))[:24] or uuid.uuid4().hex[:10]
        while nid in ids:
            nid = uuid.uuid4().hex[:10]
        kind = n.get("kind") if n.get("kind") in dict(ORG_KINDS) else "puesto"
        title, name = _text(n.get("title"), limit=80), (_text(n.get("name"), limit=80) if kind == "persona" else "")
        if not (title or name):
            raise CarteleraValidationError("Hay cajas vacías en el organigrama: completalas o quitalas.")
        ids.add(nid)
        out.append({"id": nid, "parent": str(n.get("parent") or ""), "kind": kind, "name": name, "title": title})
    by = {n["id"]: n for n in out}
    for n in out:
        if n["parent"] not in by:
            n["parent"] = ""
        seen, cur = {n["id"]}, n["parent"]                                             # sin ciclos: subir hasta Danwor
        while cur:
            if cur in seen:
                raise CarteleraValidationError("Una caja no puede depender de sí misma ni de las que dependen de ella.")
            seen.add(cur)
            cur = by[cur]["parent"]
    return out


def org_tree(nodes: list[dict]) -> list[dict]:
    """Árbol para dibujar (raíces en el orden guardado, hijos en el orden guardado), como `orgChartHtml` de la app original."""
    ids = {n["id"] for n in nodes}
    kids = lambda pid: [n for n in nodes if (n.get("parent") or "") == pid]                       # noqa: E731
    def build(n, seen):
        if n["id"] in seen:
            return None
        seen.add(n["id"])
        return {**n, "children": [c for c in (build(k, seen) for k in kids(n["id"])) if c]}
    seen: set = set()
    roots = [n for n in nodes if not n.get("parent") or n["parent"] not in ids]
    return [t for t in (build(r, seen) for r in roots) if t]
_HTTPS = re.compile(r"^https://[^\s<>\"]+$")


def institutional() -> dict:
    return {**DEFAULT_INSTITUTIONAL, **(repo.get("settings", "institutional") or {})}


def media_ref(value) -> str:
    """Referencia a una imagen del servicio multimedia: solo ids que existen (nunca rutas ni URLs)."""
    value = str(value or "").strip()
    return value if media.valid_id(value) and media.meta(value) else ""


MAX_ALBUM_PHOTOS = 60


def _clean_photos(photos) -> list[dict]:
    out, seen = [], set()
    for ph in photos or []:
        mid = media_ref((ph or {}).get("id") if isinstance(ph, dict) else ph)
        if mid and mid not in seen:
            seen.add(mid)
            out.append({"id": mid, "caption": _text((ph or {}).get("caption") if isinstance(ph, dict) else "", limit=200)})
    return out[:MAX_ALBUM_PHOTOS]


def save_institutional(revision: int | None, *, mission: str, vision: str, values: list[dict], albums: list[dict], actor: str,
                       intro: str | None = None, values_intro: str | None = None, links: list[dict] | None = None,
                       org: list[dict] | None = None) -> dict:
    clean_values = [{"title": _text(v.get("title"), limit=80), "text": _text(v.get("text"), limit=1200)}
                    for v in values if (v.get("title") or "").strip() or (v.get("text") or "").strip()]
    clean_albums = []
    for a in albums:
        title = _text(a.get("title"), limit=120)
        if not title:
            continue
        photos = _clean_photos(a.get("photos"))
        cover = str(a.get("cover") or "")
        clean_albums.append({"id": str(a.get("id") or uuid.uuid4().hex[:12])[:24], "title": title,
                             "date": _text(a.get("date"), limit=10), "description": _text(a.get("description"), limit=600),
                             "photos": photos, "cover": cover if any(p["id"] == cover for p in photos) else (photos[0]["id"] if photos else "")})
    current = repo.get("settings", "institutional")
    fields = {"mission": _text(mission, limit=1500), "vision": _text(vision, limit=1500), "values": clean_values, "albums": clean_albums,
              "updated_by": actor}
    if intro is not None:
        fields["intro"] = _text(intro, limit=1500)
    if values_intro is not None:
        fields["values_intro"] = _text(values_intro, limit=1500)
    if links is not None:                                                              # enlaces institucionales del encabezado (Sitio web, LinkedIn…)
        clean_links = []
        for link in links[:4]:
            label, url = _text(link.get("label"), limit=40), str(link.get("url") or "").strip()
            if not (label or url):
                continue
            if not (label and _HTTPS.match(url)):
                raise CarteleraValidationError("Cada enlace institucional necesita un nombre y una dirección https://")
            clean_links.append({"label": label, "url": url})
        fields["links"] = clean_links
    if org is not None:
        fields["org"] = clean_org(org)
    return repo.save("settings", "institutional", fields, expected_revision=revision if current else None)


def site_links() -> list[dict]:
    return list((repo.get("settings", "site") or {}).get("links") or [])


def site_revision() -> int | None:
    doc = repo.get("settings", "site")
    return int(doc["revision"]) if doc else None


MAX_VISUAL_LINKS = 12


def site_visual_links() -> list[dict]:
    """Accesos VISUALES (flyers clickeables): configuración global, como los accesos directos (no dependen de la edición). Solo los que
    conservan una imagen válida del servicio multimedia."""
    return [v for v in (repo.get("settings", "site") or {}).get("visual_links") or [] if media_ref(v.get("image"))]


def save_visual_links(revision: int | None, items: list[dict], actor: str) -> dict:
    """Guarda la lista completa (orden incluido) con la revisión vigente del documento del sitio. Cada acceso: imagen + enlace https + texto
    alternativo. No toca los accesos directos (`links`): el repositorio fusiona los campos."""
    clean = []
    for v in items:
        image, url, alt = media_ref(v.get("image")), _url(v.get("url")), _text(v.get("alt"), limit=160)
        if not (image or url or alt):
            continue
        if not (image and url and alt):
            raise CarteleraValidationError("Cada acceso visual necesita imagen, enlace y texto alternativo.")
        clean.append({"image": image, "url": url, "alt": alt})
    if len(clean) > MAX_VISUAL_LINKS:
        raise CarteleraValidationError(f"Se admiten hasta {MAX_VISUAL_LINKS} accesos visuales.")
    current = repo.get("settings", "site")
    return repo.save("settings", "site", {"visual_links": clean, "updated_by": actor}, expected_revision=revision if current else None)


def save_links(revision: int | None, links: list[dict], actor: str) -> dict:
    clean = []
    for link in links:
        title = _text(link.get("title"), limit=120)
        url = _url(link.get("url"))
        if not (title or url):
            continue
        if not (title and url):
            raise CarteleraValidationError("Cada acceso directo necesita nombre y enlace.")
        clean.append({"title": title, "group": _text(link.get("group"), limit=60), "url": url})
    current = repo.get("settings", "site")
    return repo.save("settings", "site", {"links": clean, "updated_by": actor}, expected_revision=revision if current else None)


# ── proyectos del mes (fuente gobernada de Operaciones) ──────────────────────────────────────────────────────────────────────────────
class ProjectSourceError(Exception):
    """La fuente de proyectos de Operaciones no pudo leerse con la autorización del editor (mensaje apto para mostrar)."""


def project_options(token: str) -> list[dict]:
    """Proyectos de Operaciones (lista Proyectos + Cliente, vía `StaffingRepository.get_projects`) leídos con el token DELEGADO del editor:
    solo id y nombre de proyecto y de cliente. El lector de la cartelera nunca consulta Operaciones: la edición guarda esa referencia."""
    if not token:
        raise ProjectSourceError("Autorizá Microsoft para consultar los proyectos de Operaciones.")
    from webapp.services.staffing_repository import StaffingRepository
    try:
        rows = StaffingRepository().get_projects(token)
    except Exception as exc:                                              # noqa: BLE001 — config incompleta, permisos o Graph
        raise ProjectSourceError("No se pudieron leer los proyectos de Operaciones con tu autorización actual.") from exc
    return sorted(({"id": pid, "name": name, "client": client or ""} for pid, name, _cid, client in rows),
                  key=lambda p: (p["client"].lower(), p["name"].lower()))
