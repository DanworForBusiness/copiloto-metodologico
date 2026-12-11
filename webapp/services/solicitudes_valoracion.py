"""Solicitudes → cierre notificado y valoración del servicio de Arquitectura e Innovación.

UN solo circuito, consumido por dos disparadores:
  · automático: la transición EFECTIVA de Status Arquitectura a «Finalizado» (guardado individual o «Ajustar en lote»), confirmada por la
    relectura de SharePoint. Nunca por guardados sucesivos de una solicitud ya finalizada ni retrospectivamente;
  · manual: «Solicitar feedback» (APP_OWNER) desde la selección individual/múltiple, con la MISMA elegibilidad informada que «Solicitar
    actualización» (procesadas y omitidas con su motivo).
Ambos usan el MISMO servicio de correo (`notifications`, evento `operations.architecture_request.closed`), la MISMA plantilla y el MISMO
registro durable del Hub (`remote_store.write_through` bajo `feedback_log/`, igual que «Solicitar actualización»). Nunca escribe en SharePoint ni
cambia estado, fechas, asignación o clasificación.

Valoración: escala 1–5. El enlace de cada estrella del correo abre el Hub con la valoración PRESELECCIONADA (GET sin efectos); solo el POST
explícito «Enviar valoración» la registra. Autorización CONTEXTUAL por recurso y acción: solo el solicitante acreditado al que se envió la
invitación (identidad del servidor: procedencia del Hub o metadata de SharePoint, nunca un dato del cliente), sin requerir Operaciones. Una
única valoración vigente por solicitud: los reintentos no duplican y una valoración registrada no se reescribe.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import yaml

from config import FEEDBACK_LOG_DIR
from core import remote_store
from webapp.services import solicitudes_update_requests as _update_requests  # noqa: F401 — registra la procedencia «Arquitectura e Innovación» de la bandeja

ROOT: Path = FEEDBACK_LOG_DIR / "solicitudes_valoraciones"
TYPE = "solicitudes_service_rating"
EVENT = "operations.architecture_request.closed"
FINAL = "Finalizado"
SCALE = {1: "Muy insatisfecho", 2: "Insatisfecho", 3: "Neutral", 4: "Satisfecho", 5: "Muy satisfecho"}
COMMENT_MAX = 2000
OBSERVATION = "Observación de Arquitectura"
MOVEMENT_CLOSURE, MOVEMENT_REQUEST, MOVEMENT_RATING = "Cierre notificado", "Solicitud de feedback", "Valoración del servicio"
log = logging.getLogger("danwor.solicitudes.audit")
_lock = threading.Lock()


class RatingForbidden(PermissionError):
    pass


def _valid_id(value) -> str:
    value = str(value or "")
    if not (value.isascii() and value.isdecimal() and value.strip("0")):
        raise ValueError("Solicitud inválida")
    return value


def _zone():
    from webapp.services.busqueda_repository import BUSINESS_TZ
    return BUSINESS_TZ


def _path(item_id: str) -> Path:
    return ROOT / f"{_valid_id(item_id)}.yaml"


def load(item_id: str) -> dict:
    try:
        path = _path(item_id)
        data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
    except (OSError, ValueError, yaml.YAMLError):
        data = {}
    if data.get("type") != TYPE:
        data = {}
    return {"type": TYPE, "item_id": str(item_id), "invitations": list(data.get("invitations") or []), "rating": data.get("rating") or None}


def _save(item_id: str, data: dict) -> None:
    path = _path(item_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    remote_store.write_through(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def rating(item_id: str) -> dict | None:
    return load(item_id)["rating"]


# ── elegibilidad y contenido del correo ──────────────────────────────────────────────────────────────────────────────────────────────────
def finalized(fields) -> bool:
    from webapp.services import solicitudes_service as service
    return FINAL in service.values((fields or {}).get(service.STATUS))


def attended(fields) -> bool:
    """Finalizada y atendida por Arquitectura: Status «Finalizado» sin una decisión de admisión que la haya rechazado o derivado."""
    from webapp.services import solicitudes_admission as admission
    from webapp.services import solicitudes_service as service
    return finalized(fields) and not set(service.values((fields or {}).get(service.FUNNEL))) & admission.CLOSED_FUNNEL


def closing_message(fields, item_id) -> str:
    """Mensaje de cierre YA registrado por Arquitectura: la observación de Arquitectura firmada más reciente (nunca se pide redactarlo de nuevo)."""
    from webapp.services import solicitudes_journal as journal
    from webapp.services import solicitudes_service as service
    try:
        rows = journal.history((fields or {}).get(service.COMMENTS), str(item_id))
    except Exception:                                                     # noqa: BLE001 — sin mensaje legible, el correo lo omite
        return ""
    return next((row["text"] for row in rows if row.get("movement") == OBSERVATION and row.get("at")), "")


def requester(token: str, item: dict) -> dict:
    """Solicitante acreditado: el ORIGINAL de la procedencia (reclasificación) o el creador según SharePoint. Nunca un dato tipeado."""
    from webapp.services import solicitudes_reclassification as reclassification
    from webapp.services import solicitudes_repository as repository
    creator = repository.creator_email(token, item) if token else ""
    name = str((((item or {}).get("createdBy") or {}).get("user") or {}).get("displayName") or "")
    return reclassification.original_requester(str(item.get("id")), {"email": creator, "name": name})


def _project(token, fields) -> str:
    from webapp.services import solicitudes_repository as repository
    from webapp.services import solicitudes_service as service
    project = service.project_label(fields)
    if not project and token:
        try:
            catalog = repository.lookup_options(token, (service.PROJECT,)).get(service.PROJECT)
            project = service.project_label(fields, catalog)
        except Exception:                                                 # noqa: BLE001 — sin rótulo, el correo omite el Proyecto
            project = ""
    return project


def rating_link(item_id: str, stars: int | None = None, origin: str | None = None) -> str:
    from webapp.services import notifications
    return notifications.hub_link(f"/operaciones/solicitudes/{item_id}/valoracion" + (f"?estrellas={stars}" if stars else ""), origin)


def invite(token: str, item: dict, user: dict, *, trigger: str, key: str, origin: str | None = None, who: dict | None = None) -> dict:
    """Envía el correo de cierre y valoración (MISMO servicio y plantilla para ambos disparadores) y registra la invitación en el Hub.
    La invitación registrada es la que autoriza luego al solicitante a valorar. Devuelve {dispatch, requester}."""
    from webapp.services import notifications
    from webapp.services import solicitudes_service as service
    from webapp.services.solicitudes_creation import _business_time
    item_id = _valid_id(item.get("id"))
    fields = item.get("fields") or {}
    who = who or requester(token, item)
    actor = {"email": str(user.get("email") or user.get("sub") or ""), "name": str(user.get("name") or user.get("email") or user.get("sub") or "")}
    now = datetime.now(timezone.utc)
    entry = {"key": key, "at": now.isoformat(), "trigger": trigger, "actor_email": actor["email"], "actor_name": actor["name"],
             "requester_email": str(who.get("email") or "").lower(), "requester_name": str(who.get("name") or ""),
             "title": str(fields.get("Title") or ""), "project": _project(token, fields)}
    with _lock:
        data = load(item_id)
        if any(i.get("key") == key for i in data["invitations"]):          # mismo disparador reprocesado: idempotente
            return {"dispatch": "duplicate", "requester": who}
        data["invitations"].append(entry)
        _save(item_id, data)
    dispatch = notifications.emit(EVENT, key, {
        "id": item_id, "title": entry["title"], "project": entry["project"],
        "status": " · ".join(service.values(fields.get(service.STATUS))) or FINAL,
        "closed_at": _business_time(item.get("lastModifiedDateTime")),
        "message": notifications.readable_text(closing_message(fields, item_id), 3000),
        "requester_email": entry["requester_email"], "requester_name": entry["requester_name"],
        "url": notifications.hub_link(f"/operaciones/solicitudes/{item_id}/editar", origin),
        "rating_links": [{"stars": n, "label": SCALE[n], "url": rating_link(item_id, n, origin)} for n in SCALE],
    }, origin=origin)
    log.info("operation=closure_invitation item=%s trigger=%s dispatch=%s actor=%s", item_id, trigger, dispatch, actor["email"])
    return {"dispatch": dispatch, "requester": who}


def announce_closure(token: str, before: dict, updated: dict, user: dict, *, origin: str | None = None) -> str:
    """Disparador automático: SOLO ante una transición EFECTIVA a «Finalizado» (antes no lo estaba; la relectura confirma que sí). Clave =
    solicitud + versión confirmada: el mismo cierre nunca se notifica dos veces. Nunca lanza ni afecta el guardado ya confirmado."""
    try:
        if finalized((before or {}).get("fields")) or not attended((updated or {}).get("fields")):
            return "not_applicable"
        version = str(updated.get("eTag") or updated.get("@odata.etag") or updated.get("lastModifiedDateTime") or "")
        return invite(token, updated, user, trigger="auto", key=f"{_valid_id(updated.get('id'))}:closed:{version}", origin=origin)["dispatch"]
    except Exception as exc:                                              # noqa: BLE001 — accesorio al cierre confirmado
        log.warning("operation=closure_invitation notification=unverified item=%s error=%s", (updated or {}).get("id"), type(exc).__name__)
        return "error"


# ── «Solicitar feedback» (manual, APP_OWNER) ─────────────────────────────────────────────────────────────────────────────────────────────
def plan(user: dict, token: str, ids: list[str], *, confirm: bool = False) -> dict:
    """Elegibles (finalizadas, atendidas por Arquitectura, sin valoración, con solicitante acreditado) y omitidas con su motivo. Sin escrituras.
    En la confirmación relee la lista (nunca confía en la instantánea del diálogo)."""
    from webapp import access
    from webapp.services import solicitudes_bulk as bulk
    from webapp.services import solicitudes_service as service
    if not access.is_owner_user(user):
        raise RatingForbidden("Solo el owner del Hub puede solicitar feedback.")
    rows = bulk.selection(user["sub"], token, ids, refresh=confirm)
    eligible, excluded = [], []
    for row in rows:
        fields = row.get("fields") or {}
        item = {"id": str(row.get("id")), "title": str(fields.get("Title") or ""), "project": str(row.get("project_label") or ""),
                "status": " · ".join(service.values(fields.get(service.STATUS))) or "—"}
        if not finalized(fields):
            excluded.append({**item, "reason": "No está finalizada"})
        elif not attended(fields):
            excluded.append({**item, "reason": "Rechazada o derivada: no fue atendida por Arquitectura"})
        elif rating(item["id"]):
            excluded.append({**item, "reason": "Ya tiene una valoración registrada"})
        else:
            who = requester(token, row) if confirm else None
            if confirm and not who.get("email"):
                excluded.append({**item, "reason": "Sin solicitante acreditado al que enviar el correo"})
                continue
            eligible.append({**item, "row": row, "requester": who})
    return {"eligible": eligible, "excluded": excluded}


def execute(user: dict, token: str, ids: list[str], *, origin: str | None = None) -> dict:
    """Re-valida en el servidor y envía, por solicitud, EXACTAMENTE el mismo correo del cierre automático. Reiterable mientras no haya valoración."""
    current = plan(user, token, ids, confirm=True)
    batch, mail = uuid4().hex, {}
    for item in current["eligible"]:
        mail[item["id"]] = invite(token, item["row"], user, trigger="manual", key=f"{item['id']}:feedback:{batch}", origin=origin,
                                  who=item["requester"])["dispatch"]
    log.info("operation=feedback_request actor=%s batch=%s items=%s", user.get("sub"), batch, ",".join(mail))
    return {**current, "batch": batch, "mail": mail}


MAIL_OK = ("queued", "duplicate", "captured_no_send")


def outcome(result: dict) -> dict:
    """Feedback EFECTIVO de «Solicitar feedback» (mismo aviso superior que «Solicitar actualización»): {tone, text}."""
    eligible, excluded, mail = result.get("eligible", []), result.get("excluded", []), result.get("mail", {})
    if not eligible:
        reasons = "; ".join(sorted({e["reason"] for e in excluded})) or "sin solicitudes elegibles"
        return {"tone": "warn", "text": f"No se solicitó feedback: {reasons}."}
    failed = [i["id"] for i in eligible if mail.get(i["id"]) not in MAIL_OK]
    n = len(eligible)
    done = f"{n} {'solicitud' if n == 1 else 'solicitudes'}"
    if not failed and not excluded:
        return {"tone": "success", "text": f"Se solicitó feedback de {done}."}
    parts = [f"Se registró la solicitud de feedback de {done}"]
    if failed:
        parts.append(f"el correo no se pudo enviar para #{', #'.join(failed)}")
    if excluded:
        parts.append(f"{len(excluded)} {'solicitud se omitió' if len(excluded) == 1 else 'solicitudes se omitieron'} (ya no eran elegibles)")
    return {"tone": "punch", "text": ", pero ".join(parts[:2]) + ("; " + "; ".join(parts[2:]) if parts[2:] else "") + "."}


# ── valoración del solicitante ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def invitation_for(item_id: str, user: dict) -> dict | None:
    """Autorización contextual por recurso y acción: la invitación más reciente dirigida a la identidad de la sesión, o None."""
    actor = str((user or {}).get("sub") or "").strip().lower()
    if not actor:
        return None
    return next((i for i in reversed(load(item_id)["invitations"]) if str(i.get("requester_email") or "").lower() == actor), None)


def parse_stars(value) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isascii() and text.isdecimal() and int(text) in SCALE else None


def submit(item_id: str, user: dict, stars, comment) -> tuple[dict, bool]:
    """Registra la valoración del solicitante invitado. (valoración vigente, creada). Una valoración ya registrada no se reescribe: el reintento
    devuelve la vigente (created=False). No toca la solicitud ni su estado."""
    item_id = _valid_id(item_id)
    value = parse_stars(stars)
    if value is None:
        raise ValueError("Elegí una valoración de 1 a 5 estrellas.")
    text = str(comment or "").strip()
    if len(text) > COMMENT_MAX:
        raise ValueError(f"El comentario admite hasta {COMMENT_MAX} caracteres.")
    with _lock:
        data = load(item_id)
        invitation = invitation_for(item_id, user)
        if not invitation:
            raise RatingForbidden("Solo el solicitante al que se le pidió la valoración puede registrarla.")
        if data["rating"]:
            return data["rating"], False
        data["rating"] = {"stars": value, "label": SCALE[value], "comment": text, "requester_email": invitation["requester_email"],
                          "requester_name": str(user.get("name") or invitation.get("requester_name") or ""),
                          "at": datetime.now(timezone.utc).isoformat()}
        _save(item_id, data)
    log.info("operation=service_rating item=%s stars=%s actor=%s", item_id, value, invitation["requester_email"])
    return data["rating"], True


RATED_EVENT = "operations.architecture_request.rated"
INBOX_SOURCE, INBOX_FEATURE = "solicitudes", "service_rating"          # procedencia «Arquitectura e Innovación» (la registra «Solicitar actualización»)


def announce_rating(item_id: str, record: dict, *, origin: str | None = None) -> dict:
    """Feedback recibido: correo a Arquitectura e Innovación (NOTIFICATIONS_ARQ_RECIPIENTS) y aviso en la bandeja del Hub del APP_OWNER.
    Solo para una valoración RECIÉN registrada; clave = solicitud (una valoración por solicitud): un reintento nunca duplica. Nunca lanza."""
    from webapp import access
    from webapp.services import hub_inbox, notifications
    item_id = _valid_id(item_id)
    invitation = next((i for i in reversed(load(item_id)["invitations"]) if i.get("requester_email") == record.get("requester_email")), {})
    shown = display(record) or {}
    requester = str(record.get("requester_name") or "").strip()
    requester = f"{requester} ({record.get('requester_email')})" if requester else str(record.get("requester_email") or "")
    rating = f"{shown.get('glyphs', '')} {record.get('stars')}/5 · {record.get('label', '')}".strip()
    key, path = f"{item_id}:rated", f"/operaciones/solicitudes/{item_id}/editar"
    try:
        mail = notifications.emit(RATED_EVENT, key, {
            "id": item_id, "title": invitation.get("title", ""), "project": invitation.get("project", ""), "requester": requester,
            "rating": rating, "comment": notifications.readable_text(record.get("comment") or "", 2000), "rated_at": shown.get("date", ""),
            "url": notifications.hub_link(path, origin)}, origin=origin)
        title = f" «{invitation['title']}»" if invitation.get("title") else ""
        inbox = sum(bool(hub_inbox.notify(owner, source=INBOX_SOURCE, feature=INBOX_FEATURE, key=key,
                                          text=f"Feedback recibido · #{item_id}{title} · {record.get('stars')}/5 {record.get('label', '')}",
                                          url=path, at=record.get("at"), open_label="Abriendo solicitud…"))
                    for owner in sorted(access.owner_emails()))
    except Exception as exc:                                                # noqa: BLE001 — la notificación es accesoria a la valoración
        log.warning("operation=service_rating_notice item=%s error=%s", item_id, type(exc).__name__)
        return {"mail": "error", "inbox": 0}
    log.info("operation=service_rating_notice item=%s mail=%s inbox=%s", item_id, mail, inbox)
    return {"mail": mail, "inbox": inbox}


def ratings(item_ids) -> dict:
    """Valoraciones registradas (para mostrar) de las solicitudes dadas: {id: display}. Solo lectura del registro local restaurado."""
    found = {}
    for item_id in item_ids:
        try:
            record = rating(str(item_id))
        except ValueError:
            continue
        if record:
            found[str(item_id)] = display(record)
    return found


def display(record: dict | None) -> dict | None:
    """Valoración lista para mostrar (estrellas, fecha local)."""
    if not record:
        return None
    try:
        when = datetime.fromisoformat(str(record.get("at"))).astimezone(_zone()).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        when = "—"
    stars = int(record.get("stars") or 0)
    return {**record, "date": when, "glyphs": "★" * stars + "☆" * (5 - stars)}


def history_rows(item_id: str) -> list[dict]:
    """Movimientos del Hub para el historial único de la solicitud: cierre notificado / solicitud de feedback y valoración recibida."""
    try:
        data = load(item_id)
    except ValueError:
        return []
    rows = []
    for entry in data["invitations"]:
        try:
            moment = datetime.fromisoformat(str(entry.get("at")))
        except ValueError:
            continue
        auto = entry.get("trigger") == "auto"
        rows.append({"id": f"rating_invitation:{entry.get('key')}", "movement": MOVEMENT_CLOSURE if auto else MOVEMENT_REQUEST,
                     "at": moment.isoformat(), "date": moment.astimezone(_zone()).strftime("%d/%m/%Y %H:%M"),
                     "actor": entry.get("actor_name") or entry.get("actor_email") or "—",
                     "text": ("Se notificó el cierre al solicitante con la invitación a valorar el servicio: " if auto else
                              "Se pidió al solicitante que valore el servicio: ") + str(entry.get("requester_name") or entry.get("requester_email") or "—"),
                     "source": "Hub"})
    shown = display(data["rating"])
    if shown:
        rows.append({"id": f"rating:{item_id}", "movement": MOVEMENT_RATING, "at": datetime.fromisoformat(shown["at"]).isoformat(),
                     "date": shown["date"], "actor": shown.get("requester_name") or shown.get("requester_email") or "—",
                     "text": f"{shown['glyphs']} {shown['stars']}/5 · {shown['label']}" + (f" — {shown['comment']}" if shown.get("comment") else ""),
                     "source": "Hub"})
    return rows
