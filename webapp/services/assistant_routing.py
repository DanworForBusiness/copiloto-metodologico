from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import quote

from core.prompts import get_out_of_scope_redirect
from core.routing_scorers import (
    _asset_resolves_declared_action,
    _display_heading,
    _find_cross_module_asset,
    _find_cross_module_section,
    _find_matching_asset,
    _find_matching_assets,
    _find_matching_section,
    _find_cross_module_asset_ties,
    _is_asset_seeking_query,
    _is_conceptual_or_comparative_query,
    _query_object_tokens,
    _should_pair_section_with_asset,
    _asset_platform_axes,
)
from core.utils import norm_text, slugify
from webapp.services import assistant_navigation, assistant_refs
from webapp.services.assistant_context import QueryContext, QueryDraft
from webapp.services.assistant_capabilities import (
    CURATED_RESOURCE, MODE_EXTERNAL, MODE_LINK, ResultItem, ResultSet, is_external_url, valid_target,
)
from webapp.services.content_service import (
    ModuleDocument,
    list_appendices,
    list_modules,
)


@dataclass(frozen=True)
class AssistantRouteAction:
    label: str
    url: str
    external: bool = False
    # embed=True: el detalle de catálogo (flujo/conexión) se carga por HTMX en
    # #catalog-detail-slot —igual que un card manual del catálogo— en vez de navegar
    # a la página standalone. Así el módulo queda debajo (catalog-detail-open) y los
    # botones "← Volver" (dwCatalogBack) y "Abrir CDS View" (que apunta al slot)
    # funcionan; con navegación completa no había slot ni ese modo y quedaban muertos.
    embed: bool = False
    # activate_tab: la acción activa esa pestaña de «Herramientas de decisión» en la propia página (Alpine `toolTab`), sin recargar; `url` queda de respaldo
    # (abrir en otra pestaña del navegador). Solo valores que fija el servidor (nunca texto del usuario).
    activate_tab: str = ""
    # ask: aclaración de una consulta analítica: al hacer clic se reenvía ESTA pregunta (fijada por el servidor, nunca texto del usuario) al MISMO router por el chat. `url` queda vacío.
    ask: str = ""


@dataclass(frozen=True)
class AssistantRoute:
    message: str
    actions: tuple[AssistantRouteAction, ...]
    original_question: str
    explain_module: str = ""
    explain_heading: str = ""
    # Directiva para "Explicame vos" cuando el usuario optó por la respuesta GENERAL
    # tras un lead de catálogo: desactiva el grounding interno y pide mirada a nivel
    # producto SAP Datasphere (si no, el LLM parrotea el "no" del catálogo). "" = sin
    # directiva (comportamiento normal, p. ej. explain de una sección con su contexto).
    explain_prompt: str = ""
    # True sólo para el affordance de "sin evidencia local en ningún módulo"
    # (ver AssistantRoutingService.no_local_evidence_explain): le pide a
    # AssistantChatService.ask() una respuesta SIN el scope restrictivo del
    # módulo activo (ver ask(general=True)), en vez de reusar explain_module
    # como "ese módulo, con directiva" -- acá no hay ningún módulo correcto
    # al que anclarse.
    explain_general: bool = False
    # Resultado estructurado de una consulta sobre el Catálogo (ver `assistant_capabilities.ResultSet`): filas compactas navegables que dibuja `partials/assistant_result_rows.html`
    # debajo de `message`. None en el resto de las rutas.
    result: ResultSet | None = None
    # Contexto de la consulta para los seguimientos (ver assistant_context): `state` lo fija una consulta estructurada; `keep_state` conserva el vigente (p. ej. «abrí el segundo»). Cualquier otra ruta
    # (metodológica, recursos curados, Informe de Cliente, LLM) no deja contexto: el borde HTTP lo borra, así un seguimiento nunca hereda filtros de una consulta ajena.
    state: QueryDraft | None = None
    keep_state: bool = False
    # Referencias INLINE: destinos ya resueltos de los objetos MENCIONADOS en `message` (cada mención lleva la marca de su índice, ver
    # `assistant_refs`). Se dibujan como link sobre el propio nombre y NO se repiten como botones; `actions` queda para la continuidad
    # conversacional y las alternativas de decisión.
    references: tuple[AssistantRouteAction, ...] = ()
    # Texto CON las marcas de referencia (lo arma el productor); `message` queda siempre como texto limpio (se persiste, va como historial
    # al LLM y se lee en métricas). Lo completa `__post_init__`: el productor solo pasa su texto marcado como `message`.
    markup: str = ""

    def __post_init__(self) -> None:
        if not self.markup:
            object.__setattr__(self, "markup", self.message)
        object.__setattr__(self, "message", assistant_refs.plain(self.message))


def _module_url(stem: str, pack_name: str, heading: str = "") -> str:
    fragment = f"#{quote(slugify(_display_heading(heading)))}" if heading else ""
    return f"/modules/{quote(stem)}?pack={quote(pack_name)}{fragment}"


def _asset_action(asset: dict, pack_name: str) -> AssistantRouteAction | None:
    raw = str(asset.get("asset") or asset.get("url") or "").strip()
    if not raw:
        return None
    if raw.lower().startswith(("http://", "https://")):
        return AssistantRouteAction("Abrir recurso", raw, True)
    normalized = raw.replace("\\", "/").lstrip("./")
    kind, separator, relative = normalized.partition("/")
    if not separator or kind not in {"assets", "templates"}:
        kind, relative = "assets", normalized
    url = f"/pack-resources/{quote(pack_name)}/{kind}/{quote(relative, safe='/')}"
    return AssistantRouteAction("Abrir recurso", url, True)


_RESOURCE_PERMISSION_NOTE = ("Los enlaces externos (por ejemplo, de SharePoint) se abren en una pestaña nueva y dependen de los permisos de tu cuenta en el sitio de destino: "
                             "si no podés abrirlos, pedí acceso al responsable del documento.")


def _resource_result(assets: list[dict], pack_name: str) -> ResultSet | None:
    """Recursos curados del Hub (`intent_assets`) como filas navegables del contrato transversal de resultados, en el MISMO orden de relevancia que devolvió la recuperación.
    Solo usa los metadatos y destinos que el recurso ya declara: título = su descripción, subtítulo = el módulo de origen, destino = el de `_asset_action` (nunca derivado de la consulta)
    y modo `external` (pestaña nueva, igual que antes). La identidad es `(curated_resource, módulo + huella estable del destino)`: no expone el enlace en la identidad ni colisiona con otras familias.
    Que un recurso esté curado NO garantiza que el usuario tenga permiso de lectura en el sitio de destino: el pie lo dice cuando hay enlaces externos."""
    items: list[ResultItem] = []
    seen: set[str] = set()
    for asset in assets:
        action = _asset_action(asset, pack_name)
        if action is None:
            continue
        mode = MODE_EXTERNAL if action.external else MODE_LINK
        raw = str(asset.get("asset") or asset.get("url") or "").strip()
        ref = f"{asset.get('_module') or ''}:{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:12]}"
        if ref in seen or not valid_target(mode, action.url):
            continue
        seen.add(ref)
        items.append(ResultItem(
            kind=CURATED_RESOURCE, ref=ref, title=str(asset.get("description") or "").strip() or "Recurso curado",
            subtitle=str(asset.get("_module_label") or asset.get("_module") or ""), url=action.url, mode=mode))
    if not items:
        return None
    return ResultSet("list", total=len(items), items=tuple(items), footer=_RESOURCE_PERMISSION_NOTE if any(is_external_url(it.url) for it in items) else "")


def _module_stem_for_number(number: str, pack_name: str) -> str:
    target = str(number or "").zfill(2)
    summaries = (*list_modules(pack_name), *list_appendices(pack_name))
    match = next((item for item in summaries if item.number == target), None)
    return match.stem if match else ""


_COMPARATIVE_TERMS = (
    "diferencia", "diferencias", "comparar", "comparativa", "comparativo",
    "compatibilidad", "compatible", "vs", "versus", "entre", "puede consumir",
    "pueden consumir", "puede exponer", "pueden exponer",
)

_DIRECT_ASSET_TERMS = (
    "como conectar", "como config", "cómo conectar", "cómo config", "paso a paso",
    "how-to", "guia", "guía", "abrir recurso", "pasame", "dame el link",
    "descargar", "documentacion", "documentación", "link", "recurso",
)

_CONCEPT_GROUPS = {
    "power_bi": ("power bi", "powerbi"),
    "odbc": ("odbc",),
    "odata": ("odata", "o data"),
    "modelos_analiticos": (
        "modelo analitico", "modelos analiticos", "modelo analítico",
        "modelos analíticos", "analytical model", "analytical dataset",
    ),
}


def _concept_groups_in(text: str) -> set[str]:
    normalized = norm_text(text)
    return {
        group for group, variants in _CONCEPT_GROUPS.items()
        if any(variant in normalized for variant in variants)
    }


def _is_conceptual_asset_question(question: str) -> bool:
    normalized = norm_text(question)
    if any(term in normalized for term in _DIRECT_ASSET_TERMS):
        return False
    groups = _concept_groups_in(question)
    has_comparison = any(term in normalized for term in _COMPARATIVE_TERMS)
    return has_comparison and len(groups) >= 2


def _asset_covers_question_axes(question: str, asset: dict) -> bool:
    question_groups = _concept_groups_in(question)
    if len(question_groups) < 2:
        return True
    asset_text = " ".join(
        str(part or "")
        for part in (
            asset.get("description"),
            " ".join(asset.get("keywords") or []),
            asset.get("language"),
        )
    )
    return question_groups <= _concept_groups_in(asset_text)


def _reporting_section_hint(question: str, pack_name: str) -> dict | None:
    normalized = norm_text(question)
    reporting_terms = (
        "power bi", "powerbi", "sac", "odbc", "odata", "reporting",
        "modelo analitico", "modelos analiticos", "modelo analítico", "modelos analíticos",
    )
    if not any(term in normalized for term in reporting_terms):
        return None
    heading = "Conexión de Herramientas Externas" if any(
        term in normalized for term in ("odbc", "odata", "conexion", "conexión")
    ) else "Estrategia de Reporting"
    stem = _module_stem_for_number("05", pack_name)
    if not stem:
        return None
    module_label = next((item.nav_label for item in list_modules(pack_name) if item.stem == stem), stem)
    return {"module": stem, "module_label": module_label, "heading": heading}


def _related_asset_action(asset: dict, pack_name: str) -> AssistantRouteAction | None:
    action = _asset_action(asset, pack_name)
    if not action:
        return None
    return AssistantRouteAction("Abrir recurso relacionado", action.url, action.external)


def _is_current_section(heading: str, module: str, stem: str, active_section: str) -> bool:
    """True si (module, heading) es la sección donde el usuario YA está parado.
    Skip posicional: no re-recomendamos la sección actual — caemos al siguiente
    candidato (recurso, cross-module) o al fallback "ya estás acá"."""
    return bool(active_section) and module == stem and slugify(_display_heading(heading)) == active_section


def _catalog_action(pack_name: str) -> AssistantRouteAction | None:
    """Botón al catálogo de dominios (módulo 04, pestaña Catálogo) para el
    repertorio del fallback. Pilot: el catálogo hoy vive en el módulo 04."""
    mod = next((m for m in list_modules(pack_name) if m.stem.startswith("04_")), None)
    if not mod:
        return None
    return AssistantRouteAction(
        "Ver catálogo de dominios",
        f"/modules/{quote(mod.stem)}?pack={quote(pack_name)}&tab=catalogo",
    )


_AVAILABILITY_TERMS = (
    "tenemos", "tienen", "tenes", "tenés", "hay ", "existe", "contamos con",
    "disponemos", "ya hay", "ya tenemos", "esta disponible", "está disponible",
    "disponible", "algun caso", "algún caso", "algun cliente", "algún cliente",
)


def _is_availability_query(question: str) -> bool:
    """Consulta de disponibilidad/evidencia: '¿tenemos X?', '¿hay X?', '¿existe X?'.
    Para estas, un artefacto REAL del catálogo es mejor respuesta que un template."""
    q = norm_text(question)
    return any(term in q for term in _AVAILABILITY_TERMS)


_HOWTO_VERBS = (
    "configurar", "configuro", "instalar", "conectar", "conecto", "transportar",
    "importar", "activar", "integrar",
)


def _is_howto(question: str) -> bool:
    """How-to real (instrucción operativa), guard para los filtros/inventarios de
    catálogo. Preciso a propósito: usa "como" + VERBOS COMPLETOS, no los roots amplios
    de _is_asset_seeking_query — que dan falso positivo en SUSTANTIVOS de inventario
    (conect·ores, model import, referencia·s) y bloqueaban consultas de catálogo."""
    q = norm_text(question)
    if q.startswith("como ") or " como " in f" {q} ":
        return True
    # verbos por PALABRA COMPLETA (no substring): "conecto" NO debe matchear dentro de
    # "conectores", ni "importar" dentro de "model import".
    return bool(set(re.findall(r"[a-z]+", q)) & set(_HOWTO_VERBS))


def _catalog_module():
    """Importa `catalog_service` (vive en tools/catalog) de forma perezosa y segura.
    Devuelve (módulo, cat_dir) o (None, "") si no está disponible."""
    import os as _os
    import sys as _sys
    from config import BASE_DIR
    svc_dir = str(BASE_DIR / "tools" / "catalog")
    if svc_dir not in _sys.path:
        _sys.path.insert(0, svc_dir)
    import catalog_service as _cat
    cat_dir = _os.getenv("DANWOR_CATALOG_DIR", "").strip() or str(BASE_DIR / "catalog_local")
    return _cat, cat_dir


def _visible_catalog(entries, cat_dir):
    """Sin los tiles retirados lógicamente del Catálogo (``catalog_governance``): el asistente no los cita."""
    from webapp.services import catalog_governance
    return catalog_governance.visible_entries(entries, cat_dir)


def _find_matching_catalog(question: str, pack_name: str):
    """Mejor flujo del catálogo (evidencia real publicada) para la consulta, o None.
    Lee catalog_local (runtime); si está vacío/ausente → None y el router cae a su
    comportamiento normal (template/sección). El catálogo NUNCA rompe el routing."""
    try:
        _cat, cat_dir = _catalog_module()
        entries = _visible_catalog(_cat.load_catalog(cat_dir), cat_dir)
        return _cat.best_domain_match(question, entries) if entries else None
    except Exception:  # noqa: BLE001 — el catálogo nunca debe romper el routing
        return None


def _list_cds_names() -> list[str]:
    """Nombres de las CDS views publicadas en el catálogo de APIs (APIs/<name>.md).
    Lee catalog_local (runtime); [] si no existe. Nunca rompe el routing."""
    try:
        import os as _os
        from config import BASE_DIR
        cat_dir = _os.getenv("DANWOR_CATALOG_DIR", "").strip() or str(BASE_DIR / "catalog_local")
        apis_dir = _os.path.join(cat_dir, "APIs")
        if not _os.path.isdir(apis_dir):
            return []
        return [f[:-3] for f in _os.listdir(apis_dir) if f.endswith(".md")]
    except Exception:  # noqa: BLE001 — el catálogo nunca debe romper el routing
        return []


def _find_matching_cds(question: str):
    """Nombre técnico de una CDS view publicada mencionado en la consulta, o None.
    Señal muy precisa: si la pregunta nombra una CDS del catálogo de APIs (ej.
    'ZCDS_DSP_FACT_MCHB', o el artefacto con prefijo '1TR_ZCDS_...'), la respuesta es
    su código/definición. Match por substring sobre los nombres reales de APIs/ (así
    tolera prefijos de transporte); ante varios, gana el nombre más largo (más
    específico)."""
    q_upper = (question or "").upper()
    hits = [n for n in _list_cds_names() if "ZCDS" in n.upper() and n.upper() in q_upper]
    return max(hits, key=len) if hits else None


_CDS_TERMS = (
    "cds", "cds view", "cds views", "vista cds", "vistas cds", "extractor",
    "extractores", "api corporativa", "apis corporativas", "api de extraccion",
)


def _is_cds_inventory_query(question: str) -> bool:
    """Inventario de CDS/extractores: '¿qué CDS tenemos armadas?', '¿qué extractores
    hay?'. Distinto de un how-to ('cómo creo una CDS' → template) o de nombrar una CDS
    puntual. La respuesta es el inventario real del catálogo de APIs, no un template."""
    if _is_asset_seeking_query(question) or _is_conceptual_or_comparative_query(question):
        return False   # how-to o "template CDS" (→ asset) o comparativa no son inventario
    q = norm_text(question)
    has_cds = any(t in q for t in _CDS_TERMS)
    has_inventory = _is_availability_query(question) or any(t in q for t in _INVENTORY_TERMS)
    return has_cds and has_inventory


def _cds_inventory():
    """Inventario real de CDS views del catálogo de APIs, agrupado FACT/DIM/otras.
    None si no hay ninguna."""
    names = sorted(n for n in _list_cds_names() if "ZCDS" in n.upper())
    if not names:
        return None
    fact = [n for n in names if "_FACT_" in n.upper()]
    dim = [n for n in names if "_DIM_" in n.upper()]
    other = [n for n in names if n not in fact and n not in dim]
    return {"names": names, "fact": fact, "dim": dim, "other": other}


_CONNECTIVITY_TERMS = (
    "conexion", "conexiones", "conectividad", "conector", "conectores",
    "origenes de datos", "origen de datos", "fuentes de datos", "fuente de datos",
)
_INVENTORY_TERMS = (
    # interrogativos / listado
    "cuales", "cuantas", "cuantos", "que tipos", "listado", "lista de", "inventario",
    # verbos de cobertura / posesión (resuelto/implementado/cubierto/manejamos/usamos…)
    "resuelt", "implementad", "conectad", "cubiert", "cubrimos", "cubre", "cubrir",
    "manejamos", "usamos", "contamos", "trabajamos con", "hemos",
)


def _is_connectivity_inventory_query(question: str) -> bool:
    """Consulta de INVENTARIO de conectividad: '¿qué conexiones tenemos?', '¿qué
    orígenes de datos hay?'. Distinta de un how-to ('cómo conectar X') o de una
    conexión puntual ('configurar PostgreSQL'). Para estas, la respuesta es el
    catálogo de Arquitectura & Conectividad (la evidencia real, no una sección)."""
    if _is_howto(question) or _is_conceptual_or_comparative_query(question):
        return False   # how-to o comparativa/conceptual no son inventario
    q = norm_text(question)
    has_conn = any(t in q for t in _CONNECTIVITY_TERMS)
    has_inventory = _is_availability_query(question) or any(t in q for t in _INVENTORY_TERMS)
    return has_conn and has_inventory


def _connections_inventory(pack_name: str):
    """Resumen real del catálogo de conexiones: tipos y clientes. None si vacío."""
    try:
        _cat, cat_dir = _catalog_module()
        conns = _cat.load_architecture_connections(cat_dir)
        if not conns:
            return None
        types: dict[str, int] = {}
        clients: set[str] = set()
        for c in conns:
            label = str(getattr(c, "type_label", "") or getattr(c, "type_id", "") or "").strip()
            if label:
                types[label] = types.get(label, 0) + 1
            cli = str(getattr(c, "cliente", "") or "").strip()
            if cli:
                clients.add(cli)
        if not types:
            return None
        return {"types": sorted(types), "clients": sorted(clients)}
    except Exception:  # noqa: BLE001 — el catálogo nunca debe romper el routing
        return None





def _unregistered_connection_type(question: str) -> str | None:
    """Detecta un tipo explicito en preguntas de inventario, sin catalogo."""
    q = norm_text(question)

    match = re.search(
        r"\bconexiones\s+([a-z][a-z0-9_/-]*)\s+"
        r"(?:tenemos|hay|estan|estan disponibles)\b",
        q,
    )
    if not match:
        return None

    candidate = match.group(1)
    if candidate in {
        "que", "cuales", "cuantas", "tenemos", "disponibles",
        "resueltas", "implementadas", "de", "en", "para",
    }:
        return None

    return candidate

def _filtered_connection_inventory(question: str, pack_name: str):
    """Inventario filtrado por tipo y cliente, con resultados navegables."""
    try:
        catalog, catalog_dir = _catalog_module()
        connections = catalog.load_architecture_connections(catalog_dir)
        def words(value):
            return " " + re.sub(
                r"[^\w]+", " ", norm_text(value)
            ).strip() + " "

        normalized_question = words(question)

        type_ids = {
            conn.type_id for conn in connections
            if conn.type_id and any(
                words(candidate) in normalized_question
                for candidate in (conn.type_id, conn.type_label)
                if candidate and words(candidate).strip()
            )
        }
        if len(type_ids) != 1:
            if not type_ids:
                requested_type = _unregistered_connection_type(question)
                if requested_type:
                    return (
                        ResultSet("list", total=0, items=()),
                        requested_type.upper(),
                        None,
                    )
            return None

        selected_type = next(iter(type_ids))
        selected = catalog.connections_for_type(connections, selected_type)

        clients = {
            conn.cliente.casefold(): conn.cliente
            for conn in connections if conn.cliente
        }
        mentioned_clients = {
            key for key, name in clients.items()
            if words(name) in normalized_question
        }

        if mentioned_clients:
            selected = [
                conn for conn in selected
                if conn.cliente.casefold() in mentioned_clients
            ]

        groups = {}
        for conn in selected:
            groups.setdefault(conn.cliente.casefold(), conn)

        items = []
        for conn in sorted(groups.values(), key=lambda c: c.cliente.casefold()):
            url = (
                f"/catalog/connections/detail?cliente={quote(conn.cliente)}"
                f"&type_id={quote(conn.type_id)}&pack={quote(pack_name)}"
            )
            items.append(ResultItem(
                kind="catalog_connection",
                ref=f"{conn.cliente}:{conn.type_id}",
                title=f"{conn.cliente} - {conn.type_label}",
                subtitle="Arquitectura & Conectividad",
                url=url,
                mode="embed",
            ))

        matched_client = (
            clients[next(iter(mentioned_clients))]
            if len(mentioned_clients) == 1 else None
        )
        result = ResultSet("list", total=len(items), items=tuple(items))
        return result, selected_type, matched_client

    except Exception as exc:
        raise RuntimeError("connection_inventory_unavailable") from exc


def _connectivity_catalog_action(pack_name: str) -> AssistantRouteAction | None:
    """Botón a la pestaña Catálogo del módulo 01 (Arquitectura & Conectividad), donde
    vive el catálogo de conexiones por tipo/cliente."""
    mod = next((m for m in list_modules(pack_name) if m.stem.startswith("01_")), None)
    if not mod:
        return None
    return AssistantRouteAction(
        "Ver el catálogo",
        f"/modules/{quote(mod.stem)}?pack={quote(pack_name)}&tab=catalogo",
    )


_DOMAIN_TERMS = (
    "modelo de datos", "modelos de datos", "modelo analitico", "modelos analiticos",
    "dominio", "dominios", "flujo", "flujos", "caso de uso", "casos de uso",
)


def _is_domain_inventory_query(question: str) -> bool:
    """Inventario de dominios / modelos de datos: '¿qué modelos de datos tenemos
    desarrollados?', '¿qué dominios hay?'. Distinto de un how-to o de un dominio puntual
    ('modelo de datos para despachos' → lo resuelve el lead de disponibilidad antes)."""
    if _is_asset_seeking_query(question) or _is_conceptual_or_comparative_query(question):
        return False   # how-to o comparativa/conceptual (ej. "Power BI consume modelos?")
    q = norm_text(question)
    has_domain = any(t in q for t in _DOMAIN_TERMS)
    has_inventory = _is_availability_query(question) or any(t in q for t in _INVENTORY_TERMS)
    return has_domain and has_inventory


def _navigation_route(nav, question: str) -> "AssistantRoute":
    """``NavigationResult`` → ``AssistantRoute``. Modo de cada acción: "embed" (por defecto, carga en el slot del Catálogo) · "tab:<pestaña>" (activa esa pestaña en la página) · "link" (navega) · "ask:<pregunta>" (reenvía esa pregunta al chat)."""
    def _action(a: tuple) -> AssistantRouteAction:
        mode = a[2] if len(a) > 2 else "embed"
        return AssistantRouteAction(a[0], a[1], embed=mode == "embed", activate_tab=mode.split(":", 1)[1] if mode.startswith("tab:") else "", ask=mode.split(":", 1)[1] if mode.startswith("ask:") else "")
    return AssistantRoute(nav.message, tuple(_action(a) for a in nav.actions), question, result=nav.result, state=nav.state, keep_state=nav.keep_state,
                          references=tuple(_action(a) for a in nav.references))


def _domains_catalog_action(pack_name: str) -> AssistantRouteAction | None:
    """Botón a la pestaña Catálogo del módulo 04 (Modelado), donde vive el catálogo de
    dominios/flujos publicados."""
    mod = next((m for m in list_modules(pack_name) if m.stem.startswith("04_")), None)
    if not mod:
        return None
    return AssistantRouteAction(
        "Ver el catálogo de dominios",
        f"/modules/{quote(mod.stem)}?pack={quote(pack_name)}&tab=catalogo",
    )


def _find_matching_connection(question: str, pack_name: str):
    """Conexión publicada (evidencia real) cuyo OBJETO matchea la consulta, o None.
    Match fuerte: un token del objeto de la pregunta (ej. 'postgresql', 'mssql')
    coincide con la identidad de la conexión (nombre técnico / type_label / type_id /
    nombre funcional). Así "cómo configurar PostgreSQL" ofrece la conexión PostgreSQL
    que un cliente ya tiene resuelta, en vez de un how-to genérico. Lee catalog_local
    (runtime); si está vacío → None. NUNCA rompe el routing."""
    try:
        object_tokens = _query_object_tokens(question)
        if not object_tokens:
            return None
        _cat, cat_dir = _catalog_module()
        conns = _cat.load_architecture_connections(cat_dir)
        if not conns:
            return None
        for conn in conns:
            identity = norm_text(" ".join(str(part or "") for part in (
                getattr(conn, "connection", ""), getattr(conn, "type_label", ""),
                getattr(conn, "type_id", ""), getattr(conn, "business_name", ""),
            )))
            if object_tokens & set(identity.split()):
                return conn
        return None
    except Exception:  # noqa: BLE001 — el catálogo nunca debe romper el routing
        return None


# ── Filtros de catálogo por FACETA / VEREDICTO ───────────────────────────────
# Responden "¿qué conexiones usan adaptador ABAP / cloud connector / model import?"
# y "¿qué referencias reutilizables tenemos?" escaneando el catálogo REAL. Gate
# estricto (no how-to, no comparativa/conceptual, contexto de catálogo) para NO
# secuestrar consultas que ya rutean bien. Determinístico, cero tokens.

_GENERAL_EXPLAIN = (
    "El usuario consultó por una capacidad/atributo del catálogo y YA vio la respuesta "
    "basada en nuestro INVENTARIO interno; ahora eligió una respuesta GENERAL. Explicá a "
    "nivel producto SAP Datasphere / BDC: qué es la capacidad consultada y qué tipos de "
    "conexión, adaptadores o artefactos la soportan en general. NO te limites a nuestro "
    "inventario ni repitas el 'no tenemos' del catálogo — eso ya lo vio."
)

# "Explicame vos" sobre una guía externa que resuelve la acción pedida: el modelo
# solo conoce su título y su enlace, así que no puede contar qué dice.
_UNREAD_RESOURCE_EXPLAIN = (
    "El usuario YA recibió el enlace a la guía interna «{title}» ({url}). De esa guía solo "
    "conocés el título y el enlace: NO leíste su contenido. No le atribuyas pasos, requisitos "
    "ni recomendaciones, ni digas qué incluye; remití a la guía para el procedimiento. Si "
    "agregás orientación general del producto, aclará que no proviene de la guía."
)

# Directiva análoga a _GENERAL_EXPLAIN pero para cuando NO hubo ningún match
# local en absoluto (route() -> None, ver AssistantRoutingService.
# no_local_evidence_explain): el usuario ya vio la respuesta grounded al
# módulo activo indicando que el contenido interno no cubre el tema, y ahora
# pidió una respuesta general. A diferencia de _GENERAL_EXPLAIN (que reancla
# a un módulo cuyo scope SÍ cubre el tema, solo que el catálogo no tenía
# inventario), acá no existe ningún módulo correcto al que anclarse -- por
# eso el caller pasa general=True a AssistantChatService.ask(), que omite
# el scope block del módulo activo en vez de confiar en esta directiva sola.
_NO_LOCAL_COVERAGE_EXPLAIN = (
    "El usuario preguntó algo que el contenido interno de Danwor no cubre — ni en "
    "el módulo activo ni en el resto del marco — y ya vio una respuesta grounded "
    "indicándolo. Ahora pidió una respuesta GENERAL: respondé con tu conocimiento "
    "general de SAP Datasphere / Business Data Cloud (BDC) sobre el tema, sin "
    "simular que es contenido curado por Danwor ni inventar una postura "
    "metodológica Danwor que no existe para este tema."
)


def _conn_feature_labels(mod, conn) -> set:
    try:
        states = mod.connection_feature_states([conn]) if hasattr(mod, "connection_feature_states") else []
        return {norm_text(str(s.get("label") or "")) for s in states if s.get("enabled")}
    except Exception:  # noqa: BLE001
        return set()


def _find_connection_facet(question: str):
    """Filtro de conexiones por faceta → (etiqueta, [labels que matchean], total) o None."""
    if _is_howto(question) or _is_conceptual_or_comparative_query(question):
        return None
    q = norm_text(question)
    if not (any(t in q for t in _CONNECTIVITY_TERMS) or "catalogo" in q):
        return None
    try:
        _cat, cat_dir = _catalog_module()
        conns = _cat.load_architecture_connections(cat_dir)
    except Exception:  # noqa: BLE001
        return None
    if not conns:
        return None
    seen, uniq = set(), []
    for c in conns:
        k = (getattr(c, "cliente", ""), getattr(c, "connection", ""), getattr(c, "type_id", ""))
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    facet = None
    if "adaptador" in q or "adapter" in q:
        for tok in ("abap", "jdbc", "odata", "mssql", "camel"):
            if tok in q:
                facet = (f"adaptador {tok.upper()}",
                         lambda c, mod, t=tok: t in norm_text(getattr(c, "adapter", "")))
                break
    if facet is None and "cloud connector" in q:
        facet = ("Cloud Connector", lambda c, mod: bool(getattr(c, "cloud_connector", False)))
    if facet is None:
        for label, keys in (("Model Import", ("model import", "importacion de modelos")),
                            ("Remote Tables", ("remote tables", "tablas remotas")),
                            ("Data Flows", ("data flows", "data flow", "flujos de datos")),
                            ("Replication Flows", ("replication flows", "replication flow", "flujos de replicacion"))):
            if any(kk in q for kk in keys):
                facet = (label, lambda c, mod, ln=norm_text(label): ln in _conn_feature_labels(mod, c))
                break
    if facet is None:
        return None
    label, pred = facet
    matches = [f"{c.cliente} · {c.connection} ({c.type_label})" for c in uniq if pred(c, _cat)]
    return (label, matches, len(uniq))


_VERDICT_QUERY = (
    (("referencia danwor", "referencias danwor", "reutilizable", "reutilizables", "plena", "plenas"), "plena"),
    (("nota de especificidad", "reserva puntual", "con reserva"), "buena"),
    (("con reservas", "no copiar", "inspiracion conceptual", "parcial", "parciales"), "parcial"),
)


def _find_flow_verdict(question: str):
    """Filtro de flujos por veredicto ("referencias reutilizables"→plena, etc.) →
    (veredicto, [entries]) o None."""
    if _is_howto(question) or _is_conceptual_or_comparative_query(question):
        return None
    q = norm_text(question)
    verdict = next((v for keys, v in _VERDICT_QUERY if any(k in q for k in keys)), None)
    if verdict is None:
        return None
    try:
        _cat, cat_dir = _catalog_module()
        entries = _visible_catalog(_cat.load_catalog(cat_dir), cat_dir)
    except Exception:  # noqa: BLE001
        return None
    if not entries:
        return None
    seen, matches = set(), []
    for e in entries:
        if str(getattr(e, "veredicto", "")).lower() != verdict:
            continue
        k = (e.cliente, e.dominio)
        if k not in seen:
            seen.add(k)
            matches.append(e)
    return (verdict, matches)


class AssistantRoutingService:
    """Resolve curated navigation before falling back to the LLM."""

    def route(
        self,
        document: ModuleDocument,
        question: str,
        pack_name: str,
        active_section: str = "",
        context: QueryContext | None = None,
    ) -> AssistantRoute | None:
        question = (question or "").strip()
        if not question:
            return None
        # Navegación a activos internos del Hub («ver informe de cliente para X»): si la pregunta pide ABRIR un recurso existente, la respuesta es el acceso a ese recurso
        # (acción estructurada), no una explicación recuperada de contenido. Sin intención de navegación → sigue el flujo normal.
        nav = assistant_navigation.resolve(question, pack_name, document.summary.stem, context)
        if nav is not None:
            return _navigation_route(nav, question)
        stem = document.summary.stem
        source = document.source
        # Skip posicional: si en el camino descartamos una recomendación por ser la
        # sección donde el usuario YA está, lo recordamos para el fallback final.
        suppressed: tuple[str, str] | None = None

        # CDS individual por nombre técnico: si la consulta nombra una CDS view
        # publicada (ej. "ZCDS_DSP_FACT_MCHB" o el artefacto "1TR_ZCDS_..."), la
        # respuesta más precisa es su código/definición del catálogo de APIs.
        cds_name = _find_matching_cds(question)
        if cds_name:
            url = f"/catalog/cds?name={quote(cds_name)}&pack={quote(pack_name)}"
            refs = assistant_refs.References()
            return AssistantRoute(
                f"**{refs(cds_name, AssistantRouteAction('Ver la CDS view', url, embed=True))}** es una CDS view del "
                f"catálogo de APIs corporativas de extracción. Desde su nombre abrís su definición y código.",
                (), question, references=refs.tuple(),
            )

        # Inventario de CDS ("¿qué CDS tenemos armadas?"): la respuesta es el catálogo
        # REAL de APIs corporativas (los extractores ya construidos), no un template.
        if _is_cds_inventory_query(question):
            inv = _cds_inventory()
            if inv:
                def _subj(name: str) -> str:
                    up = name.upper()
                    for mk in ("_FACT_", "_DIM_"):
                        i = up.find(mk)
                        if i != -1:
                            return name[i + len(mk):]
                    return name.rsplit("_", 1)[-1]
                refs = assistant_refs.References()

                def _linked(names: list[str]) -> str:
                    return ", ".join(
                        refs(_subj(n), AssistantRouteAction(_subj(n) if n in inv["other"] else f"{'FACT' if n in inv['fact'] else 'DIM'} · {_subj(n)}",
                                                            f"/catalog/cds?name={quote(n)}&pack={quote(pack_name)}", embed=True))
                        for n in names
                    )
                bullets = []
                if inv["fact"]:
                    bullets.append(f"- **FACT** ({len(inv['fact'])}): {_linked(inv['fact'])}")
                if inv["dim"]:
                    bullets.append(f"- **DIM** ({len(inv['dim'])}): {_linked(inv['dim'])}")
                if inv["other"]:
                    bullets.append(f"- **Otras** ({len(inv['other'])}): {_linked(inv['other'])}")
                message = (
                    f"En el catálogo de **APIs corporativas de extracción** tenemos "
                    f"{len(inv['names'])} CDS views ya armadas:\n\n" + "\n".join(bullets)
                )
                return AssistantRoute(message, (), question, references=refs.tuple())

        # Catálogo primero para consultas de DISPONIBILIDAD ("¿tenemos X?"): un flujo
        # REAL publicado es mejor respuesta —y evidencia— que ofrecer un template para
        # construirlo. Solo lidera si matchea a nivel dominio (umbral fuerte); si el
        # catálogo está vacío, no devuelve nada y sigue el flujo normal.
        # Si la consulta nombra una LÍNEA DE NEGOCIO, la autoridad es la clasificación efectiva (la resolvió `assistant_navigation` más arriba): este emparejamiento por rótulo de dominio legado
        # («Ventas» como dominio ≠ línea de negocio) no puede sustituirla.
        if (_is_availability_query(question) and not _is_conceptual_or_comparative_query(question)
                and not assistant_navigation.names_line_of_business(question)):
            cat_entry = _find_matching_catalog(question, pack_name)
            if cat_entry is not None:
                label = f"{cat_entry.cliente} · {cat_entry.dominio}".strip(" ··")
                url = (f"/catalog/flow?cliente={quote(cat_entry.cliente)}"
                       f"&dominio={quote(cat_entry.dominio)}&flow={quote(cat_entry.entry_id)}"
                       f"&pack={quote(pack_name)}")
                # Una consulta de EXISTENCIA confirma e identifica el recurso; no le atribuye ninguna evaluación (el veredicto legado «mirada Danwor» y su ícono ya no se muestran acá,
                # y tampoco se lo reemplaza por el Juicio vigente: eso es otra pregunta, que se resuelve con «ver assessment de …»).
                refs = assistant_refs.References()
                return AssistantRoute(
                    f"Sí — ya tenemos esto implementado: **{refs(label, AssistantRouteAction('Ver en el catálogo', url, embed=True))}**. "
                    f"Miralo en el catálogo.",
                    (), question, references=refs.tuple(),
                )

        # Conexión como evidencia: para how-tos de configuración/conexión ("cómo
        # configurar/conectar X") —o disponibilidad— cuyo objeto YA tenemos resuelto
        # como conexión publicada, la conexión REAL lidera como referencia, en vez de
        # un how-to genérico (o, peor, un recurso tangencial por verbo compartido).
        if (
            (_is_asset_seeking_query(question) or _is_availability_query(question))
            and not _is_conceptual_or_comparative_query(question)
            and not _is_connectivity_inventory_query(question)
        ):
            conn = _find_matching_connection(question, pack_name)

            if conn is not None and _is_howto(question):
                question_platforms = _asset_platform_axes(question)
                connection_platforms = _asset_platform_axes(
                    " ".join(
                        str(value or "")
                        for value in (
                            conn.connection,
                            conn.type_label,
                            conn.type_id,
                            conn.business_name,
                        )
                    )
                )

                connection_name_tokens = set(norm_text(conn.connection).split())
                explicit_connection = bool(
                    _query_object_tokens(question) & connection_name_tokens
                )

                if (
                    question_platforms
                    and not question_platforms.issubset(connection_platforms)
                    and not explicit_connection
                ):
                    conn = None

            if conn is not None:
                label = f"{conn.cliente} · {conn.type_label}".strip(" ··")
                url = (f"/catalog/connections/detail?cliente={quote(conn.cliente)}"
                       f"&type_id={quote(conn.type_id)}&pack={quote(pack_name)}")
                refs = assistant_refs.References()
                linked = refs(conn.connection, AssistantRouteAction("Ver la conexión en el catálogo", url, embed=True))
                return AssistantRoute(
                    f"Referencia: **{conn.cliente}** ya tiene una conexión "
                    f"**{linked}** ({conn.type_label}) resuelta en Datasphere. "
                    f"Mirá cómo está configurada en el catálogo.",
                    (), question, references=refs.tuple(),
                )

        # Inventario de conectividad ("¿qué conexiones tenemos resueltas?"): no hay un
        # objeto puntual, pero la evidencia es el catálogo de Arquitectura & Conectividad.
        # Respondemos con el inventario REAL (tipos + clientes) y deep-link al catálogo,
        # en vez de derivar a una sección genérica.
        if _is_connectivity_inventory_query(question):
            try:
                filtered = _filtered_connection_inventory(question, pack_name)
            except RuntimeError as exc:
                if str(exc) != "connection_inventory_unavailable":
                    raise
                return AssistantRoute(
                    "No pudimos consultar el catalogo de conexiones "
                    f"para responder tu pregunta: {question}. "
                    "Intenta nuevamente.",
                    (),
                    question,
                )
            if filtered is not None:
                results, connection_type, client = filtered
                context = f" de {client}" if client else ""

                if not results.items:
                    return AssistantRoute(
                        f"No encontramos conexiones {connection_type}{context} "
                        "en nuestro catalogo con los filtros solicitados.",
                        (),
                        question,
                    )

                count = results.total
                group_label = "grupo" if count == 1 else "grupos"
                return AssistantRoute(
                    f"Encontr\u00e9 {count} {group_label} de conexiones "
                    f"{connection_type}{context} en nuestro cat\u00e1logo. "
                    "Eleg\u00ed cu\u00e1l quer\u00e9s consultar.",
                    (),
                    question,
                    result=results,
                )
            inv = _connections_inventory(pack_name)
            action = _connectivity_catalog_action(pack_name)
            if inv and action:
                clientes = ", ".join(inv["clients"])
                n_t, n_c = len(inv["types"]), len(inv["clients"])
                lead = (
                    f"En el catálogo de **Arquitectura & Conectividad** tenemos {n_t} "
                    f"tipo{'s' if n_t != 1 else ''} de conexión resuelto{'s' if n_t != 1 else ''} "
                    f"en {n_c} cliente{'s' if n_c != 1 else ''} ({clientes}):"
                )
                bullets = "\n".join(f"- **{t}**" for t in inv["types"])
                message = f"{lead}\n\n{bullets}"
                return AssistantRoute(message, (action,), question)

        # Inventario de dominios / modelos de datos ("¿qué modelos de datos / dominios
        # tenemos desarrollados?"): la evidencia es el catálogo de flujos publicados, no
        # una sección de otro módulo. Respondemos con el inventario REAL (dominios +
        # cliente + veredicto) y un botón por dominio que abre el flujo en el slot.
        if _is_domain_inventory_query(question) and not assistant_navigation.is_methodological(question):
            summary = assistant_navigation.inventory_summary(pack_name, stem)         # resumen agregado y acotado (no el inventario completo ni un botón por modelo)
            if summary is not None:
                return _navigation_route(summary, question)

        # Filtro de conexiones por faceta ("¿qué conexiones usan adaptador ABAP / cloud
        # connector / model import?"): escanea el catálogo real. Sin match → afirma el
        # "no" con evidencia + "Explicame vos" (explain_module).
        facet = _find_connection_facet(question)
        if facet is not None:
            f_label, f_matches, f_total = facet
            cat_action = _connectivity_catalog_action(pack_name)
            # verbo según la faceta (adapter/cloud connector "usan"; features "tienen")
            _feat = not (f_label.lower().startswith("adaptador") or f_label == "Cloud Connector")
            v_pl, v_sg = ("tienen habilitado", "tiene habilitado") if _feat else ("usan", "usa")
            _asumo = ("Asumiendo que buscás **capital interno** (nuestro catálogo de "
                      "Arquitectura & Conectividad — orígenes y fuentes de datos)")
            # cierre tras la lista: `---` fuerza un párrafo aparte (si no, markdown lo
            # absorbe como último bullet). En el caso sin lista va inline.
            _cierre = "Si en cambio querías una respuesta general, hacé click en «Explicame vos»."
            if f_matches:
                bullets = "\n".join(f"- **{mm}**" for mm in f_matches[:12])
                acts = ((cat_action,) if cat_action else ())
                return AssistantRoute(
                    f"{_asumo}: {len(f_matches)} de las {f_total} conexiones disponibles "
                    f"{v_pl} **{f_label}**.\n\n{bullets}\n\n---\n\n{_cierre}",
                    acts, question, stem, explain_prompt=_GENERAL_EXPLAIN,
                )
            return AssistantRoute(
                f"{_asumo}: ninguna de las {f_total} conexiones disponibles {v_sg} "
                f"**{f_label}**. {_cierre}",
                (), question, stem, explain_prompt=_GENERAL_EXPLAIN,
            )

        # Filtro de flujos por veredicto ("¿qué referencias reutilizables tenemos?").
        verdict_hit = _find_flow_verdict(question)
        if verdict_hit is not None:
            v_verdict, v_matches = verdict_hit
            v_label = {"plena": "referencia Danwor reutilizable",
                       "buena": "reutilizable con nota de especificidad",
                       "parcial": "inspiración conceptual con reservas"}.get(v_verdict, v_verdict)
            if v_matches:
                refs = assistant_refs.References()
                bullets = "\n".join(
                    f"- {e.icon} **" + refs(f"{e.cliente} · {e.dominio}", AssistantRouteAction(
                        f"{e.cliente} · {e.dominio}",
                        (f"/catalog/flow?cliente={quote(e.cliente)}"
                         f"&dominio={quote(e.dominio)}&flow={quote(e.entry_id)}"
                         f"&pack={quote(pack_name)}"),
                        embed=True,
                    )) + "**"
                    for e in v_matches
                )
                _tiene = "tiene" if len(v_matches) == 1 else "tienen"
                _flujo = "flujo desarrollado" if len(v_matches) == 1 else "flujos desarrollados"
                return AssistantRoute(
                    f"Asumiendo que buscás **capital interno** (nuestro catálogo de dominios / "
                    f"modelos de datos): {len(v_matches)} {_flujo} {_tiene} mirada Danwor "
                    f"**{v_verdict}** ({v_label}).\n\n{bullets}\n\n---\n\n"
                    f"Si en cambio querías una respuesta general, hacé click en «Explicame vos».",
                    (), question, stem, explain_prompt=_GENERAL_EXPLAIN, references=refs.tuple(),
                )
            return AssistantRoute(
                f"Asumiendo que buscás **capital interno** (nuestro catálogo de dominios): "
                f"por ahora ningún flujo tiene mirada Danwor **{v_verdict}** ({v_label}). "
                f"Si en cambio querías una respuesta general, hacé click en «Explicame vos».",
                (), question, stem, explain_prompt=_GENERAL_EXPLAIN,
            )

        multiple_assets = _find_matching_assets(
            question, stem, source, pack_name=pack_name,
        )
        if multiple_assets:
            resources = _resource_result(multiple_assets, pack_name)
            if resources is not None:
                return AssistantRoute(
                    "Encontré varios recursos curados que pueden ayudarte. Elegí cuál querés abrir.",
                    (),
                    question,
                    result=resources,
                )

        # Una consulta operativa puede tener varios recursos igualmente
        # pertinentes. Ofrecemos alternativas sin elegir uno arbitrariamente.
        tied_assets = _find_cross_module_asset_ties(
            question, stem, pack_name=pack_name,
        )
        if tied_assets:
            resources = _resource_result(tied_assets, pack_name)
            if resources is not None:
                return AssistantRoute(
                    "Encontré estas alternativas: "
                    + " | ".join(str(asset.get("description") or "Recurso curado") for asset in tied_assets)
                    + ". Elegí cuál querés abrir.",
                    (),
                    question,
                    result=resources,
                )

        local_section = _find_matching_section(question, source)
        local_asset = _find_matching_asset(
            question, str(document.summary.path), source, allow_strong=True,
        )
        # Un recurso local no tapa al de otro módulo que declara resolver justo la
        # acción pedida (`action_roots`): "instalar SAP Business Data Cloud" desde
        # Seguridad no es el template de roles.
        cross_asset = None
        if not local_asset or not _asset_resolves_declared_action(question, local_asset):
            cross_asset = _find_cross_module_asset(
                question, stem, allow_strong=True, pack_name=pack_name,
            )
        if local_asset and cross_asset and not _asset_resolves_declared_action(question, cross_asset):
            cross_asset = None
        asset = cross_asset or local_asset
        cross_section = None
        # Un local match DÉBIL no debe tapar un cross-module mucho más fuerte
        # (forensic: "Configuración de Espacios"=18 por compartir con "conexión"
        # la familia de variante conect/conex de `_routing_token_variants` — le
        # ganaba SIEMPRE a "Streaming Read..."=96 en otro módulo porque el
        # cross-module ni se calculaba). `< 20` reusa el MISMO umbral que
        # `_should_pair_section_with_asset` ya usa para "score alto = señal
        # fuerte del propio matcher" (core/routing_scorers.py) — no es una
        # constante nueva. Un local FUERTE (>=20) sigue sin abrir competencia:
        # comparar siempre por score le cede la respuesta a apéndices/glosarios
        # cross-module con vocabulario amplio (ej. una pregunta de Data Product
        # perdía contra un apéndice que puntuaba 136 por eso, ver PR ticket).
        local_score = local_section.get("score", 0) if local_section else 0
        if asset and local_score < 20:
            q_low = norm_text(question)
            conn_query = any(t in q_low for t in ("odbc", "odata", "conexion", "conexión"))
            hint = _reporting_section_hint(question, pack_name)
            cross_module = _find_cross_module_section(question, stem, pack_name)
            if conn_query:
                # Protocolo/conexión: el hint ("Conexión de Herramientas Externas")
                # es el más preciso, tiene prioridad.
                cross_section = hint or cross_module
            else:
                # En el resto gana el match cross-module más fuerte; el hint de
                # reporting (Estrategia de Reporting genérica) queda de respaldo.
                # Evita que "modelo analítico" desvíe una consulta de naming.
                cross_section = cross_module or hint

        if asset:
            asset_module = str(asset.get("_module") or stem)
            asset_label = str(asset.get("description") or "recurso técnico")
            # Mismo scorer para ambos (_score_section_candidate), así que el
            # score es comparable: si los dos existen, gana el más fuerte; si
            # sólo uno existe (el caso de siempre), gana ese sin cambios.
            if local_section and cross_section:
                section = local_section if local_score >= cross_section.get("score", 0) else cross_section
            else:
                section = local_section or cross_section
            if section and not _should_pair_section_with_asset(question, section):
                section = None
            # Si la sección que lideraría es donde el usuario YA está, no la
            # re-recomendamos: la soltamos y dejamos que el recurso lidere.
            if section and _is_current_section(str(section.get("heading") or ""),
                                               str(section.get("module") or stem), stem, active_section):
                suppressed = (_display_heading(str(section.get("heading") or "")), str(section.get("heading") or ""))
                section = None
            actions: list[AssistantRouteAction] = []
            refs = assistant_refs.References()
            # La sección lidera (y el asset pasa a "recurso relacionado") cuando:
            #  (a) es una pregunta comparativa cuyos ejes el asset no cubre, o
            #  (b) NO hay intención operativa (how-to) y sí hay sección que matchea.
            # Así "qué es X", "X vs Y" o "cómo nombro/qué prefijo" abren la sección
            # metodológica en vez de un recurso tangencial; las how-to ("cómo
            # conecto/configuro/creo") siguen liderando con el recurso.
            has_intent = _is_asset_seeking_query(question) or _asset_resolves_declared_action(question, asset)
            asset_is_related = (
                _is_conceptual_asset_question(question)
                and not _asset_covers_question_axes(question, asset)
            ) or (section is not None and not has_intent)
            if asset_is_related:
                is_comparative = _is_conceptual_or_comparative_query(question)
                # `is_comparative` sigue decidiendo el ROUTING (agrupa a propósito
                # comparativas y conceptuales — ambas prefieren la sección
                # metodológica sobre un how-to, ver comentario arriba) y NO se
                # toca. Este booleano es SOLO para el COPY: distingue una
                # comparación real ("diferencia", "vs", "comparar"...) de una
                # pregunta apenas conceptual ("qué es", "qué significa",
                # "explicame"), que hoy caían en el mismo "parece comparativa" y
                # sonaban a mal diagnóstico ante algo que no compara nada.
                # Reusa `_COMPARATIVE_TERMS` (arriba, antes sólo usado por
                # `_is_conceptual_asset_question`) — sin vocabulario nuevo.
                is_genuinely_comparative = any(
                    term in norm_text(question) for term in _COMPARATIVE_TERMS
                )
                if section:
                    section_module = str(section.get("module") or stem)
                    section_heading = str(section.get("heading") or "")
                    section_label = refs(_display_heading(section_heading), AssistantRouteAction(
                        "Ir a la sección",
                        _module_url(section_module, pack_name, section_heading),
                    ))
                    explain_module = section_module
                    explain_heading = section_heading
                    if is_comparative and is_genuinely_comparative:
                        message = (
                            f"Tu pregunta parece comparativa; conviene responderla desde "
                            f"**{section_label}** antes de abrir un how-to puntual."
                        )
                    elif is_comparative:
                        message = (
                            f"Tu pregunta es conceptual; conviene responderla desde "
                            f"**{section_label}** antes de abrir un how-to puntual."
                        )
                    else:
                        message = (
                            f"Para esto conviene partir de la sección **{section_label}**."
                        )
                else:
                    explain_module = stem
                    explain_heading = ""
                    if is_genuinely_comparative:
                        message = "Tu pregunta parece comparativa; puedo explicarla en contexto metodológico."
                    else:
                        message = "Tu pregunta es conceptual; puedo explicarla en contexto metodológico."
                # El recurso "relacionado" solo se adjunta si es un match FUERTE.
                # Un asset tangencial (score bajo, ~12-15 por compartir una palabra
                # con la sección, ej. Template CDS ↔ "convención") no debe colgarse
                # de una respuesta de sección: sería ruido sin relación real.
                if asset.get("_score", 0) >= 18 and (related_action := _related_asset_action(asset, pack_name)):
                    linked = refs(asset_label, related_action)
                    message += f" También encontré un recurso relacionado: **{linked}**."
                return AssistantRoute(
                    message, tuple(actions), question, explain_module, explain_heading, references=refs.tuple(),
                )
            explain_module = asset_module
            explain_heading = ""
            if section:
                section_module = str(section.get("module") or stem)
                section_heading = str(section.get("heading") or "")
                actions.append(AssistantRouteAction(
                    "Ir a la sección",
                    _module_url(section_module, pack_name, section_heading),
                ))
                explain_module = section_module
                explain_heading = section_heading
            asset_action = _asset_action(asset, pack_name)
            linked = (refs(asset_label, asset_action)
                      if asset_action else asset_label)
            source_label = str(asset.get("_module_label") or "").strip()
            location = f" en **{source_label}**" if source_label else ""
            message = f"Encontré un recurso curado{location}: **{linked}**."
            if section:
                message += " También hay una sección metodológica relacionada."
            explain_prompt = ""
            if asset_action and is_external_url(asset_action.url) and _asset_resolves_declared_action(question, asset):
                explain_prompt = _UNREAD_RESOURCE_EXPLAIN.format(title=asset_label, url=asset_action.url)
            return AssistantRoute(
                message, tuple(actions), question, explain_module, explain_heading,
                explain_prompt=explain_prompt, references=refs.tuple(),
            )

        if local_section:
            heading = str(local_section.get("heading") or "")
            if slugify(_display_heading(heading)) == active_section:
                # Ya estás en esa sección → no la re-recomendamos; caé al fallback.
                suppressed = suppressed or (_display_heading(heading), heading)
            else:
                label = _display_heading(heading)
                refs = assistant_refs.References()
                linked = refs(label, AssistantRouteAction("Ir a la sección", _module_url(stem, pack_name, heading)))
                return AssistantRoute(
                    f"Encontré una sección del módulo que puede ayudarte: **{linked}**.",
                    (), question, stem, heading, references=refs.tuple(),
                )

        cross_section = _find_cross_module_section(question, stem, pack_name)
        if cross_section:
            target = str(cross_section.get("module") or "")
            heading = str(cross_section.get("heading") or "")
            module_label = str(cross_section.get("module_label") or target)
            refs = assistant_refs.References()
            linked = refs(_display_heading(heading), AssistantRouteAction("Ir a la sección", _module_url(target, pack_name, heading)))
            return AssistantRoute(
                f"Este tema está cubierto con más precisión en **{module_label}**, "
                f"sección **{linked}**.",
                (), question, target, heading, references=refs.tuple(),
            )

        redirect = get_out_of_scope_redirect(question, stem, pack_name)
        if redirect:
            target = _module_stem_for_number(str(redirect.get("module") or ""), pack_name)
            if target:
                return AssistantRoute(
                    str(redirect.get("message") or "Esa consulta corresponde a otro módulo."),
                    (AssistantRouteAction("Ir al módulo", _module_url(target, pack_name)),),
                    question,
                    target,
                )

        # Fallback "ya estás acá": el mejor match era la sección donde el usuario ya
        # está y no quedó nada mejor. En vez de re-recomendarla (muy básico), ofrecemos
        # otros ángulos: catálogo de dominios + "Explicame vos" (IA sobre esta sección).
        if suppressed:
            label, heading = suppressed
            actions: list[AssistantRouteAction] = []
            if (cat := _catalog_action(pack_name)):
                actions.append(cat)
            return AssistantRoute(
                f"Veo que estás en **{label}**. Si aun así el contenido no es lo que "
                f"buscabas, abordémoslo desde otro ángulo:",
                tuple(actions), question, stem, heading,
            )
        return None

    def no_local_evidence_explain(self, stem: str, active_section: str, question: str) -> AssistantRoute:
        """Affordance de "Explicame vos" para cuando route() no encontró NINGÚN
        match local (route() -> None): la respuesta grounded al módulo activo
        ya se mostró (ver webapp.routers.assistant.assistant_chat), esto sólo
        habilita pedir una respuesta GENERAL. Reusa el mismo mecanismo/forma
        (AssistantRoute.explain_module/explain_heading/explain_prompt) que ya
        consumen los filtros de catálogo con _GENERAL_EXPLAIN — no es un
        fallback paralelo — pero marca explain_general=True porque, a
        diferencia de esos filtros, no hay ningún módulo cuyo scope cubra el
        tema al que anclarse (ver AssistantChatService.ask(general=True))."""
        return AssistantRoute(
            message="",
            actions=(),
            original_question=question,
            explain_module=stem,
            explain_heading=active_section,
            explain_prompt=_NO_LOCAL_COVERAGE_EXPLAIN,
            explain_general=True,
        )
