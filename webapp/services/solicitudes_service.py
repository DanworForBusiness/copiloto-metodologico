"""Business rules for Operations requests."""
from html import escape
from html.parser import HTMLParser
from datetime import date

from webapp.services.staffing_service import REFERENCE_MONTHLY_HOURS, _allocation_label, hours_if_effective

CREATION_DATE = "Fecha_x0020_de_x0020_creaci_x00f"
DESCRIPTION = "Descripci_x00f3_n_x0020_de_x0020"
STATUS = "Status_x0020_Arquitectura"
FUNNEL = "Status_x0020_funnel"
ASSIGNEES = "Colaborador_x0020_Asignado"


class StatusCatalogError(ValueError):
    pass


def status_choices(columns):
    column = next((column for column in columns if column.get("name") == STATUS), {})
    choice = column.get("choice")
    choices = choice.get("choices") if isinstance(choice, dict) else None
    if (not isinstance(choices, list) or not choices
            or any(not isinstance(value, str) or not value.strip() for value in choices)
            or len(set(choices)) != len(choices) or column.get("readOnly")):
        raise StatusCatalogError("No se pudo obtener el catálogo de Status Arquitectura desde SharePoint. Reintentá la consulta antes de guardar.")
    return list(choices)


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain_text(value: str | None) -> str:
    parser = _PlainText()
    parser.feed(value or "")
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def select_rows(rows: list[dict], query: str, filters: dict) -> list[dict]:
    query = query.strip().casefold()
    result = []
    for row in rows:
        fields = row.get("fields", {})
        if any(value and value not in values(fields.get(key)) for key, value in filters.items()):
            continue
        if query and not any(
            query in value.casefold()
            for value in (fields.get("Title") or "", row_project_label(row), plain_text(fields.get(DESCRIPTION)))
        ):
            continue
        result.append(row)
    return sorted(result, key=created_sort_key, reverse=True)              # más nuevas primero (fuente única: metadata nativa)


def values(value) -> list[str]:
    if isinstance(value, list):
        return [label for item in value for label in values(item)]
    if isinstance(value, dict):
        value = value.get("LookupValue") or value.get("lookupValue")
    return [str(value)] if value is not None and value != "" else []

PLANNED = "Fecha_x0020_de_x0020_inicio_x002"
ACTUAL = "Fecha_x0020_de_x0020_inicio_x0020"
COMMENTS = "Comentarios_x0020_de_x0020_Arqui"
PROJECT = "Proyecto"
NARRATIVE_FIELDS = (DESCRIPTION, COMMENTS)
EDITABLE = (STATUS, "Prioridad", PROJECT, ASSIGNEES, PLANNED, ACTUAL, DESCRIPTION, COMMENTS)


def lookup_ids(fields, key):
    raw = fields.get(key + "LookupId")
    if raw is None:
        raw = fields.get(key)
        raw = raw if isinstance(raw, list) else [raw]
        return [str(item.get("LookupId")) for item in raw if isinstance(item, dict) and item.get("LookupId") is not None]
    return [str(item) for item in (raw if isinstance(raw, list) else [raw]) if item not in ("", None)]


def _project_id(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value).strip()
        if text.isascii() and text.isdecimal() and text.strip("0"):
            return text.lstrip("0")
    return ""


def project_lookup_id(fields):
    raw = fields.get(PROJECT)
    embedded = raw.get("LookupId", raw.get("lookupId")) if isinstance(raw, dict) else raw
    return _project_id(fields.get(PROJECT + "LookupId")) or _project_id(embedded)


def project_label(fields, catalog=None):
    lookup_id = project_lookup_id(fields)
    raw = fields.get(PROJECT)
    direct = raw.get("LookupValue", raw.get("lookupValue")) if isinstance(raw, dict) else raw
    resolved = (catalog or {}).get(lookup_id)
    for value in (resolved, direct):
        if isinstance(value, str):
            label = value.strip()
            if label and not label.isnumeric():
                return label
    return ""


def row_project_label(row):
    if "project_label" in row:
        return row["project_label"]
    return project_label(row.get("fields", {}))


def form_values(fields):
    result = {key: fields.get(key) or "" for key in EDITABLE}
    for key in (PLANNED, ACTUAL):
        result[key] = result[key][:10]
    result[PROJECT] = project_lookup_id(fields)
    result[ASSIGNEES] = lookup_ids(fields, ASSIGNEES)
    for key in NARRATIVE_FIELDS:
        result[key] = narrative_text(result[key])
    return result


class _NarrativeText(HTMLParser):
    blocks = frozenset("address article blockquote caption dd div dl dt h1 h2 h3 h4 h5 h6 li ol p pre section table tr ul".split())
    hidden_tags = frozenset({"script", "style", "template"})

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = []

    def boundary(self, separator="\n"):
        if self.parts and not self.parts[-1].endswith(("\n", "\t")):
            self.parts.append(separator)

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden_tags:
            self.hidden.append(tag)
        elif not self.hidden:
            if tag == "br":
                self.parts.append("\n")
            elif tag in self.blocks:
                self.boundary()

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag in self.blocks:
            if tag == "tr" and self.parts and self.parts[-1] == "\t":
                self.parts.pop()
            self.boundary()
        elif tag in {"td", "th"}:
            self.boundary("\t")

    def handle_data(self, data):
        if not self.hidden and (data.strip() or not any(char in data for char in "\r\n")):
            self.parts.append(data)


def narrative_text(html):
    parser = _NarrativeText()
    parser.feed(html or "")
    parser.close()
    return normalize_narrative("".join(parser.parts))


def normalize_narrative(value):
    return value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def changes(current, submitted, options):
    from datetime import date

    if set(submitted) - set(EDITABLE):
        raise ValueError("Se intentó editar un campo protegido.")
    result = {}
    for key, value in submitted.items():
        if key in NARRATIVE_FIELDS:
            value = normalize_narrative(value)
        # Preserve untouched nulls; every explicit state must be in SharePoint's catalog.
        if key == STATUS and (value or value != current[key]):
            catalog = options.get(STATUS)
            if not isinstance(catalog, list) or not catalog:
                raise StatusCatalogError("No se pudo validar el catálogo de Status Arquitectura desde SharePoint. Tu borrador se conserva.")
            if value not in catalog:
                raise ValueError("Seleccioná un Status Arquitectura válido del catálogo de SharePoint.")
        if key == ASSIGNEES:
            if value == current[key]:
                continue
            if len(current[key]) > 1:
                raise ValueError("La asignación múltiple existente debe conservarse.")
            if len(value) > 1 or any(item not in options[key] for item in value):
                raise ValueError("Seleccioná un único colaborador válido.")
            result[key + "LookupId@odata.type"] = "Collection(Edm.String)"
            result[key + "LookupId"] = value
            continue
        if value == current[key]:
            continue
        if key == "Prioridad" and value not in ("", "Baja", "Media", "Alta"):
            raise ValueError("Seleccioná una prioridad válida.")
        if key == PROJECT:
            if value and value not in options[key]:
                raise ValueError("Seleccioná un proyecto válido.")
            result[key + "LookupId"] = value or None
        elif key in (PLANNED, ACTUAL):
            if value and date.fromisoformat(value).isoformat() != value:
                raise ValueError("Ingresá una fecha válida.")
            result[key] = value + "T00:00:00Z" if value else None
        else:
            if key in NARRATIVE_FIELDS and value:
                value = "<div>" + escape(value, quote=False).replace("\n", "<br>") + "</div>"
            result[key] = value or None
    return result

def date_key(value):
    """Keep the calendar day supplied by SharePoint, without timezone conversion."""
    if not value:
        return ""
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except (TypeError, ValueError):
        return ""


def created_moment(item):
    """Instante de creación VERIFICABLE de una solicitud: metadata NATIVA de SharePoint del ítem (`createdDateTime`, con zona). ÚNICA fuente
    de la fecha de creación para el landing (celda «Creada», orden por defecto y por columna) y la «Apertura» del historial. None si falta
    o no tiene zona (nunca se inventa)."""
    from datetime import datetime
    try:
        moment = datetime.fromisoformat(str((item or {}).get("createdDateTime") or "").replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.utcoffset() is not None else None


def created_date(row):
    """Día de creación de la DEMANDA (YYYY-MM-DD) — ÚNICA fuente del landing (celda «Creada», orden por defecto y por columna). Decisión del
    owner (2026-11-28): la columna «Fecha de creación», cuando tiene valor, conserva la fecha real de las demandas migradas (anterior al
    registro en SharePoint: #5, #6, #7, #9); sin valor, la metadata NATIVA del ítem (`created_moment`, día de negocio), el mismo dato que
    acredita la «Apertura» del historial (#10, #12). Nunca la fecha planificada."""
    column = date_key(((row or {}).get("fields") or {}).get(CREATION_DATE))
    if column:
        return column
    moment = created_moment(row)
    if moment is None:
        return ""
    from webapp.services.busqueda_repository import BUSINESS_TZ
    return moment.astimezone(BUSINESS_TZ).date().isoformat()


def created_sort_key(row):
    """Orden por creación con la MISMA fuente: el día de `created_date`; entre solicitudes sin fecha en la columna, la hora nativa (zona de
    negocio) desempata las del mismo día."""
    from webapp.services.busqueda_repository import BUSINESS_TZ
    day = created_date(row)
    moment = created_moment(row)
    if moment is not None and not date_key(((row or {}).get("fields") or {}).get(CREATION_DATE)):
        return day + moment.astimezone(BUSINESS_TZ).strftime("T%H:%M:%S")   # misma zona que el día: el desempate es coherente
    return day


def display_date(value):
    day = date_key(value)
    return date.fromisoformat(day).strftime("%d/%m/%Y") if day else "—"


SORT_COLUMNS = {
    "title": ("Solicitud", 20),
    "project": ("Proyecto", 15),
    "created": ("Creada", 10),
    "planned": ("Inicio", 10),
    "priority": ("Prioridad", 7),
    "funnel": ("Funnel", 9),
    "architecture": ("Arquitectura", 10),
    "collaborator": ("Colaborador", 9),
}


def sort_rows(rows, column, direction):
    """Sort the filtered universe, retaining creation order for ties."""
    if column not in SORT_COLUMNS:
        return rows
    priority_order = {"baja": 1, "media": 2, "alta": 3}

    def key(row):
        fields = row.get("fields", {})
        value = {
            "title": fields.get("Title"),
            "project": row_project_label(row),
            "created": created_date(row),
            "planned": date_key(fields.get(PLANNED)),
            "priority": fields.get("Prioridad"),
            "funnel": fields.get(FUNNEL),
            "architecture": fields.get(STATUS),
            "collaborator": ", ".join(values(fields.get(ASSIGNEES))),
        }[column]
        text = (value or "").strip().casefold()
        return (priority_order.get(text, 0), text) if column == "priority" and text else text

    populated, empty = [], []
    for row in rows:
        value = key(row)
        (populated if value else empty).append((value, row))
    populated.sort(key=lambda pair: pair[0], reverse=direction == "desc")
    return [row for _, row in populated + empty]


KPIS = (
    # (clave, rótulo, modificador de color del primitivo `.activity-kpi`)
    ("aprobadas", "Aprobadas", "activity-kpi--positive"),
    ("en_curso", "En curso", "activity-kpi--info"),
    ("pendientes", "Pendientes", "activity-kpi--attention"),
    ("sin_movimiento", "Sin movimiento", "activity-kpi--alert"),
)


def kpi_match(row, key):
    """¿La solicitud entra en el alcance del KPI `key`? Mismos criterios literales que `kpi_counts`."""
    fields = row.get("fields", {})
    funnel, status = values(fields.get(FUNNEL)), values(fields.get(STATUS))
    return {"aprobadas": "Aprobado para Arquitectura" in funnel, "en_curso": "En curso" in status, "pendientes": "Pendiente" in status,
            "sin_movimiento": "Solicitado" in funnel and "Pendiente" in status}.get(key, False)


def kpi_counts(rows):
    """Indicadores operativos sobre el conjunto YA filtrado y buscado, antes de paginar y sin importar Vigentes/Cerradas.
    Criterios literales y NO excluyentes (una solicitud puede sumar en Pendientes y en Sin movimiento):
      Aprobadas = Funnel «Aprobado para Arquitectura»; En curso = Arquitectura «En curso»; Pendientes = Arquitectura «Pendiente»;
      Sin movimiento = Funnel «Solicitado» Y Arquitectura «Pendiente»."""
    return {key: sum(1 for row in rows if kpi_match(row, key)) for key, _label, _tone in KPIS}


def classify_rows(rows):
    """Presentation only: rejected Funnel wins; unknown states stay visible."""
    groups = {'vigentes': [], 'cerradas': []}
    unknown_ids = []
    for row in rows:
        fields = row.get('fields', {})
        status = fields.get(STATUS)
        rejected = fields.get(FUNNEL) in ('Rechazado, Aplica Operaciones', 'Rechazado')   # derivada o rechazada: ambas cierran
        closed = rejected or status in ('Finalizado', 'Suspendido')
        groups['cerradas' if closed else 'vigentes'].append(row)
        if not rejected and status not in ('Pendiente', 'Planificado', 'En curso', 'Finalizado', 'Suspendido'):
            unknown_ids.append(str(row['id']))
    return groups, unknown_ids


# ── «Asignaciones» (panel de asistencia a la decisión) ──────────────────────────────────────────────────────────────────────────────────
# Carga RELATIVA de demandas de Arquitectura por colaborador: NO es disponibilidad ni horas (Solicitudes no registra esfuerzo ni dedicación).
# Sin puntajes ni ponderaciones: cada indicador es un conteo explicable por el detalle de solicitudes del colaborador.
LOAD_STATES = (
    # (clave, rótulo, tono del badge de Solicitudes)
    ("en_curso", "En curso", "blue"),
    ("planificado", "Planificado", "violet"),
    ("pendiente", "Pendiente", "grey"),
    ("por_admitir", "Por admitir", "amber"),
)
_EFFECTIVE = {"En curso": "en_curso", "Planificado": "planificado", "Pendiente": "pendiente"}


def load_state(row):
    """Compromiso que representa una solicitud, o None si no suma carga. Vigencia con el MISMO criterio del landing (`classify_rows`):
    rechazadas, derivadas, finalizadas y suspendidas no cuentan. «Solicitado» (Funnel) = potencial «Por admitir»; el resto según su estado
    de Arquitectura. Un estado desconocido no se adivina."""
    groups, _ = classify_rows([row])
    if not groups["vigentes"]:
        return None
    fields = row.get("fields", {})
    if "Solicitado" in values(fields.get(FUNNEL)):
        return "por_admitir"
    status = values(fields.get(STATUS))
    return _EFFECTIVE.get(status[0]) if status else None


LOAD_GROUP_ORDER = ("en_curso", "planificado", "pendiente", "por_admitir")


def load_sort_key(person):
    """Orden por defecto (owner 2026-11-28): primero quien tiene solicitudes En curso, luego Planificadas, Pendientes, solo Por admitir y
    al final quien no tiene demandas asignadas. Dentro de cada grupo, la cantidad de ese estado de mayor a menor; desempate alfabético."""
    states = person["states"]
    group = next((i for i, key in enumerate(LOAD_GROUP_ORDER) if states[key]), len(LOAD_GROUP_ORDER))
    count = states[LOAD_GROUP_ORDER[group]] if group < len(LOAD_GROUP_ORDER) else 0
    return (group, -count, person["name"].casefold())


def assignment_load(rows, roster, *, current_id, current_fields, today=None, staffing=None, availability=None):
    """Carga por colaborador del padrón DEPURADO (`roster`: id → nombre), excluyendo la propia solicitud. Una asignación compartida cuenta
    para cada colaborador. Los asignados fuera del padrón no generan filas ni cuentan en los indicadores: una solicitud cuenta si al menos un
    asignado está en el padrón, y las asignadas SOLO a personas fuera del padrón se informan aparte (`outside`). Señales (conteos, nunca
    pesos): prioridad Alta, inicio demorado (fecha planificada vencida sin inicio real, en compromisos aún no iniciados) y afinidad (mismo
    proyecto que la solicitud actual). `staffing` (id → filas de Staffing ya leídas, o None si no se pudo leer): ocupación de referencia
    INDEPENDIENTE de los compromisos de Arquitectura (ver `staffing_occupancy`)."""
    today = today or date.today().isoformat()
    labels = {key: (label, tone) for key, label, tone in LOAD_STATES}
    project = project_lookup_id(current_fields)
    current_assignees = set(lookup_ids(current_fields, ASSIGNEES))
    people = {str(pid): {"id": str(pid), "name": str(name), "assigned": str(pid) in current_assignees, "requests": [],
                         "states": {key: 0 for key, _, _ in LOAD_STATES}, "high": 0, "delayed": 0, "affinity": 0}
              for pid, name in (roster or {}).items()}
    by_state = {key: set() for key, _, _ in LOAD_STATES}                   # solicitudes ÚNICAS por estado (sobre el padrón depurado)
    outside = set()
    for row in rows or ():
        row_id = str(row.get("id") or "")
        if not row_id or row_id == str(current_id):
            continue                                                       # la propia solicitud: se evalúa la carga PREVIA
        state = load_state(row)
        if state is None:
            continue
        fields = row.get("fields", {})
        planned = date_key(fields.get(PLANNED))
        item = {"id": row_id, "title": str(fields.get("Title") or ""), "state": state, "label": labels[state][0], "tone": labels[state][1],
                "priority": str(fields.get("Prioridad") or ""), "planned": display_date(planned) if planned else "",
                "high": str(fields.get("Prioridad") or "") == "Alta",
                "delayed": bool(planned) and planned < today and not date_key(fields.get(ACTUAL)) and state != "en_curso",
                "affinity": bool(project) and project_lookup_id(fields) == project}
        assignees = [str(pid) for pid in lookup_ids(fields, ASSIGNEES)]
        inside = [pid for pid in assignees if pid in people]
        if assignees and not inside:
            outside.add(row_id)
        for pid in inside:
            person = people[pid]
            person["requests"].append(item)
            person["states"][state] += 1
            person["high"] += item["high"]
            person["delayed"] += item["delayed"]
            person["affinity"] += item["affinity"]
            by_state[state].add(row_id)
    for person in people.values():
        person["potential"] = person["states"]["por_admitir"]
        person["effective"] = sum(person["states"].values()) - person["potential"]
        person["total"] = person["effective"] + person["potential"]
        person["requests"].sort(key=lambda it: ([k for k, _, _ in LOAD_STATES].index(it["state"]), it["id"]))
    staffing_ok = staffing is not None
    for person in people.values():
        person["badges"] = [{"key": key, "label": label, "tone": tone, "count": person["states"][key]}
                            for key, label, tone in LOAD_STATES if person["states"][key]]
        person["availability"] = (availability or {}).get(person["id"]) or AVAILABILITY_NO_DATA
        person["staffing"] = (staffing_occupancy((staffing or {}).get(person["id"], ()), today, protected=PROTECTED_DEDICATION.get(person["id"], ()))
                              if staffing_ok else None)
    if staffing_ok:                                                        # por defecto: Residual (mayor margen) → menos compromisos efectivos
        ordered = sorted(people.values(), key=lambda p: (-p["staffing"]["residual"], p["effective"], p["name"].casefold()))
    else:                                                                  # sin Staffing: orden por estado de Arquitectura
        ordered = sorted(people.values(), key=load_sort_key)
    effective = set().union(*(by_state[key] for key in _EFFECTIVE.values()))
    with_effective = sum(1 for p in ordered if p["effective"])
    return {"people": ordered, "states": LOAD_STATES, "staffing_available": staffing_ok, "reference_hours": REFERENCE_MONTHLY_HOURS,
            "availability_options": AVAILABILITY_OPTIONS + (AVAILABILITY_NO_DATA,),
            "summary": {"requests": len(effective), "en_curso": len(by_state["en_curso"]), "planificado": len(by_state["planificado"]),
                        "pendiente": len(by_state["pendiente"]), "potential": len(by_state["por_admitir"]), "people": len(ordered),
                        "with_effective": with_effective, "without_effective": len(ordered) - with_effective,
                        "outside": len(outside)}}


def _hours_label(value):
    value = round(float(value), 2)
    return f"{value:g}"


def staffing_occupancy(rows, today, *, protected=()):
    """Ocupación de Staffing de UN colaborador sobre la referencia común (`REFERENCE_MONTHLY_HOURS`). Horas comprometidas = asignaciones
    ACTIVAS vigentes hoy, con el MISMO criterio que «Asignación hoy» de Operaciones → Asignaciones (`hours_if_effective`). Tentativas
    vigentes: aparte, sin descontar el margen. Futuras y Activas vencidas solo se listan en el detalle. Nunca se mezcla con Arquitectura."""
    day = date.fromisoformat(str(today)[:10])
    ref = float(REFERENCE_MONTHLY_HOURS)
    active = tentative = 0.0
    items = []
    for r in rows or ():
        status = (getattr(r, "status", "") or "").strip()
        hours = hours_if_effective(r, day)
        start, end = r.start_date, r.end_date
        if status == "Activo":
            active += hours
        elif status == "Tentativo":
            tentative += hours
        kind = "proxima" if start and start > day else "vencida" if end and end < day else "vigente"
        items.append({"project": f"{r.client_name} - {r.project_name}" if r.client_name else r.project_name, "status": status or "Sin estado",
                      "hours": _allocation_label(r), "kind": kind,
                      "start": start.strftime("%d/%m/%Y") if start else "", "end": end.strftime("%d/%m/%Y") if end else ""})
    order = {"vigente": 0, "proxima": 1, "vencida": 2}
    items.sort(key=lambda it: (order[it["kind"]], it["status"] != "Activo", it["project"].casefold()))
    active, tentative = round(active, 2), round(tentative, 2)
    # Dedicación protegida (reserva sobre la referencia, ver `PROTECTED_DEDICATION`): descuenta el MARGEN de referencia, nunca se suma a las
    # horas reales de Staffing (`active` sigue siendo exactamente «Asignación hoy»).
    blocks, offset = [], min(active, ref)
    for key, label, detail, fraction in protected or ():
        hours = round(ref * fraction, 2)
        width = max(0.0, min(hours, ref - offset)) / ref * 100
        blocks.append({"key": key, "label": label, "detail": detail, "hours": hours, "hours_label": _hours_label(hours), "width": round(width, 3)})
        offset = min(ref, offset + hours)
    protected_hours = round(sum(b["hours"] for b in blocks), 2)
    residual = round(max(0.0, ref - active - protected_hours), 2)
    excess = round(max(0.0, active + protected_hours - ref), 2)
    active_w = min(active, ref) / ref * 100
    tentative_w = min(tentative, residual) / ref * 100                     # se dibuja dentro del margen, sin descontarlo
    return {"active": active, "tentative": tentative, "residual": residual, "excess": excess, "reference": ref,
            "active_label": _hours_label(active), "tentative_label": _hours_label(tentative), "residual_label": _hours_label(residual),
            "excess_label": _hours_label(excess), "pct": round(100 * active / ref),
            "active_width": round(active_w, 3), "tentative_width": round(tentative_w, 3), "assignments": items,
            "protected": blocks, "protected_hours": protected_hours, "protected_label": _hours_label(protected_hours)}


# Dedicación PROTEGIDA del Head de Arquitectura e Innovación (owner 2026-11-28), gobernada por el Funnel Operativo de Arquitectura e Innovación.
# No existe una fuente reutilizable con este reparto (el árbol del Funnel no lo declara; «El Faro» lo describe solo como «canal protegido»):
# definición declarativa MÍNIMA, por id del ítem de Colaboradores (nunca por nombre), como FRACCIÓN de la referencia común
# (`REFERENCE_MONTHLY_HOURS`). No es una asignación de Staffing ni una capacidad individual: solo reserva el margen de referencia.
_HEAD_ARCHITECTURE = (
    ("protegido", "Canal protegido",
     "Capacidad reservada para brainstorming, metodología y conocimiento.", 0.5),
    ("competitivo", "Canal competitivo",
     "Capacidad disponible para atender demandas, cuya admisión, priorización y asignación se gobiernan mediante el Funnel Operativo: "
     "el Funnel determina si la demanda la asume el Head de Arquitectura u otro colaborador, conforme al modelo de ownership distribuido.", 0.5),
)
PROTECTED_DEDICATION = {"109": _HEAD_ARCHITECTURE}   # José O'Connor


# Padrón de Asignaciones: MISMAS reglas de exclusión que Operaciones → Asignaciones → Carga de Horas (`timenotes_service`), con una diferencia
# funcional: entran Full Time, Part Time y colaboradores válidos SIN modalidad informada (owner 2026-11-28). Exclusiones puntuales por id.
AVAILABILITY_OPTIONS = ("Full Time", "Part Time")
AVAILABILITY_NO_DATA = "Sin dato"                                          # mismo rótulo que Operaciones → Asignaciones
ROSTER_AVAILABILITY = AVAILABILITY_OPTIONS + ("",)
_PM_CP = "Perfil de Project Management / Client Partner"
# Exclusiones EXPRESAS de Asignaciones de Arquitectura: id del ítem de Colaboradores → motivo (nunca por nombre). Ids resueltos del padrón.
ROSTER_EXCLUDED = {
    "136": "Exclusión expresa",
    "161": "Exclusión expresa",
    # PM / Client Partner (owner 2026-11-28); ids resueltos del lookup «Colaborador asignado».
    "126": _PM_CP,   # Diego Nuñez
    "9": _PM_CP,     # Josefina Ataide
    "168": _PM_CP,   # Leonardo Somoza
    "56": _PM_CP,    # Marisa Mendez
    "156": _PM_CP,   # Roberto Seminara
    "148": _PM_CP,   # Soledad Otero
    "129": _PM_CP,   # Yanina Catalfamo
}
# Inclusiones EXPRESAS: personas de Arquitectura que las reglas de Carga de Horas excluyen pero sí son candidatas (solo en este panel; no
# cambia Carga de Horas). José O'Connor (owner 2026-11-28).
ROSTER_INCLUDED_IDS = frozenset({"109"})   # José O'Connor


def depurate_roster(roster, *, padron_ids=None, availability=None, estados=None, non_collaborator=lambda email: False):
    """(padrón depurado id→nombre, excluidos id→motivo). Pura. Reglas de Carga de Horas aplicadas por id del ítem de Colaboradores:
    1) persona resoluble con email en el padrón (`padron_ids` email→id); 2) fuera de la lista de no-colaboradores; 3) con asignación de Staffing
    en estado Activo vigente (`estados` id→estados); 4) disponibilidad Full Time o Part Time. Luego, las excepciones expresas por id:
    `ROSTER_INCLUDED_IDS` omite esas reglas y `ROSTER_EXCLUDED` excluye siempre (su motivo indica además si una regla ya la excluía). Una fuente
    no disponible (None) NO excluye por esa regla: se informa aparte; nunca se inventa una exclusión. Nada se borra del padrón fuente."""
    email_by_id = {str(i): str(e) for e, i in (padron_ids or {}).items()}
    kept, excluded = {}, {}
    for pid, name in (roster or {}).items():
        pid = str(pid)
        natural = None
        if pid in ROSTER_INCLUDED_IDS:
            natural = None
        elif padron_ids is not None and pid not in email_by_id:
            natural = "Sin persona resoluble en Colaboradores"
        elif padron_ids is not None and non_collaborator(email_by_id[pid]):
            natural = "No colaborador (Carga de Horas)"
        elif estados is not None and "Activo" not in estados.get(pid, ()):
            natural = "Sin asignación Activa vigente"
        elif availability is not None and availability.get(pid, "") not in ROSTER_AVAILABILITY:
            natural = "Disponibilidad no reconocida"
        if pid in ROSTER_EXCLUDED:
            excluded[pid] = ROSTER_EXCLUDED[pid] + (f" (también: {natural[0].lower() + natural[1:]})" if natural else "")
        elif natural:
            excluded[pid] = natural
        else:
            kept[pid] = name
    return kept, excluded


def staffing_overlap_index(rows, project_clients, today):
    """Índice compacto para el warning «Posible redundancia con un servicio activo» (edición de Solicitudes). Solo asignaciones ACTIVAS
    vigentes hoy (mismo criterio de vigencia que «Asignación hoy»), por id de colaborador y cliente — identidades gobernadas, nunca nombres.
    `clients`: proyecto → cliente de TODOS los proyectos de Staffing, para resolver la cuenta del proyecto elegido en el formulario. El
    cruce con la selección vigente lo hace el navegador (sin nuevas consultas al cambiar proyecto o colaborador)."""
    day = date.fromisoformat(str(today)[:10])
    active = {}
    for r in rows or ():
        if (getattr(r, "status", "") or "").strip() != "Activo" or not r.consultant_id or not r.client_id:
            continue
        if (r.start_date and r.start_date > day) or (r.end_date and r.end_date < day):
            continue
        per_client = active.setdefault(str(r.consultant_id), {"name": r.consultant_name, "clients": {}})["clients"]
        entry = per_client.setdefault(str(r.client_id), {"client": r.client_name or "", "hours": 0.0, "count": 0})
        entry["hours"] = round(entry["hours"] + hours_if_effective(r, day), 2)
        entry["count"] += 1
    clients = {str(pid): str(cid) for pid, (cid, _name) in (project_clients or {}).items() if cid}
    return {"active": active, "clients": clients}
