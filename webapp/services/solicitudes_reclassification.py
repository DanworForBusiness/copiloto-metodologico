"""Procedencia de solicitudes generadas por RECLASIFICACIÓN (Operaciones → Solicitudes → Otras acciones → Reclasificar).

Registro durable del Hub (decisión del owner): la identidad del solicitante original NO vive en texto editable ni altera la autoría nativa de
SharePoint (la solicitud nueva la crea, con su token delegado, quien reclasifica). Un YAML por solicitud generada bajo
`feedback_log/solicitudes_reclasificacion/` (directorio YA persistido: `core.remote_store.write_through`), con:
  base_id · new_id · solicitante original (correo + nombre) · quien reclasificó (correo + nombre) · fecha y hora efectiva de creación.

Es SOLO procedencia histórica: no agrupa, no jerarquiza, no sincroniza estados ni atributos y no elimina en cascada. Se usa para:
  · el primer movimiento de la solicitud generada («Reclasificación», en lugar de una «Apertura» de otro solicitante);
  · el movimiento en la solicitud base que identifica cada solicitud derivada creada;
  · las notificaciones al solicitante (el ORIGINAL, no el creador técnico del registro).
Solo se escribe tras la creación CONFIRMADA de la solicitud nueva: un borrador no guardado no deja rastro. Idempotente por `new_id`.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import yaml
from jose import JWTError, jwt

from config import FEEDBACK_LOG_DIR
from core import remote_store
from webapp.services.busqueda_repository import BUSINESS_TZ

ROOT_NAME = "solicitudes_reclasificacion"
TYPE = "solicitudes_reclassification"
MIN_RESULTING, MAX_RESULTING = 2, 10           # solicitudes RESULTANTES (incluye la original): N → original + N−1 nuevas


def _root() -> Path:
    return FEEDBACK_LOG_DIR / ROOT_NAME


def _valid_id(value) -> str:
    value = str(value or "")
    if not (value.isascii() and value.isdecimal()):
        raise ValueError("Solicitud inválida")
    return value


def provenance(new_id: str) -> dict | None:
    path = _root() / f"{_valid_id(new_id)}.yaml"
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    return data if data.get("type") == TYPE and str(data.get("new_id")) == new_id else None


def derived(base_id: str) -> list[dict]:
    base_id = _valid_id(base_id)
    out = []
    for path in sorted(_root().glob("*.yaml")) if _root().is_dir() else ():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if data.get("type") == TYPE and str(data.get("base_id")) == base_id:
            out.append(data)
    return out


def original_requester(item_id: str, fallback: dict) -> dict:
    """Solicitante ORIGINAL de una solicitud: el registrado en su procedencia (si nació de una reclasificación, que ya resolvió la cadena) o,
    si no, la identidad del creador acreditada por SharePoint (`fallback`: {"email", "name"})."""
    record = provenance(item_id)
    if record and record.get("requester_email"):
        return {"email": record["requester_email"], "name": record.get("requester_name") or ""}
    return {"email": str(fallback.get("email") or ""), "name": str(fallback.get("name") or "")}


def record(*, base_id: str, new_id: str, requester: dict, actor: dict, created_at: str, operation_id: str = "") -> bool:
    """Registra la procedencia de una solicitud generada y CONFIRMADA. Idempotente: True solo la primera vez."""
    base_id, new_id = _valid_id(base_id), _valid_id(new_id)
    path = _root() / f"{new_id}.yaml"
    if path.exists():
        return False
    payload = {"type": TYPE, "base_id": base_id, "new_id": new_id,
               "requester_email": str(requester.get("email") or ""), "requester_name": str(requester.get("name") or ""),
               "reclassified_by_email": str(actor.get("email") or ""), "reclassified_by_name": str(actor.get("name") or actor.get("email") or ""),
               "created_at": str(created_at or "")}
    if operation_id:
        payload["operation_id"] = str(operation_id)                    # operación coordinada que la creó (ver «Operación coordinada»)
    path.parent.mkdir(parents=True, exist_ok=True)
    remote_store.write_through(path, yaml.safe_dump(payload, allow_unicode=True, sort_keys=False))
    return True


def _when(value: str) -> tuple[str, str] | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.utcoffset() is None:
        return None
    return moment.isoformat(), moment.astimezone(BUSINESS_TZ).strftime("%d/%m/%Y %H:%M")


def history_rows(item_id: str) -> list[dict]:
    """Movimientos de procedencia para el historial de `item_id` (mismo contrato de fila que `solicitudes_journal`):
    · si `item_id` nació de una reclasificación → «Reclasificación de la solicitud base #NN» (reemplaza a la Apertura: id `creation:`);
    · por cada solicitud derivada de `item_id` ya creada → «Se generó la solicitud #MM por reclasificación»."""
    rows = []
    own = provenance(item_id)
    if own and (when := _when(own.get("created_at"))):
        rows.append({"id": f"creation:{item_id}", "movement": "Reclasificación", "at": when[0], "date": when[1],
                     "actor": own.get("reclassified_by_name") or own.get("reclassified_by_email") or "—",
                     "text": f"Reclasificación de la solicitud base #{own.get('base_id')}", "source": "Hub", "issues": ()})
    for child in derived(item_id):
        # Una operación coordinada que ya actualizó la original dejó su movimiento FIRMADO en el historial de SharePoint (lista las
        # solicitudes generadas): no se repite fila por fila. Mientras la operación esté incompleta, la procedencia sí se muestra.
        operation = load_operation(child.get("operation_id")) if child.get("operation_id") else None
        if operation and (operation.get("original") or {}).get("state") == "updated":
            continue
        if when := _when(child.get("created_at")):
            rows.append({"id": f"reclassified:{child.get('new_id')}", "movement": "Reclasificación", "at": when[0], "date": when[1],
                         "actor": child.get("reclassified_by_name") or child.get("reclassified_by_email") or "—",
                         "text": f"Se generó la solicitud #{child.get('new_id')} por reclasificación", "source": "Hub"})
    return rows


# ═══ Operación coordinada de reclasificación (contrato ratificado 2026-11-28) ═══════════════════════════════════════════════════════════
# Una ÚNICA confirmación global: validar todos los contenedores sin escribir → registrar la operación (durable, este mismo directorio
# persistido) → crear las nuevas (cada una registra número y procedencia al confirmarse) → actualizar la original con control de versión +
# movimiento firmado «Reclasificación» → correo consolidado (deduplicado por operación). SharePoint no es atómico entre registros: cada paso
# deja su estado durable y la operación se RETOMA (recarga o reinicio) salteando lo confirmado. Nunca compensa eliminando registros reales,
# nunca sobrescribe en silencio cambios concurrentes de la original y no aplica reglas de admisión (Funnel y Status Arquitectura se conservan).
OPERATION_TYPE = "solicitudes_reclassification_operation"
OPERATIONS_DIR = "operaciones"
ISSUER = "danwor-solicitudes-reclassification-v1"
TOKEN_TTL = timedelta(hours=12)
MOVEMENT = "Reclasificación"
EVENT = "operations.architecture_request.reclassified"
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_LABELS = {"Title": "Título", "Prioridad": "Prioridad"}


class Stop(Exception):
    """Detiene la operación en un estado DURABLE y explicable (parcial, conflicto, revisión manual)."""


def _fields():
    from webapp.services import solicitudes_creation as creation
    from webapp.services import solicitudes_service as service
    original = ("Title", "Prioridad", service.PROJECT, service.ASSIGNEES, service.PLANNED, service.ACTUAL, service.DESCRIPTION)
    return original, tuple(creation.CREATE_FIELDS) + tuple(creation.ARCHITECTURE_CREATE_FIELDS)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def values_of(fields: dict) -> dict:
    """Valores funcionales comparables de una solicitud (los mismos de la edición + Título)."""
    from webapp.services import solicitudes_service as service
    values = service.form_values(fields or {})
    values["Title"] = str((fields or {}).get("Title") or "")
    return values


def _same(key, a, b) -> bool:
    from webapp.services import solicitudes_service as service
    if key == service.ASSIGNEES:
        return sorted(a or []) == sorted(b or [])
    if key in service.NARRATIVE_FIELDS:
        return service.normalize_narrative(str(a or "")) == service.normalize_narrative(str(b or ""))
    if key == "Title":
        return str(a or "").strip() == str(b or "").strip()
    return str(a or "") == str(b or "")


def issue_token(*, base_id: str, actor: str, etag: str, values: dict, count: int, op_id: str = "") -> str:
    """Credencial firmada de la preparación (sin estado en el servidor): operación, base, actor, ETag y valores de la original al preparar.
    Antes de la primera escritura no hay nada durable: Cancelar abandona sin rastro."""
    from webapp.services import auth_service
    return jwt.encode({"iss": ISSUER, "op": op_id or uuid4().hex, "base": _valid_id(base_id), "actor": actor, "etag": etag,
                       "values": values, "count": int(count), "exp": datetime.now(timezone.utc) + TOKEN_TTL},
                      auth_service.SESSION_SECRET, algorithm="HS256")


def read_token(token: str, *, base_id: str, actor: str) -> dict:
    from webapp.services import auth_service
    try:
        data = jwt.decode(token, auth_service.SESSION_SECRET, algorithms=["HS256"], issuer=ISSUER)
    except (JWTError, ValueError, TypeError) as exc:
        raise ValueError("La preparación venció. Volvé a reclasificar desde la solicitud.") from exc
    if data.get("base") != str(base_id) or data.get("actor") != actor or len(str(data.get("op") or "")) != 32:
        raise ValueError("La preparación no corresponde a esta solicitud o a tu sesión.")
    if not MIN_RESULTING <= int(data.get("count") or 0) <= MAX_RESULTING:
        raise ValueError("Cantidad de solicitudes resultantes inválida.")
    return data


def _operation_path(op_id: str) -> Path:
    op_id = str(op_id or "")
    if len(op_id) != 32 or not all(c in "0123456789abcdef" for c in op_id):
        raise ValueError("Operación inválida")
    return _root() / OPERATIONS_DIR / f"{op_id}.yaml"


def load_operation(op_id: str) -> dict | None:
    try:
        path = _operation_path(op_id)
    except ValueError:
        return None
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    return data if data.get("type") == OPERATION_TYPE and data.get("op_id") == op_id else None


def _save(op: dict) -> None:
    op["updated_at"] = _now_iso()
    path = _operation_path(op["op_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    remote_store.write_through(path, yaml.safe_dump(op, allow_unicode=True, sort_keys=False))


def pending_for(base_id: str) -> dict | None:
    """Operación INCOMPLETA sobre `base_id` (ya registró su inicio): se retoma, nunca se descarta como una preparación."""
    base_id, folder = _valid_id(base_id), _root() / OPERATIONS_DIR
    for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else ():
        op = load_operation(path.stem)
        if op and op.get("base_id") == base_id and op.get("state") != "completed":
            return op
    return None


def _lock(op_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(op_id, threading.Lock())


def scopes(count: int) -> list[str]:
    return ["orig"] + [f"r{k}" for k in range(1, int(count))]


def parse_submission(form, count: int) -> dict:
    """Campos de cada contenedor (`<scope>.<campo>`): solo los admitidos por su rol; cualquier otro → ValueError (antes de escribir)."""
    from webapp.services import solicitudes_service as service
    original_fields, new_fields = _fields()
    allowed = {scope: (original_fields if scope == "orig" else new_fields) for scope in scopes(count)}
    out = {scope: {} for scope in allowed}
    for key in form.keys():
        if key in ("graph_token", "token_diagnostic", "reclass_token", "reconcile"):
            continue
        scope, _, name = key.partition(".")
        if scope not in allowed or name not in allowed[scope]:
            raise ValueError("El formulario contiene campos no permitidos. Revisá la reclasificación.")
        values = [str(v) for v in form.getlist(key)]
        if name == service.ASSIGNEES:
            out[scope][name] = [v for v in values if v]
        elif len(values) != 1:
            raise ValueError("El formulario contiene campos repetidos. Revisá la reclasificación.")
        else:
            out[scope][name] = service.normalize_narrative(values[0]) if name in service.NARRATIVE_FIELDS else values[0]
    return out


def conflict_message(keys) -> str:
    from webapp.services import solicitudes_service as service
    labels = {**_LABELS, service.PROJECT: "Proyecto", service.ASSIGNEES: "Colaborador asignado", service.PLANNED: "Fecha de inicio planificada",
              service.ACTUAL: "Fecha de inicio Real", service.DESCRIPTION: "Descripción de la demanda"}
    return ("Otro usuario modificó " + ", ".join(labels.get(k, k) for k in keys) + " de la solicitud original mientras preparabas la "
            "reclasificación. Revisá esos campos: al volver a confirmar se aplicará lo que figure en pantalla.")


def original_plan(item: dict, base_id: str, base_values: dict, submitted: dict, options: dict, columns: list) -> tuple[dict, dict, list]:
    """PATCH funcional de la original: SOLO lo que el usuario cambió respecto de lo que vio al preparar. Si un campo cambiado también cambió
    en SharePoint desde entonces (otro usuario), es un CONFLICTO: nunca se sobrescribe en silencio. Devuelve (payload, esperado, conflictos)."""
    from webapp.services import solicitudes_creation as creation
    from webapp.services import solicitudes_journal as journal
    from webapp.services import solicitudes_service as service
    current = values_of(item.get("fields"))
    changed = {key: value for key, value in submitted.items() if not _same(key, value, base_values.get(key))}
    conflicts = [key for key, value in changed.items()
                 if not _same(key, current.get(key), base_values.get(key)) and not _same(key, current.get(key), value)]
    if conflicts:
        return {}, {}, conflicts
    if service.DESCRIPTION in changed and journal.description_mode(item.get("fields"), base_id) != "direct":
        raise ValueError("La descripción consolidada de la solicitud original no puede modificarse.")
    expected = {key: value for key, value in changed.items() if not _same(key, current.get(key), value)}
    title = expected.pop("Title", None)
    payload = service.changes({k: v for k, v in current.items() if k != "Title"}, expected, options)
    if title is not None:
        title = creation.title_value(title, columns)
        if title != current["Title"]:
            payload["Title"] = expected["Title"] = title
    if service.FUNNEL in payload or service.STATUS in payload:          # nunca: la reclasificación no decide admisión ni estado
        raise ValueError("La reclasificación conserva el Status Funnel y el Status Arquitectura de la original.")
    return payload, expected, []


def validate(item: dict, base_id: str, base_values: dict, submission: dict, options: dict, columns: list, op: dict | None) -> tuple[dict, dict]:
    """Validación INTEGRAL sin escrituras. Devuelve (planes de los contenedores pendientes, errores por contenedor)."""
    from webapp.services import solicitudes_creation as creation
    plans, errors = {}, {}
    for scope, values in submission.items():
        step = ((op or {}).get("items") or {}).get(scope) or {}
        if scope == "orig":
            if ((op or {}).get("original") or {}).get("state") == "updated":
                continue
            try:
                _, _, conflicts = original_plan(item, base_id, base_values, values, options, columns)
            except ValueError as exc:
                errors[scope] = str(exc)
                continue
            if conflicts:
                errors[scope] = conflict_message(conflicts)
                errors["_conflicts"] = conflicts
        elif step.get("state") != "created":
            try:
                plans[scope] = creation.payload(values, options, columns, architecture=True)
            except ValueError as exc:
                errors[scope] = str(exc)
    return plans, errors


def start(*, decoded: dict, user: dict, requester: dict, submission: dict) -> dict:
    """Registro DURABLE de la operación, escrito ANTES de la primera escritura en SharePoint."""
    from webapp.services import solicitudes_journal as journal
    op = {"type": OPERATION_TYPE, "op_id": decoded["op"], "base_id": decoded["base"], "count": int(decoded["count"]), "state": "running",
          "actor": {"sub": user.get("sub"), "email": user.get("email") or user.get("sub"), "name": user.get("name") or user.get("email") or ""},
          "requester": {"email": str(requester.get("email") or ""), "name": str(requester.get("name") or "")},
          "created_at": _now_iso(), "base": {"etag": decoded.get("etag"), "values": decoded.get("values") or {}},
          "journal_ticket": journal.issue(decoded["base"], user.get("sub")),
          "original": {"state": "pending", "values": submission.get("orig") or {}},
          "items": {scope: {"state": "pending", "values": values, "title": str(values.get("Title") or "").strip()}
                    for scope, values in submission.items() if scope != "orig"},
          "notification": {"state": "not_emitted"}}
    _save(op)
    return op


def refresh_values(op: dict, submission: dict) -> None:
    """Al retomar, los contenedores PENDIENTES toman lo que hay en pantalla; lo ya confirmado (o en verificación) no cambia."""
    if (op.get("original") or {}).get("state") != "updated" and "orig" in submission:
        op["original"]["values"] = submission["orig"]
    for scope, values in submission.items():
        step = op["items"].get(scope)
        if step and step.get("state") != "created":            # el intento incierto conserva aparte lo que efectivamente se envió
            step.update(values=values, title=str(values.get("Title") or "").strip())


_RECONCILE = ("No se encontró en SharePoint la solicitud con la marca de esta operación. Para no duplicarla NO se vuelve a crear "
              "automáticamente: verificá la lista y, si no existe, confirmá explícitamente «Volver a crear».")


def _marked(comments: str, op_id: str, scope: str) -> bool:
    from webapp.services import solicitudes_journal as journal
    return any(o["op"] == op_id and o["scope"] == scope for o in journal.origins(comments))


def _recover(op: dict, step: dict, token: str, *, retry: bool = False) -> str | None:
    """Alta INCIERTA: se identifica INEQUÍVOCAMENTE por la marca de origen firmada (operación + contenedor) que viajó en Comentarios en el
    MISMO POST; nunca por coincidencias de título, autor o fecha.
    · con número registrado → se relee ese ítem y debe llevar la marca;
    · sin número → ítems de la lista con la marca: 1 → se adopta; >1 → revisión manual;
      0 → PENDIENTE DE RECONCILIACIÓN: no se repite el POST salvo confirmación explícita (`retry`) de quien opera.
    Devuelve el número adoptado, o None solo cuando se autorizó volver a crear."""
    from urllib.error import HTTPError
    from webapp.services import solicitudes_repository as repository
    from webapp.services import solicitudes_service as service
    if step.get("new_id"):
        try:
            item = repository.read_item(token, step["new_id"])
        except HTTPError as exc:
            if exc.code != 404:
                raise
            item = None
        if item and _marked((item.get("fields") or {}).get(service.COMMENTS), op["op_id"], step["scope"]):
            return step["new_id"]
    matches = [row["id"] for row in repository.read_comments(token) if _marked(row["comments"], op["op_id"], step["scope"])]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        step.update(state="review", error="Hay más de una solicitud con la marca de esta operación (#" + ", #".join(matches)
                    + "). Revisalas antes de continuar: no se creará otra.")
        _save(op)
        raise Stop(step["error"])
    if not retry:
        step.update(state="reconcile", error=_RECONCILE)
        _save(op)
        raise Stop(step["error"])
    return None


def _confirm_created(op: dict, step: dict, new_id: str, token: str, options: dict) -> None:
    from webapp.services import solicitudes_repository as repository
    from webapp.services import solicitudes_service as service
    observed = repository.read_item(token, new_id)
    actual = service.form_values(observed["fields"])
    sent = step.get("attempt_values") or step["values"]           # se verifica contra lo ENVIADO en ese intento
    supplied = {k: v for k, v in sent.items() if k != "Title" and v}
    if (str(observed.get("id")) != new_id or actual[service.STATUS] != "Pendiente"
            or not _marked(observed["fields"].get(service.COMMENTS), op["op_id"], step["scope"])
            or str(observed["fields"].get("Title") or "") != step.get("attempt_title") or service.changes(actual, supplied, options)):
        step.update(state="uncertain", new_id=new_id, error=f"No se pudo confirmar el contenido de la solicitud #{new_id}.")
        _save(op)
        raise Stop(step["error"])
    record(base_id=op["base_id"], new_id=new_id, requester=op["requester"],
           actor={"email": op["actor"]["email"], "name": op["actor"]["name"]},
           created_at=str(observed.get("createdDateTime") or ""), operation_id=op["op_id"])
    step.update(state="created", new_id=new_id, error="", created_at=str(observed.get("createdDateTime") or ""),
                title=step.get("attempt_title"), values=sent)
    _save(op)


_UNCERTAIN = "No se pudo confirmar si la solicitud se creó. Al volver a confirmar se verifica en SharePoint antes de crear."


def _create(op: dict, scope: str, body: dict, values: dict, token: str, options: dict, columns: list, *, retry: bool = False) -> None:
    from urllib.error import HTTPError, URLError
    from webapp.services import solicitudes_journal as journal
    from webapp.services import solicitudes_repository as repository
    from webapp.services import solicitudes_service as service
    step = op["items"][scope]
    step["scope"] = scope
    if step.get("state") == "created":
        return
    if step.get("state") in ("posting", "posted", "uncertain", "review", "reconcile"):
        found = _recover(op, step, token, retry=retry)
        if found:
            _confirm_created(op, step, found, token, options)
            return
        step.pop("new_id", None)
    journal.validate_column(columns)                             # la marca viaja en Comentarios: su contrato debe estar vigente
    attempt = int(step.get("attempt") or 0) + 1
    body = {"fields": {**body["fields"], service.COMMENTS: journal.origin_marker(
        op_id=op["op_id"], scope=scope, attempt=attempt, base_id=op["base_id"],
        actor=op["actor"].get("email") or op["actor"].get("sub"))}}
    step.update(state="posting", attempt=attempt, attempt_at=_now_iso(), attempt_title=body["fields"]["Title"], attempt_values=values, error="")
    _save(op)                                                    # intención durable ANTES del POST: identifica un alta incierta
    try:
        result = repository.create_item(token, body)
    except HTTPError as exc:
        definitive = exc.code < 500                              # rechazo definitivo de SharePoint: no se creó
        step.update(state="pending" if definitive else "uncertain",
                    error="SharePoint rechazó el alta. Revisá el contenido y volvé a confirmar." if definitive else _UNCERTAIN)
        _save(op)
        raise Stop(step["error"]) from exc
    except (URLError, TimeoutError, ValueError) as exc:
        step.update(state="uncertain", error=_UNCERTAIN)
        _save(op)
        raise Stop(step["error"]) from exc
    new_id = str(result.get("id", ""))
    if not (new_id.isascii() and new_id.isdecimal()):
        step.update(state="uncertain", error=_UNCERTAIN)
        _save(op)
        raise Stop(step["error"])
    step.update(state="posted", new_id=new_id)
    _save(op)
    _confirm_created(op, step, new_id, token, options)


def _new_steps(op: dict) -> list[tuple[str, dict]]:
    return sorted(op["items"].items(), key=lambda kv: int(kv[0][1:]))


def movement_text(op: dict) -> str:
    listed = ", ".join(f"#{step['new_id']} «{step['title']}»" for _, step in _new_steps(op))
    return (f"La solicitud se reclasificó en {op['count']} solicitudes resultantes: se generaron {listed}. "
            "Cada una continúa su gestión de manera independiente.")


def _update_original(op: dict, token: str, user: dict, options: dict, columns: list) -> None:
    from urllib.error import HTTPError, URLError
    from webapp.services import solicitudes_journal as journal
    from webapp.services import solicitudes_repository as repository
    from webapp.services import solicitudes_service as service
    original = op["original"]
    if original.get("state") == "updated":
        return
    base_id = op["base_id"]
    item = repository.read_item(token, base_id)
    payload, expected, conflicts = original_plan(item, base_id, op["base"]["values"], original.get("values") or {}, options, columns)
    if conflicts:
        current = values_of(item.get("fields"))
        for key in conflicts:                                    # aviso explícito: la próxima confirmación aplica lo que figure en pantalla
            op["base"]["values"][key] = current.get(key)
        original.update(state="conflict", error=conflict_message(conflicts), conflicts=conflicts)
        _save(op)
        raise Stop(original["error"])
    comments = item["fields"].get(service.COMMENTS)
    if not any(e["movement"] == MOVEMENT and e["id"] == original.get("entry_id") for e in journal.entries(comments, base_id).entries):
        try:
            payload[service.COMMENTS], entry_id = journal.append(comments, movement_text(op), op["journal_ticket"], base_id, user, columns,
                                                                 movement=MOVEMENT)
        except ValueError:                                       # credencial del movimiento vencida (operación retomada más tarde)
            op["journal_ticket"] = journal.issue(base_id, user.get("sub"))
            payload[service.COMMENTS], entry_id = journal.append(comments, movement_text(op), op["journal_ticket"], base_id, user, columns,
                                                                 movement=MOVEMENT)
        original["entry_id"] = entry_id
        _save(op)
    if payload:
        try:
            repository.update_item(token, base_id, payload, item.get("eTag") or item.get("@odata.etag") or "")
        except HTTPError as exc:
            conflict = exc.code == 412
            original.update(state="conflict" if conflict else ("uncertain" if exc.code >= 500 else "pending"),
                            error=("Otro usuario modificó la solicitud original durante la operación. Volvé a confirmar para revisar el "
                                   "estado vigente." if conflict else "SharePoint no aceptó la actualización de la solicitud original. "
                                   "Volvé a confirmar."))
            _save(op)
            raise Stop(original["error"]) from exc
        except (URLError, TimeoutError, ValueError) as exc:
            original.update(state="uncertain", error="No se pudo confirmar la actualización de la original. Al volver a confirmar se verifica.")
            _save(op)
            raise Stop(original["error"]) from exc
        fields = repository.read_item(token, base_id).get("fields") or {}
        observed = values_of(fields)
        ok = all(_same(key, observed.get(key), value) for key, value in expected.items())
        if service.COMMENTS in payload:
            ok = ok and journal.confirms_append(payload[service.COMMENTS], fields.get(service.COMMENTS), base_id, original["entry_id"])
        if not ok:
            original.update(state="uncertain", error="No se pudo confirmar la actualización de la original. Al volver a confirmar se verifica.")
            _save(op)
            raise Stop(original["error"])
    original.update(state="updated", error="", conflicts=[])
    _save(op)


def notification_data(op: dict, original_title: str, origin: str | None = None) -> dict:
    from webapp.services import notifications
    link = lambda item_id: notifications.hub_link(f"/operaciones/solicitudes/{item_id}/editar", origin)
    rows = [{"id": op["base_id"], "title": original_title, "role": "Solicitud original", "url": link(op["base_id"])}]
    rows += [{"id": step.get("new_id") or "", "title": step.get("title") or "", "role": "Nueva solicitud", "url": link(step.get("new_id"))}
             for _, step in _new_steps(op)]
    when = _when(op.get("completed_at") or _now_iso())
    return {"id": op["base_id"], "requester_email": op["requester"].get("email") or "", "requester_name": op["requester"].get("name") or "",
            "actor": op["actor"].get("name") or op["actor"].get("email") or "", "reclassified_at": when[1] if when else "",
            "requests": rows, "url": notifications.hub_link("/operaciones/solicitudes", origin)}


def run(*, token: str, user: dict, decoded: dict, submission: dict, requester_of, origin: str | None = None, reconcile=()) -> dict:
    """Ejecuta o RETOMA la operación. Resultado: {status: invalid | partial | completed, errors, message, op}.
    `requester_of(item)` resuelve el solicitante original acreditado (solo al iniciar)."""
    from webapp.services import notifications
    from webapp.services import solicitudes_repository as repository
    with _lock(decoded["op"]):
        op = load_operation(decoded["op"])
        if op and op.get("state") == "completed":
            return {"status": "completed", "errors": {}, "message": "", "op": op}
        item = repository.read_item(token, decoded["base"])
        if not repository.edit_permissions(token, item, user)[1]:
            raise PermissionError("Reclasificar requiere la autorización de Arquitectura sobre la solicitud.")
        columns = repository.read_creation_columns(token)
        options = repository.lookup_options(token, columns=columns)
        base_values = ((op or {}).get("base") or {}).get("values") or decoded.get("values") or {}
        plans, errors = validate(item, decoded["base"], base_values, submission, options, columns, op)
        if errors:
            conflicts = errors.pop("_conflicts", [])
            if op:                                               # ya hubo escrituras: sigue siendo una operación PARCIAL, no descartable
                current = values_of(item.get("fields"))
                for key in conflicts:
                    op["base"]["values"][key] = current.get(key)
                op["state"] = "partial"
                _save(op)
            return {"status": "invalid", "errors": errors, "conflicts": conflicts, "item": item,
                    "message": "Revisá los contenedores marcados. No se escribió nada nuevo en SharePoint.", "op": op}
        if op:
            refresh_values(op, submission)
            op["state"] = "running"
            _save(op)
        else:
            op = start(decoded=decoded, user=user, requester=requester_of(item), submission=submission)
        try:
            for scope, step in _new_steps(op):
                if step.get("state") != "created":
                    _create(op, scope, plans.get(scope) or {}, submission.get(scope) or step.get("values") or {}, token, options, columns,
                            retry=scope in reconcile)
            _update_original(op, token, user, options, columns)
        except Stop as stop:
            op["state"] = "partial"
            _save(op)
            return {"status": "partial", "errors": {}, "message": str(stop), "op": op}
        except Exception:
            op["state"] = "partial"
            _save(op)
            raise
        op.update(state="completed", completed_at=_now_iso())
        _save(op)
        try:                                                     # la ENTREGA es otro estado: nunca revierte ni repite la operación
            title = str((repository.read_item(token, op["base_id"]).get("fields") or {}).get("Title") or "")
            op["notification"] = {"state": notifications.emit(EVENT, op["op_id"], notification_data(op, title, origin), origin=origin),
                                  "at": _now_iso()}
        except Exception as exc:                                 # noqa: BLE001
            op["notification"] = {"state": "error", "error": type(exc).__name__, "at": _now_iso()}
        _save(op)
        return {"status": "completed", "errors": {}, "message": "", "op": op}
