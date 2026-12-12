"""Admission validation, separate from transport and operational status."""

from webapp.services import solicitudes_service as service
import logging

REQUESTED = "Solicitado"
APPROVED = "Aprobado para Arquitectura"
REJECTED = "Rechazado, Aplica Operaciones"          # «Derivar a Operaciones»: la demanda no es de Arquitectura y la gestiona Operaciones
DECLINED = "Rechazado"                               # «Rechazar»: la demanda no corresponde o no es válida (cierre sin derivación)
CLOSED_FUNNEL = frozenset((REJECTED, DECLINED))      # decisiones de admisión que cierran la solicitud (listados, descripción)
COMMITMENT_STATES = frozenset(("Planificado", "En curso", "Finalizado"))
CLOSED_STATUS = ("Finalizado", "Suspendido")         # Status Arquitectura que cierran la solicitud


def is_closed(fields) -> bool:
    """Solicitud CERRADA: decisión de admisión que la cierra (rechazo/derivación) o Status Arquitectura «Finalizado»/«Suspendido».
    Fuente única de la clasificación para «Solicitar actualización» y la remediación administrativa del owner (sin correo)."""
    fields = fields or {}
    return bool(set(service.values(fields.get(service.FUNNEL))) & CLOSED_FUNNEL) \
        or bool(set(service.values(fields.get(service.STATUS))) & set(CLOSED_STATUS))


def audit_approval(actor, item_id, correlation):
    """Only called after reread confirms the admission PATCH; no narrative data."""
    logging.getLogger('danwor.solicitudes.audit').info(
        'actor=%s item=%s operation=funnel_reconciliation transition="%s -> %s" correlation=%s',
        actor, item_id, REQUESTED, APPROVED, correlation,
    )


def description_correction_open(fields):
    """Demanda todavía NO TOMADA: Funnel `Solicitado` y sin colaborador asignado (por LookupId ni por valor).

    Habilita a cualquier usuario autorizado en Operaciones a corregir SOLO la Descripción de la demanda; no otorga
    `can_edit` ni permisos de Arquitectura. Ante cualquier representación de asignación, falla cerrado."""
    fields = fields or {}
    return (fields.get(service.FUNNEL) == REQUESTED
            and not service.lookup_ids(fields, service.ASSIGNEES)
            and not service.values(fields.get(service.ASSIGNEES)))


class AdmissionContractError(ValueError):
    pass


def validate_column(columns):
    """Require an explicitly writable choice admission catalog.

    Additional actual choices are retained, never treated as admission events.
    This check does not claim that a user has effective Microsoft write access.
    """
    definition = next((c for c in columns if c.get("name") == service.FUNNEL), {})
    choice = definition.get("choice")
    choices = choice.get("choices") if isinstance(choice, dict) else None
    if (not isinstance(choices, list) or not choices
            or any(not isinstance(value, str) or not value.strip() for value in choices)
            or len(set(choices)) != len(choices)
            or not {REQUESTED, APPROVED, REJECTED}.issubset(choices)
            or definition.get("readOnly") is not False
            or definition.get("calculated") is not None):
        raise AdmissionContractError(
            "No se pudo confirmar el catálogo editable de Status funnel. No se modificó la admisión."
        )
    return definition


def declined_available(columns) -> bool:
    """«Rechazado» es un valor ADICIONAL del catálogo existente de Status funnel: hay que agregarlo en SharePoint. Hasta entonces «Rechazar»
    se ofrece deshabilitado (nunca se escribe un valor que la columna no admite)."""
    definition = next((c for c in columns if c.get("name") == service.FUNNEL), {})
    choice = definition.get("choice")
    return isinstance(choice, dict) and DECLINED in (choice.get("choices") or [])


def proposes_approval(fields, submitted, payload):
    """Reconcile only on explicit save, using the validated effective state.

    Payload is service.changes output. Submitted values alone cannot approve.
    Existing dates/states count, but removals/reversions in this save also count.
    """
    if fields.get(service.FUNNEL) != REQUESTED:
        return False
    effective = service.form_values({**fields, **payload})
    return (effective[service.STATUS] in COMMITMENT_STATES
            or bool(effective[service.PLANNED]) or bool(effective[service.ACTUAL]))


def approval_patch(fields, submitted, operational_patch, columns, *, confirmed):
    """Add admission to the SAME partial patch, only with explicit confirmation."""
    if service.FUNNEL in operational_patch:
        raise ValueError("Status funnel no admite edición libre.")
    result = dict(operational_patch)
    if proposes_approval(fields, submitted, operational_patch):
        validate_column(columns)
        if confirmed is not True:
            raise ValueError(
                "Esta solicitud tiene actividad comprometida por Arquitectura, pero su Funnel continúa en Solicitado. "
                "Al guardar, se actualizará a Aprobado para Arquitectura. ¿Continuar?"
            )
        result[service.FUNNEL] = APPROVED
    return result


def rejection_reason(fields, reason, columns, *, confirmed, any_state=False):
    """Validate admission; journal persistence supplies timestamp and identity.

    `any_state`: excepción del APP_OWNER (remediación administrativa) — la MISMA decisión en cualquier estado, incluso finalizada o
    cerrada. Para el resto de los roles sigue exigiendo Funnel «Solicitado». La resuelve el router (identidad de la sesión), nunca el cliente."""
    validate_column(columns)
    if not any_state and fields.get(service.FUNNEL) != REQUESTED:
        raise ValueError("La solicitud ya tiene una decisión de admisión. No se puede rechazar.")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Ingresá una justificación para tu decisión.")
    if confirmed is not True:
        raise ValueError("Confirmá expresamente el rechazo de la demanda.")
    return service.normalize_narrative(reason.strip())


REJECTED_EVENT = "operations.architecture_request.rejected"
DECLINED_EVENT = "operations.architecture_request.declined"
REASON_EXCERPT = 1500


def announce_rejection(token, columns, item_id, entry_id, updated, reason, user, *, origin=None):
    """Evento de negocio `operations.architecture_request.rejected`: SOLO tras la confirmación durable del rechazo (la relectura mostró el Funnel
    en REJECTED y el movimiento `entry_id` del historial preservado). Clave idempotente = solicitud + id del movimiento firmado del historial:
    el mismo rechazo nunca se notifica dos veces (reintentos, reenvíos, refrescos) y un rechazo POSTERIOR legítimo —otro movimiento, tras volver
    la solicitud a «Solicitado»— tiene clave propia. Datos: solo lo confirmado por SharePoint y por el diálogo. Destinatarios, envío y
    reintentos son del servicio de notificaciones. La lectura del rótulo de Proyecto usa el token DELEGADO del usuario (nunca la identidad de
    aplicación de las notificaciones). Nunca lanza ni afecta el rechazo ya confirmado."""
    from webapp.services import notifications
    from webapp.services import solicitudes_repository as repository
    from webapp.services.solicitudes_creation import _business_time
    if not notifications.enabled():
        return {"dispatch": "disabled", "state": "disabled", "category": "disabled", "http_status": None}
    try:
        fields = updated.get("fields") or {}
        project = service.project_label(fields)
        if not project and token:
            try:
                catalog = repository.lookup_options(token, (service.PROJECT,), columns=columns).get(service.PROJECT)
                project = service.project_label(fields, catalog)
            except Exception:                                    # noqa: BLE001 — sin rótulo, el correo omite el Proyecto (nunca inventa uno)
                project = ""
        key = f"{item_id}:{entry_id}"
        dispatch = notifications.emit(REJECTED_EVENT, key, {
            "id": str(item_id),
            "title": str(fields.get("Title") or ""),
            "project": project,
            "funnel": str(fields.get(service.FUNNEL) or ""),
            "actor": str(user.get("email") or user.get("name") or ""),
            "rejected_at": _business_time(updated.get("lastModifiedDateTime")),
            "reason": notifications.readable_text(reason, REASON_EXCERPT),
            "url": notifications.hub_link(f"/operaciones/solicitudes/{item_id}/editar", origin),
        }, origin=origin)
        result = notifications.delivery_status(REJECTED_EVENT, key)
        if result["state"] == "unknown" and dispatch in {"disabled", "no_recipients", "config_incomplete"}:
            result["state"] = dispatch
        if result["category"] == "no_recipients":
            result["state"] = "no_recipients"
        elif result["category"] == "config_incomplete":
            result["state"] = "config_incomplete"
        return {"dispatch": dispatch, **result}
    except Exception as exc:                                      # noqa: BLE001 — la notificación es accesoria: el rechazo ya está confirmado
        logging.getLogger("danwor.solicitudes.audit").warning("operation=reject notification=unverified item=%s error=%s", item_id, type(exc).__name__)
        return {"dispatch": "error", "state": "unknown", "category": "internal", "http_status": None}


def announce_decline(token, columns, item_id, entry_id, updated, reason, user, *, origin=None):
    """Evento `operations.architecture_request.declined` («Rechazar»: «Solicitado» → «Rechazado»), SOLO tras la confirmación durable. Misma
    clave idempotente y mismos datos que la derivación, más el destinatario: el SOLICITANTE acreditado — el original registrado en la procedencia
    de la reclasificación si la hubo, o el creador según SharePoint (nunca una dirección tipeada). Copia a Operaciones (política del evento)."""
    from webapp.services import notifications
    from webapp.services import solicitudes_repository as repository
    from webapp.services import solicitudes_reclassification as reclassification
    from webapp.services.solicitudes_creation import _business_time
    if not notifications.enabled():
        return {"dispatch": "disabled", "state": "disabled", "category": "disabled", "http_status": None}
    try:
        fields = updated.get("fields") or {}
        project = service.project_label(fields)
        if not project and token:
            try:
                catalog = repository.lookup_options(token, (service.PROJECT,), columns=columns).get(service.PROJECT)
                project = service.project_label(fields, catalog)
            except Exception:                                    # noqa: BLE001
                project = ""
        creator = repository.creator_email(token, updated) if token else ""
        requester = reclassification.original_requester(str(item_id), {"email": creator})
        key = f"{item_id}:{entry_id}"
        dispatch = notifications.emit(DECLINED_EVENT, key, {
            "id": str(item_id),
            "title": str(fields.get("Title") or ""),
            "project": project,
            "funnel": str(fields.get(service.FUNNEL) or ""),
            "actor": str(user.get("email") or user.get("name") or ""),
            "rejected_at": _business_time(updated.get("lastModifiedDateTime")),
            "reason": notifications.readable_text(reason, REASON_EXCERPT),
            "url": notifications.hub_link(f"/operaciones/solicitudes/{item_id}/editar", origin),
            "requester_email": requester["email"],
        }, origin=origin)
        result = notifications.delivery_status(DECLINED_EVENT, key)
        if result["state"] == "unknown" and dispatch in {"disabled", "no_recipients", "config_incomplete"}:
            result["state"] = dispatch
        if result["category"] in ("no_recipients", "config_incomplete"):
            result["state"] = result["category"]
        return {"dispatch": dispatch, **result}
    except Exception as exc:                                      # noqa: BLE001
        logging.getLogger("danwor.solicitudes.audit").warning("operation=decline notification=unverified item=%s error=%s", item_id, type(exc).__name__)
        return {"dispatch": "error", "state": "unknown", "category": "internal", "http_status": None}
