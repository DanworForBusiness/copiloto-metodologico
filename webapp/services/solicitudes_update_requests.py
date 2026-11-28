"""Solicitudes → «Solicitar actualización» (Etapa A, contrato ratificado 2026-11-28).

Desde la selección múltiple del landing, Arquitectura pide novedades (avance, próximos pasos, impedimentos) al COLABORADOR ASIGNADO de cada
solicitud. Reutiliza capacidades del Hub: la selección y el diálogo de lote (`solicitudes_bulk`), el servicio de correo con su layout
corporativo (`notifications`, evento `operations.architecture_request.update_requested`, destinatario dinámico = colaborador acreditado por el
padrón), la bandeja transversal (`hub_inbox.notify`, una notificación por solicitud y destinatario) y la persistencia durable del Hub
(`remote_store.write_through`, mismo patrón que el Funnel y la procedencia de reclasificaciones).

- Elegibilidad: colaborador asignado, solicitud no cerrada (Funnel «Rechazado…» o Status «Finalizado»/«Suspendido») y autorización de
  Arquitectura de quien solicita (`repository.edit_permissions`). Las exclusiones se informan sin bloquear al resto.
- Nunca escribe en SharePoint ni cambia estados o asignaciones: el acontecimiento se registra en el Hub y se integra al historial como
  «Solicitud de actualización». Correo y notificación llevan EXACTAMENTE la misma URL (la pantalla de edición de la solicitud).
- La entrega del correo es otro estado (outbox del servicio, deduplicado por clave); la notificación interna es idempotente por clave.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import yaml

from config import FEEDBACK_LOG_DIR
from core import remote_store

ROOT: Path = FEEDBACK_LOG_DIR / "solicitudes_actualizaciones"
TYPE = "solicitudes_update_request"
EVENT = "operations.architecture_request.update_requested"
SOURCE, SOURCE_LABEL, FEATURE = "solicitudes", "Arquitectura e Innovación", "update_request"
MOVEMENT = "Solicitud de actualización"
CLOSED_STATUS = ("Finalizado", "Suspendido")
log = logging.getLogger("danwor.solicitudes.audit")


def _register_source() -> None:
    """Procedencia de la bandeja: «Arquitectura e Innovación» (sin ítems derivados; solo eventos persistidos)."""
    from webapp.services import hub_inbox
    hub_inbox.register_provider(SOURCE, SOURCE_LABEL, lambda user: [])


_register_source()


def _valid_id(value) -> str:
    value = str(value or "")
    if not (value.isascii() and value.isdecimal()):
        raise ValueError("Solicitud inválida")
    return value


def _closed(fields: dict) -> bool:
    from webapp.services import solicitudes_admission as admission
    from webapp.services import solicitudes_service as service
    return bool(set(service.values(fields.get(service.FUNNEL))) & set(admission.CLOSED_FUNNEL)) \
        or bool(set(service.values(fields.get(service.STATUS))) & set(CLOSED_STATUS))


def plan(user: dict, token: str, ids: list[str], *, confirm: bool = False) -> dict:
    """Elegibilidad y agrupamiento por colaborador (sin escrituras). Devuelve {groups, eligible, excluded}.

    · Preparación del diálogo (`confirm=False`): reutiliza la instantánea del landing (`refresh=False`) y agrupa por el colaborador de la fila
      (id + nombre ya presentes); el padrón se lee solo si hace falta para AUTORIZAR (no-owner), y una única vez.
    · Confirmación (`confirm=True`): relee la lista, resuelve la identidad ACREDITADA (correo) en el padrón y re-valida autorización,
      asignación vigente, estado y elegibilidad en el servidor. Lo que llega del navegador son solo ids."""
    import time
    from webapp import access
    from webapp.services import solicitudes_bulk as bulk
    from webapp.services import solicitudes_repository as repository
    from webapp.services import solicitudes_service as service
    from webapp.services.reporting_repository import ReportingRepository

    timings, mark = {}, time.perf_counter()
    rows = bulk.selection(user["sub"], token, ids, refresh=confirm)
    timings["selection"], mark = time.perf_counter() - mark, time.perf_counter()
    people = None
    if confirm or not access.is_owner_user(user):                     # identidad (confirmación) o autorización de un no-owner: UNA lectura
        _, people = ReportingRepository().get_colaboradores_padron(token)  # correo (minúsculas) → id del colaborador
    timings["padron"], mark = time.perf_counter() - mark, time.perf_counter()
    email_of = {str(lookup_id): email for email, lookup_id in (people or {}).items()}
    groups, eligible, excluded = {}, [], []
    for row in rows:
        fields = row.get("fields") or {}
        item = {"id": str(row.get("id")), "title": str(fields.get("Title") or ""), "project": str(row.get("project_label") or ""),
                "status": " · ".join(service.values(fields.get(service.STATUS))) or "—"}
        ids_assigned = service.lookup_ids(fields, service.ASSIGNEES)
        names = service.values(fields.get(service.ASSIGNEES))
        if not ids_assigned:
            excluded.append({**item, "reason": "Sin colaborador asignado"})
            continue
        if _closed(fields):
            excluded.append({**item, "reason": "Cerrada: ya no requiere seguimiento"})
            continue
        if not repository.edit_permissions(token, row, user, people=people)[1]:
            excluded.append({**item, "reason": "Sin autorización de Arquitectura sobre la solicitud"})
            continue
        recipients = []
        for index, lookup_id in enumerate(ids_assigned):
            name = names[index] if index < len(names) else ""
            if people is None:                                        # preparación sin padrón: el colaborador de la fila (id + nombre)
                recipients.append((f"id:{lookup_id}", name or f"Colaborador #{lookup_id}"))
                continue
            email = email_of.get(str(lookup_id), "")
            if email:                                                  # también si es quien solicita: no hay exclusión funcional por autoasignación
                recipients.append((email, name or email))
        if not recipients:
            excluded.append({**item, "reason": "El colaborador asignado no tiene una identidad acreditada en el padrón"})
            continue
        eligible.append(item)
        for key, name in recipients:
            groups.setdefault(key, {"email": "" if key.startswith("id:") else key, "name": name, "items": []})["items"].append(item)
    timings["eligibility"] = time.perf_counter() - mark
    log.info("operation=update_request_plan confirm=%s items=%s timings=%s", confirm, len(rows), {k: round(v, 3) for k, v in timings.items()})
    return {"groups": list(groups.values()), "eligible": eligible, "excluded": excluded}


def _path(item_id: str) -> Path:
    return ROOT / f"{_valid_id(item_id)}.yaml"


def _record(item_id: str, entry: dict) -> None:
    path = _path(item_id)
    try:
        current = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
    except (OSError, yaml.YAMLError):
        current = {}
    entries = [e for e in current.get("entries", []) if e.get("key") != entry["key"]] + [entry]   # idempotente por clave
    path.parent.mkdir(parents=True, exist_ok=True)
    remote_store.write_through(path, yaml.safe_dump({"type": TYPE, "item_id": item_id, "entries": entries}, allow_unicode=True, sort_keys=False))


def execute(user: dict, token: str, ids: list[str], *, origin: str | None = None) -> dict:
    """Re-valida en el servidor y ejecuta: un correo por colaborador, una notificación por solicitud y destinatario, y el movimiento durable."""
    from webapp.services import hub_inbox, notifications
    current = plan(user, token, ids, confirm=True)                          # re-validación completa en el servidor
    batch, now = uuid4().hex, datetime.now(timezone.utc)
    when = now.astimezone(_zone()).strftime("%d/%m/%Y %H:%M")
    actor = {"email": str(user.get("email") or user.get("sub") or ""), "name": str(user.get("name") or user.get("email") or user.get("sub") or "")}
    link = lambda item_id: notifications.hub_link(f"/operaciones/solicitudes/{item_id}/editar", origin)
    mail, notified = {}, 0
    for group in current["groups"]:
        for item in group["items"]:
            key = f"{batch}:{item['id']}:{group['email']}"
            _record(item["id"], {"key": key, "at": now.isoformat(), "actor_email": actor["email"], "actor_name": actor["name"],
                                 "recipient_email": group["email"], "recipient_name": group["name"]})
            notified += bool(hub_inbox.notify(group["email"], source=SOURCE, feature=FEATURE, key=key,
                             text=f"Solicitud de actualización · #{item['id']} «{item['title']}» · pedida por {actor['name']}",
                             url=f"/operaciones/solicitudes/{item['id']}/editar", at=now.isoformat(), open_label="Abriendo solicitud…"))
        data = {"collaborator_email": group["email"], "collaborator_name": group["name"], "actor": actor["name"], "requested_at": when,
                "requests": [{**item, "url": link(item["id"])} for item in group["items"]]}
        mail[group["email"]] = notifications.emit(EVENT, f"{batch}:{group['email']}", data, origin=origin)
    log.info("operation=update_request actor=%s batch=%s items=%s recipients=%s", actor["email"], batch,
             ",".join(i["id"] for i in current["eligible"]), len(current["groups"]))
    return {**current, "batch": batch, "mail": mail, "notified": notified, "expected_notifications": sum(len(g["items"]) for g in current["groups"])}


# Resultado del correo por colaborador (`notifications.emit`): «queued» = aceptado por el servicio (outbox, entrega con reintentos);
# «duplicate» = ya estaba encolado con la misma clave. Cualquier otro estado (deshabilitado, sin destinatarios, configuración incompleta,
# error o rechazo) significa que el correo NO salió y se informa como tal.
MAIL_OK = ("queued", "duplicate")


def outcome(result: dict) -> dict:
    """Feedback EFECTIVO de una ejecución, sin comunicar un éxito total si algo no se procesó: {tone, text}.
    Distingue el registro y la notificación del Hub del resultado del correo, y las solicitudes que dejaron de ser elegibles al confirmar."""
    eligible, groups, excluded = result.get("eligible", []), result.get("groups", []), result.get("excluded", [])
    if not eligible:
        reasons = "; ".join(sorted({e["reason"] for e in excluded})) or "sin solicitudes elegibles"
        return {"tone": "warn", "text": f"No se solicitó ninguna actualización: {reasons}."}
    mail = result.get("mail", {})
    failed = [g["name"] for g in groups if mail.get(g["email"]) not in MAIL_OK]
    hub_ok = result.get("notified", 0) >= result.get("expected_notifications", 0)
    n, c = len(eligible), len(groups)
    done = f"{n} {'solicitud' if n == 1 else 'solicitudes'} a {c} {'colaborador' if c == 1 else 'colaboradores'}"
    if not failed and hub_ok and not excluded:
        text = f"Actualización solicitada correctamente a {groups[0]['name']}" if n == 1 and c == 1             else f"Se solicitó la actualización de {done}"
        return {"tone": "success", "text": text}
    parts = [f"Se registró la solicitud de actualización de {done}"]
    if not hub_ok:
        parts.append("algunas notificaciones del Hub no se pudieron registrar")
    if failed:
        parts.append(f"el correo no se pudo enviar a {', '.join(failed)}")
    if excluded:
        parts.append(f"{len(excluded)} {'solicitud no se procesó' if len(excluded) == 1 else 'solicitudes no se procesaron'} (ya no eran elegibles)")
    return {"tone": "punch", "text": ", pero ".join(parts[:2]) + ("; " + "; ".join(parts[2:]) if parts[2:] else "") + "."}


def _zone():
    from webapp.services.busqueda_repository import BUSINESS_TZ
    return BUSINESS_TZ


def history_rows(item_id: str) -> list[dict]:
    """Movimientos «Solicitud de actualización» de la solicitud (mismo contrato de fila que el journal)."""
    try:
        path = _path(item_id)
        data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
    except (OSError, ValueError, yaml.YAMLError):
        return []
    rows = []
    for entry in data.get("entries", []) if data.get("type") == TYPE else ():
        try:
            moment = datetime.fromisoformat(str(entry.get("at")))
        except ValueError:
            continue
        rows.append({"id": f"update_request:{entry.get('key')}", "movement": MOVEMENT, "at": moment.isoformat(),
                     "date": moment.astimezone(_zone()).strftime("%d/%m/%Y %H:%M"), "actor": entry.get("actor_name") or entry.get("actor_email") or "—",
                     "text": f"Se solicitó una actualización al colaborador asignado: {entry.get('recipient_name') or entry.get('recipient_email')}",
                     "source": "Hub"})
    return rows
