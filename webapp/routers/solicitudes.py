"""Authenticated Operations requests pages."""
from urllib.error import HTTPError, URLError
from concurrent.futures import ThreadPoolExecutor
import dataclasses
import hashlib
import logging

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from core.content_registry import DEFAULT_PACK
from webapp import access, hub_metrics_access, operations_access, workspaces
from webapp.services import auth_service, pagination, solicitudes_snapshot
from webapp.services import solicitudes_creation as creation
from webapp.services import solicitudes_admission as admission
from webapp.services import solicitudes_journal as journal
from webapp.services import solicitudes_repository as repository
from webapp.services import solicitudes_service as service
from webapp.templating import templates

router = APIRouter()
PATH = "/operaciones/solicitudes"
FILTERS = {
    service.STATUS: "Status Arquitectura",
    "Prioridad": "Prioridad",
    service.FUNNEL: "Status funnel",
    service.ASSIGNEES: "Colaborador Asignado",
}


def _user(request):
    user = auth_service.session_user(request)
    if user and not operations_access.is_operations_authorized(request):
        raise HTTPException(403, "No autorizado para Operaciones")
    return user


# ── Acceso contextual del colaborador asignado (Etapa B) ──────────────────────────────────────────────────────────────────────────
# Quien NO tiene Operaciones pero está admitido al Hub puede abrir, consultar, registrar avances y ver el historial de UNA solicitud SOLO si
# es su colaborador asignado. La autorización es por RECURSO y se resuelve en el backend en cada request contra la solicitud vigente
# (identidad de la sesión ↔ padrón de colaboradores, `repository.edit_permissions`): nunca por conocer la URL o el id, y se pierde al dejar de
# estar asignado. No otorga Operaciones: el listado, las altas y las demás acciones siguen exigiendo `_user` (guard de la vertical).
CONTEXTUAL_FIELDS = {service.STATUS, "new_observation", "observation_ticket"}
CONTEXTUAL_TRANSPORT = {"etag", "graph_token", "token_diagnostic"}


def _actor(request):
    """(usuario, contextual). Con Operaciones → (user, False). Sin Operaciones pero con admisión base al Hub → (user, True): solo habilita
    las rutas de UNA solicitud, que verifican la asignación. Sin admisión base → 403 (mismo criterio que el resto del Hub)."""
    try:
        return _user(request), False                                     # primero, SIEMPRE, el guard de la vertical
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
    user = auth_service.session_user(request)
    if not user or not auth_service.is_authorized(str(user.get("sub") or "")):
        raise HTTPException(403, "No autorizado")
    return user, True


def _is_assignee(token, item, user) -> bool:
    """Asignación acreditada sobre el registro VIGENTE (no el creador: la creación no habilita acceso sin Operaciones)."""
    return bool(repository.edit_permissions(token, item, user)[1])


CONTEXTUAL_DENIED = "No tenés acceso a esta solicitud: solo puede abrirla su colaborador asignado."


def _contextual_log(request, item_id):
    logging.getLogger("danwor.solicitudes.audit").info(
        "operation=contextual_access actor=%s item=%s outcome=forbidden_not_assigned", (auth_service.session_user(request) or {}).get("sub"), item_id)


def _contextual_denied(request, item_id):
    _contextual_log(request, item_id)
    raise HTTPException(403, CONTEXTUAL_DENIED)


@router.get(PATH, response_class=HTMLResponse, include_in_schema=False)
def solicitudes_page(request: Request):
    user = _user(request)
    if not user:
        return workspaces.platform_login_redirect(request)
    return templates.TemplateResponse(request=request, name="operations/solicitudes.html", context={
        "current_workspace": workspaces.OPERATIONS,
        "available_workspaces": workspaces.available_workspaces(user),
        "pack": DEFAULT_PACK, "user": user, "active_page": "solicitudes",
        "can_hub_metrics": hub_metrics_access.is_vertical_metrics_enabled("operations")
        and hub_metrics_access.can_access_hub_metrics(user),
    })


@router.post(PATH + "/data", response_class=HTMLResponse, include_in_schema=False)
async def solicitudes_data(request: Request, graph_token: str = Form("")):
    user = _user(request)
    if not user:
        raise HTTPException(401, "Sin sesión")
    form = await request.form()
    selected = {key: str(form.get(key, "")) for key in FILTERS}
    query = str(form.get("q", ""))
    error = ""
    auth_recovery = None
    rows = []
    if not graph_token:
        error = "No pudimos obtener tu token de Microsoft. Volvé a iniciar sesión."
        auth_recovery = _graph_auth_recovery(request)
    else:
        try:
            rows = await run_in_threadpool(solicitudes_snapshot.read, user.get("sub"), graph_token,
                                           refresh=form.get("refresh") == "1")
        except HTTPError as exc:
            error = {
                401: "La autorización de Microsoft venció. Volvé a iniciar sesión.",
                403: "Tu cuenta no tiene acceso a esta lista mediante Microsoft Graph.",
                429: "Microsoft Graph limitó temporalmente las consultas. Intentá nuevamente más tarde.",
            }.get(exc.code, "No se pudieron cargar las solicitudes desde SharePoint.")
        except (URLError, TimeoutError, ValueError, KeyError):
            error = "No se pudieron cargar todas las solicitudes desde SharePoint."
    options = {
        key: sorted({value for row in rows for value in service.values(row.get("fields", {}).get(key))})
        for key in FILTERS
    }
    sort = str(form.get("sort", ""))
    sort = sort if sort in service.SORT_COLUMNS else ""
    direction = "desc" if form.get("dir") == "desc" else "asc"
    matches = service.select_rows(rows, query, selected)
    classified, unknown_ids = service.classify_rows(matches)
    # Los KPIs resumen las solicitudes VIGENTES (filtros y búsqueda aplicados, antes de paginar). Sin lectura confirmada no se muestra un cero como resultado.
    kpis = None if error else service.kpi_counts(classified['vigentes'])
    kpi_labels = {key: label for key, label, _tone in service.KPIS}
    kpi = str(form.get("kpi", ""))
    kpi = kpi if kpi in kpi_labels and not error else ""
    if kpi:
        classified['vigentes'] = [row for row in classified['vigentes'] if service.kpi_match(row, kpi)]   # clic en un tile: Vigentes muestra el alcance de ese KPI
    groups = []
    for key, title in (('vigentes', 'Solicitudes Vigentes'), ('cerradas', 'Solicitudes Cerradas')):
        group_sort = str(form.get('sort_' + key, sort))
        group_sort = group_sort if group_sort in service.SORT_COLUMNS else ''
        group_dir = 'desc' if form.get('dir_' + key, direction) == 'desc' else 'asc'
        ordered = service.sort_rows(classified[key], group_sort, group_dir)
        pager = pagination.paginate(ordered, page=form.get('page_' + key, form.get('page') if key == 'vigentes' else None), sizes=(50,), default_size=50)
        groups.append({'key': key, 'title': title, 'rows': pager['items'], 'pager': pager,
                       'count': len(ordered), 'sort': group_sort, 'direction': group_dir})
    pager = groups[0]['pager']
    from webapp.services import solicitudes_valoracion as valoracion
    closed_ratings = valoracion.ratings(row['id'] for row in groups[1]['rows'])   # indicador compacto de feedback en Cerradas (página visible)
    return templates.TemplateResponse(request=request, name="partials/solicitudes_panel.html", context={
        "closed_ratings": closed_ratings,
        "rows": pager["items"], "pager": pager, "groups": groups, "unknown_ids": unknown_ids, "kpis": kpis, "kpi_defs": service.KPIS, "kpi": kpi, "kpi_label": kpi_labels.get(kpi, ""),
        "count": len(matches), "source_count": len(rows), "error": error, "auth_recovery": auth_recovery, "query": query,
        "selection_scope": hashlib.sha256((str(user.get('sub', '')) + ':operaciones:' + repository.LIST_ID).encode()).hexdigest(),
        "universe_ids": [str(row['id']) for row in rows],
        "can_request_feedback": access.is_owner_user(user),            # «Solicitar feedback»: solo APP_OWNER (el backend lo re-valida)
        "selected": selected, "filters": FILTERS, "options": options,
        "columns": service.SORT_COLUMNS, "sort": sort, "direction": direction,
        "display_date": service.display_date, "created_date": service.created_date, "planned": service.PLANNED,
        "status": service.STATUS, "funnel": service.FUNNEL,
        "assignees": service.ASSIGNEES, "values": service.values, "project_label": service.row_project_label,
    })


def _etag(item):
    return item.get("eTag") or item.get("@odata.etag") or ""


@router.get(PATH + "/nueva", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_new(request: Request):
    response = solicitudes_page(request)
    if hasattr(response, "context"):
        response.context["is_new"] = True
        return templates.TemplateResponse(request=request, name="operations/solicitudes.html", context=response.context)
    return response


@router.post(PATH + "/nueva/datos", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_new_data(request: Request, graph_token: str = Form("")):
    user = _user(request)
    if not user or not user.get("sub"):
        raise HTTPException(401)
    if not graph_token:
        return _edit_panel(request, "", error="No pudimos obtener tu token de Microsoft.", auth_recovery=_graph_auth_recovery(request))
    try:
        columns = repository.read_creation_columns(graph_token)
        options = repository.lookup_options(graph_token, columns=columns)
        if "Pendiente" not in options[service.STATUS]:
            raise service.StatusCatalogError("El catálogo de Arquitectura debe incluir Pendiente para crear solicitudes.")
        ticket = creation.issue(user["sub"])
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        return _edit_panel(request, "", error=_edit_error(exc))
    values = service.form_values({service.STATUS: "Pendiente" if "Pendiente" in options[service.STATUS] else ""})
    title_column = next((column for column in columns if column["name"] == "Title"), {})
    return templates.TemplateResponse(request=request, name="partials/solicitudes_edit.html", context={
        "is_new": True, "submission_id": ticket, "values": values, "current": values,
        "fields": service, "original_fields": {}, "options": options,
        "status_choices": options[service.STATUS], "project_display": "", "title_max_length": title_column.get("text", {}).get("maxLength"),
    })


@router.post(PATH + "/{item_id}/reclasificar", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_reclassify_prepare(request: Request, item_id: str, graph_token: str = Form(""), count: str = Form("2")):
    """«Otras acciones → Reclasificar»: reorganiza la pantalla en contenedores colapsables — «Solicitud Original» (el formulario de edición) +
    «Reclasificación #k» (el formulario de alta, con una fotografía del contenido funcional de la original SIN su fecha planificada), todos en
    modo `reclass_scope`: sin botoneras propias. NO escribe nada: la operación se confirma UNA vez con «Reclasificar»
    (`POST /reclasificar/confirmar`). Si hay una operación INCOMPLETA sobre esta solicitud, se retoma (nunca se descarta).
    Autorización del servidor: el criterio de edición de Arquitectura sobre la solicitud base."""
    from webapp.services import solicitudes_reclassification as reclassification

    user = _user(request)
    if not user or not user.get("sub"):
        raise HTTPException(401)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    pending = reclassification.pending_for(item_id)
    if pending and pending["actor"].get("sub") != user["sub"]:
        return _edit_panel(request, item_id, error=(f"Hay una reclasificación incompleta de esta solicitud iniciada por "
                                                    f"{pending['actor'].get('name') or pending['actor'].get('email')}: solo esa persona puede completarla."))
    try:
        total = int(pending["count"]) if pending else int(count)
    except ValueError:
        total = 0
    if not reclassification.MIN_RESULTING <= total <= reclassification.MAX_RESULTING:
        return _edit_panel(request, item_id, error=(f"Indicá entre {reclassification.MIN_RESULTING} y {reclassification.MAX_RESULTING} "
                                                    "solicitudes resultantes, contando la original."))
    if not graph_token:
        return _edit_panel(request, item_id, error="No pudimos obtener tu token de Microsoft.", auth_recovery=_graph_auth_recovery(request))
    try:
        item = repository.read_item(graph_token, item_id)
        permissions = repository.edit_permissions(graph_token, item, user)
        if not permissions[1]:
            raise HTTPException(403, "Reclasificar requiere la autorización de Arquitectura sobre la solicitud.")
        columns = repository.read_creation_columns(graph_token)
        options = repository.lookup_options(graph_token)
        if "Pendiente" not in options[service.STATUS]:
            raise service.StatusCatalogError("El catálogo de Arquitectura debe incluir Pendiente para crear solicitudes.")
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        return _edit_panel(request, item_id, error=_edit_error(exc))
    current = reclassification.values_of(item["fields"])
    if pending:                                         # se retoma con lo registrado: base y valores de la operación, mismo identificador
        token = reclassification.issue_token(base_id=item_id, actor=user["sub"], etag=pending["base"].get("etag") or "",
                                             values=pending["base"]["values"], count=total, op_id=pending["op_id"])
    else:
        token = reclassification.issue_token(base_id=item_id, actor=user["sub"], etag=_etag(item), values=current, count=total)
    title_max = next((c for c in columns if c["name"] == "Title"), {}).get("text", {}).get("maxLength")
    template, original = _edit_context(request, item_id, item=item, options=options, permissions=permissions)
    original_values = {**original["values"], "Title": current["Title"], **((pending or {}).get("original", {}).get("values") or {})}
    original.update(refresh_hero=False, title_editable=True, title_max_length=title_max, reclass_scope="orig", values=original_values,
                    current=original_values, can_add_clarification=False, can_correct_description=False)
    render = lambda name, ctx: templates.get_template(name).render(request=request, **ctx)
    containers = [{"title": f"Solicitud Original · #{item_id}", "key": "orig",
                   "state": ((pending or {}).get("original") or {}).get("state"), "html": render(template, original)}]
    # Fotografía funcional de la original: solo los campos del alta, SIN la fecha planificada (nace «Solicitado» y «Pendiente», sin
    # actividad comprometida); nunca historial, observaciones ni evaluaciones del Funnel.
    snapshot = {**service.form_values(item["fields"]), "Title": current["Title"], service.PLANNED: "", service.ASSIGNEES: []}
    for k in range(1, total):                                                  # N resultantes = original + N−1 nuevas
        step = ((pending or {}).get("items") or {}).get(f"r{k}") or {}
        values = {**snapshot, **(step.get("values") or {}), service.STATUS: "Pendiente"}
        containers.append({"title": f"Reclasificación #{k}", "key": f"r{k}", "state": step.get("state"), "new_id": step.get("new_id"),
                           "html": render("partials/solicitudes_edit.html", {
            "is_new": True, "values": values, "current": values, "fields": service, "original_fields": {}, "options": options,
            "status_choices": options[service.STATUS], "project_display": service.project_label(item["fields"], options.get(service.PROJECT)),
            "title_max_length": title_max, "form_scope": f"-r{k}", "reclassify_base": item_id, "reclass_scope": f"r{k}",
            "can_edit_architecture": True,                                         # validada arriba sobre la base
        })})
    return templates.TemplateResponse(request=request, name="partials/solicitudes_reclassification.html", context={
        "item_id": item_id, "containers": containers, "reclass_token": token, "operation": pending})


@router.post(PATH + "/{item_id}/reclasificar/confirmar", response_class=HTMLResponse, include_in_schema=False)
async def solicitudes_reclassify_confirm(request: Request, item_id: str, graph_token: str = Form("")):
    """Confirmación GLOBAL de la reclasificación (operación coordinada, `solicitudes_reclassification.run`): valida todos los contenedores
    sin escribir; recién entonces registra la operación, crea las nuevas, actualiza la original con control de versión y su movimiento
    firmado, y emite un único correo consolidado. Completa → el cliente vuelve al landing. Parcial → estado por contenedor y reintento
    idempotente (también tras recargar o reiniciar)."""
    import json
    from webapp import same_origin_guard
    from webapp.services import solicitudes_reclassification as reclassification

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not user.get("sub") or not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    form = await request.form()
    result = lambda status, message, **extra: _reclassify_result(request, item_id, status, message, **extra)
    try:
        decoded = reclassification.read_token(str(form.get("reclass_token") or ""), base_id=item_id, actor=user["sub"])
        submission = reclassification.parse_submission(form, decoded["count"])
    except ValueError as exc:
        return result("invalid", str(exc))
    if not graph_token:
        return result("invalid", "Autorizá la escritura con Microsoft y volvé a confirmar. No se escribió nada.")
    origin = request.headers.get("origin") or f"{request.url.scheme}://{request.url.netloc}"

    def requester_of(item):
        creator = {"email": repository.creator_email(graph_token, item),
                   "name": str(((item.get("createdBy") or {}).get("user") or {}).get("displayName") or "")}
        return reclassification.original_requester(item_id, creator)

    try:
        reconcile = {scope for scope in form.getlist("reconcile") if scope in reclassification.scopes(decoded["count"])[1:]}
        outcome = await run_in_threadpool(lambda: reclassification.run(token=graph_token, user=user, decoded=decoded, submission=submission,
                                                                       requester_of=requester_of, origin=origin, reconcile=reconcile))
    except PermissionError as exc:
        return result("invalid", str(exc))
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        operation = reclassification.load_operation(decoded["op"])
        return result("partial" if operation else "invalid", _edit_error(exc), operation=operation)
    operation = outcome.get("op")
    if outcome["status"] == "completed":
        await run_in_threadpool(solicitudes_snapshot.invalidate, user["sub"])
        response = result("completed", "Reclasificación confirmada en SharePoint.", operation=operation)
        response.headers["HX-Trigger"] = json.dumps({"solicitudes-reclass-done": {"url": PATH}})
        return response
    token = None
    if outcome.get("conflicts") and not operation:      # antes de escribir: la próxima confirmación parte de lo vigente (aviso explícito)
        values = {**decoded["values"], **{k: reclassification.values_of(outcome["item"]["fields"]).get(k) for k in outcome["conflicts"]}}
        token = reclassification.issue_token(base_id=item_id, actor=user["sub"], etag=_etag(outcome["item"]), values=values,
                                             count=decoded["count"], op_id=decoded["op"])
    response = result("partial" if operation and outcome["status"] == "invalid" else outcome["status"],
                      outcome.get("message") or "", operation=operation, errors=outcome.get("errors") or {}, reclass_token=token)
    response.headers["HX-Trigger"] = json.dumps({"solicitudes-reclass-state": {
        "errors": outcome.get("errors") or {},
        "steps": _reclass_steps(operation)}})
    return response


def _reclass_steps(operation):
    if not operation:
        return {}
    steps = {"orig": {"state": (operation.get("original") or {}).get("state"), "error": (operation.get("original") or {}).get("error") or ""}}
    for scope, step in (operation.get("items") or {}).items():
        steps[scope] = {"state": step.get("state"), "id": step.get("new_id") or "", "error": step.get("error") or ""}
    return steps


def _reclassify_result(request, item_id, status, message, **context):
    return templates.TemplateResponse(request=request, name="partials/solicitudes_reclassification_result.html", context={
        "item_id": item_id, "status": status, "message": message, "steps": _reclass_steps(context.get("operation")), **context})


@router.post(PATH + "/nueva", response_class=HTMLResponse, include_in_schema=False)
async def solicitudes_create(request: Request, graph_token: str = Form("")):
    from webapp import same_origin_guard

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not user.get("sub") or not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403)
    form = await request.form()
    allowed = set(creation.CREATE_FIELDS) | {"graph_token", "token_diagnostic", "submission_id"}
    if set(form) - allowed or any(len(form.getlist(key)) != 1 for key in form if key != service.ASSIGNEES):
        return _creation_feedback(request, "invalid", "El formulario contiene campos no permitidos. Revisá el borrador.")
    if not graph_token:
        return _creation_feedback(request, "auth", "Autorizá la escritura con Microsoft y después volvé a crear la solicitud. Tu borrador se conserva.")
    submitted = {key: str(form[key]) for key in creation.CREATE_FIELDS if key in form and key != service.ASSIGNEES}
    for key in service.NARRATIVE_FIELDS:
        if key in submitted:
            submitted[key] = service.normalize_narrative(submitted[key])
    try:
        origin = request.headers.get("origin") or f"{request.url.scheme}://{request.url.netloc}"   # ya validado por same_origin_guard (solo para el enlace del aviso)
        item_id = await run_in_threadpool(lambda: creation.create(user["sub"], str(form.get("submission_id", "")), graph_token, submitted,
                                                                  origin=origin))
    except creation.UncertainCreation:
        return _creation_feedback(request, "uncertain", "No pudimos confirmar el resultado. Revisá el listado antes de iniciar otra alta. Este envío no se repetirá para evitar duplicados.")
    except creation.SubmissionError as exc:
        return _creation_feedback(request, "review", str(exc))
    except ValueError as exc:
        return _creation_feedback(request, "invalid", str(exc))
    except (HTTPError, URLError, TimeoutError, KeyError) as exc:
        return _creation_feedback(request, "auth" if getattr(exc, "code", None) == 401 else "error", _edit_error(exc))
    import json
    response = _creation_feedback(request, "saved", "Solicitud creada y confirmada en SharePoint.")
    response.headers["HX-Trigger-After-Swap"] = json.dumps({"solicitudes-created": {"url": f"{PATH}/{item_id}/editar"}})
    return response


def _creation_feedback(request, state, message, **extra):
    return templates.TemplateResponse(request=request, name="partials/solicitudes_create_feedback.html", context={
        "state": state, "message": message, **extra,
    })


@router.get(PATH + "/{item_id}/editar", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_edit(request: Request, item_id: str):
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    user, contextual = _actor(request)
    if not user:
        return workspaces.platform_login_redirect(request)
    if contextual:                                                       # el shell no trae datos: la asignación se verifica en `/detalle`
        return templates.TemplateResponse(request=request, name="operations/solicitudes.html", context={
            # Misma identidad de Operaciones, pero el inicio de la marca es la propia solicitud: ningún enlace termina en un 403.
            "current_workspace": dataclasses.replace(workspaces.OPERATIONS, home_url=f"{PATH}/{item_id}/editar"),
            "available_workspaces": workspaces.available_workspaces(user),
            "pack": DEFAULT_PACK, "user": user, "active_page": "solicitudes", "item_id": item_id, "contextual_item": item_id,
            "display_only": False, "can_hub_metrics": False,
        })
    response = solicitudes_page(request)
    if hasattr(response, "context"):
        response.context["item_id"] = item_id
        response.context["display_only"] = request.query_params.get("mode") == "display"
        return templates.TemplateResponse(request=request, name="operations/solicitudes.html", context=response.context)
    return response


def _detail_context(item):
    if not item:
        return {}
    fields = item["fields"]
    return {
        "detail_loaded": True,
        "refresh_hero": True,
        "detail_title": (fields.get("Title") or "").strip(),
        "detail_badges": (
            ("Status funnel", fields.get(service.FUNNEL)),
            ("Status Arquitectura", fields.get(service.STATUS)),
            ("Prioridad", fields.get("Prioridad")),
        ),
    }


def _graph_auth_recovery(request):
    """Reintento del cargador que llegó SIN token delegado (partials/graph_auth_recovery.html): EL MISMO request (ruta + query, p. ej.
    `?mode=display`) sobre el mismo target, para que tras «Autorizar con Microsoft» se recupere la misma solicitud sin cambiar de URL."""
    query = request.url.query
    return {"post_url": request.url.path + ("?" + query if query else ""), "target": "#solicitudes-panel"}


def _edit_panel(request, item_id, **kwargs):
    template, context = _edit_context(request, item_id, **kwargs)
    return templates.TemplateResponse(request=request, name=template, context=context)


def _reclass_pending(item_id):
    """Operación de reclasificación INCOMPLETA sobre la solicitud (ya escribió): se ofrece retomarla, nunca se descarta."""
    from webapp.services import solicitudes_reclassification as reclassification
    try:
        return reclassification.pending_for(item_id)
    except ValueError:
        return None


def _service_rating(item_id):
    from webapp.services import solicitudes_valoracion as valoracion
    try:
        return valoracion.display(valoracion.rating(item_id))
    except ValueError:
        return None


def _feedback_pending(item):
    """«Solicitar feedback» elegible: finalizada, atendida por Arquitectura y sin valoración (misma regla que el lote)."""
    from webapp.services import solicitudes_valoracion as valoracion
    return valoracion.attended(item.get("fields")) and not _service_rating(str(item.get("id") or ""))


def _reclassify_max():
    from webapp.services import solicitudes_reclassification as reclassification
    return reclassification.MAX_RESULTING


def _edit_context(request, item_id, *, item=None, options=None, error="", auth_recovery=None, permissions=(False, False), declined_available=False,
                  contextual=False):
    """(plantilla, contexto) del panel de una solicitud existente: lo usan el detalle y el contenedor «Solicitud Original» de Reclasificar.
    `contextual`: colaborador asignado SIN Operaciones → consulta en solo lectura + formulario acotado de avance (Status, Fecha de inicio real
    y observación firmada); sin corrección/aclaración de la Descripción ni acciones de Arquitectura."""
    values = service.form_values(item["fields"]) if item else {}
    user = auth_service.session_user(request) or {}                      # identidad (la autorización ya la resolvió la ruta)
    # Contextual (colaborador asignado sin Operaciones): LA MISMA pantalla de edición, con `can_edit_architecture=False` para que las acciones
    # privilegiadas y sus diálogos (rechazar/derivar/reclasificar/eliminar) queden ocultos por el gate existente; la plantilla reactiva SOLO los
    # 2 campos permitidos (Status Arquitectura y Nueva observación) vía el flag `contextual`. No es una vista nueva ni una variante.
    can_edit, can_edit_architecture = (False, False) if contextual else permissions
    display_mode = request.query_params.get("mode") == "display"
    template = "partials/solicitudes_edit.html" if contextual else (
        "partials/solicitudes_display.html" if display_mode or (item and not can_edit) else "partials/solicitudes_edit.html")
    # Descripción evolutiva: `direct` = no tomada (corrección por reemplazo, también para cualquier usuario de Operaciones);
    # `append` = tomada y vigente (texto consolidado en solo lectura + aclaraciones firmadas); `closed` = solo lectura.
    description_mode = journal.description_mode(item["fields"], item_id) if item else "direct"
    consolidated, clarifications = journal.description_view(item["fields"].get(service.DESCRIPTION), item_id) if item else ("", [])
    can_correct_description = bool(item) and not contextual and not can_edit and not display_mode and description_mode == "direct"
    can_add_clarification = bool(item) and not contextual and not display_mode and description_mode == "append"
    return template, {
        "item_id": item_id, "values": values, "current": values,
        "can_edit_architecture": can_edit_architecture, "can_correct_description": can_correct_description,
        # «Funnel» en el hero: EXACTAMENTE la condición del textarea «Nueva observación de Arquitectura» (formulario de edición, no alta).
        "funnel_action": bool(item) and template == "partials/solicitudes_edit.html" and can_edit_architecture,
        "declined_available": declined_available, "reclassify_max": _reclassify_max(),
        # Remediación administrativa del APP_OWNER: Rechazar / Derivar a Operaciones disponibles en cualquier estado (el backend lo re-valida).
        "owner_rejection": bool(item) and not contextual and can_edit_architecture and access.is_owner_user(user),
        "request_closed": bool(item) and admission.is_closed(item["fields"]),
        "service_rating": _service_rating(item_id) if item else None,
        "can_request_feedback": bool(item) and not contextual and access.is_owner_user(user) and _feedback_pending(item),
        "reclass_pending": _reclass_pending(item_id) if item and can_edit_architecture else None,
        "description_mode": description_mode, "can_add_clarification": can_add_clarification,
        "description_consolidated": consolidated, "description_clarifications": clarifications,
        "clarification_ticket": journal.issue(item_id, user.get("sub")) if can_add_clarification else "",
        "options": options or {}, "error": error, "auth_recovery": auth_recovery,
        "project_display": service.project_label(item["fields"], (options or {}).get(service.PROJECT)) if item else "",
        "etag": _etag(item) if item else "", "funnel": item["fields"].get(service.FUNNEL) if item else "",
        "status_choices": (options or {}).get(service.STATUS, []),
        "observation_ticket": journal.issue(item_id, user.get("sub")) if item else "",
        "history_rows": journal.history(item["fields"].get(service.COMMENTS), item_id, item["fields"].get(service.DESCRIPTION)) if item else [],
        "fields": service, "original_fields": item["fields"] if item else {}, **_detail_context(item),
        "contextual": contextual,
    }


def _feedback(request, item_id, state, message, **context):
    # HTMX swaps only the status region. Validation and remote failures must
    # leave the form controls, dirty state and original ETag intact.
    return templates.TemplateResponse(request=request, name="partials/solicitudes_feedback.html", context={
        "item_id": item_id, "state": state, "message": message,
        "is_list": request.headers.get("HX-Target") == "solicitudes-list-result", **context,
    })


def _edit_error(exc):
    if isinstance(exc, service.StatusCatalogError):
        return str(exc)
    return {
        400: "SharePoint rechazó los valores enviados. Revisá los campos; tu borrador se conserva.",
        401: "La autorización de Microsoft venció. Volvé a iniciar sesión.",
        403: "Microsoft Graph denegó la operación para tu cuenta.",
        404: "La solicitud ya no está disponible.",
        429: "Microsoft Graph limitó temporalmente las consultas. Intentá más tarde.",
    }.get(getattr(exc, "code", None), "No se pudieron consultar los datos de SharePoint.")


@router.post(PATH + "/{item_id}/detalle", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_detail(request: Request, item_id: str, graph_token: str = Form("")):
    user, contextual = _actor(request)
    if not user:
        raise HTTPException(401)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    if not graph_token:
        return _edit_panel(request, item_id, contextual=contextual, error="No pudimos obtener tu token de Microsoft.", auth_recovery=_graph_auth_recovery(request))
    try:
        item = repository.read_item(graph_token, item_id)
        permissions = repository.edit_permissions(graph_token, item, user)
        if contextual and not permissions[1]:                            # panel sin datos de la solicitud (htmx no muestra un 403)
            _contextual_log(request, item_id)
            return _edit_panel(request, item_id, contextual=contextual, error=CONTEXTUAL_DENIED)
        options = repository.lookup_options(graph_token)
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        return _edit_panel(request, item_id, contextual=contextual, error=_edit_error(exc))
    return _edit_panel(request, item_id, item=item, options=options, permissions=permissions, contextual=contextual,
                       declined_available=admission.DECLINED in (options.get(repository.FUNNEL_CHOICES) or []))


FUNNEL_CONTEXT, FUNNEL_TREE = "operaciones", "funnel_arquitectura_innovacion"


def _record_funnel(request, run):
    """Manejador de finalización del motor para el contexto «operaciones»: registra la evaluación completada en el historial de SU solicitud
    (idempotente, snapshot del recorrido). Nunca asigna, cambia estados, deriva ni notifica."""
    from webapp.services import solicitudes_funnel as funnel

    user = auth_service.session_user(request) or {}
    item_id = str((run.subject or {}).get("item_id") or "")
    if not item_id or not user:
        return False
    return funnel.record(run, item_id=item_id, actor=user)


def _register_funnel():
    from webapp.services import wizard_service
    wizard_service.on_completion(FUNNEL_CONTEXT, _record_funnel)


_register_funnel()


@router.post(PATH + "/{item_id}/funnel", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_funnel(request: Request, item_id: str, graph_token: str = Form("")):
    """«Funnel»: el árbol de decisión del Funnel de Arquitectura e Innovación con el MOTOR ÚNICO de árboles del Hub (`wizard_service`,
    `partials/wizard.html`, rutas `/wizards/*`). Misma autorización que la observación de Arquitectura (del servidor, por ítem). Solo
    asiste la decisión: no cambia responsable ni estado, no notifica y no registra nada (run de contexto «operaciones», sin case_library)."""
    from webapp.copilot_runtime import store
    from webapp.services import wizard_service

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    context = {"item_id": item_id, "run": None, "error": ""}
    if not graph_token:
        context["error"] = "No pudimos obtener tu token de Microsoft para verificar tu acceso a la solicitud."
    else:
        try:
            item = repository.read_item(graph_token, item_id)
            _, architecture = repository.edit_permissions(graph_token, item, user)
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
            context["error"] = _edit_error(exc)
        else:
            if not architecture:
                raise HTTPException(403)
            tree = wizard_service.hub_tree(FUNNEL_CONTEXT, FUNNEL_TREE)
            if tree is None:
                raise HTTPException(404)
            run = store.start(tree, context=FUNNEL_CONTEXT, subject={"item_id": item_id},   # composición del renderer compartido
                              presentation={"eyebrow": "Funnel Operativo", "title": "Arquitectura e Innovación", "close_event": "dw-funnel-close"})
            context.update(run=run, node=run.node, leaf=run.leaf)
    return templates.TemplateResponse(request=request, name="partials/solicitudes_funnel.html", context=context)


@router.post(PATH + "/{item_id}/asignaciones", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_assignments(request: Request, item_id: str, graph_token: str = Form("")):
    """«Asignaciones»: carga RELATIVA de demandas de Arquitectura por colaborador, para asistir la decisión de asignación (nunca asigna).
    Misma autorización que el Funnel (criterio de edición de Arquitectura, del servidor, por ítem). Datos ya existentes: la instantánea del
    landing (`solicitudes_snapshot`, que relee la lista si no hay caché, expiró o el token está por vencer) y el padrón del selector
    (`lookup_options` de «Colaborador asignado»). Solo lectura: no persiste nada ni escribe en SharePoint."""
    from datetime import datetime
    from webapp.services.busqueda_repository import BUSINESS_TZ

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    context = {"item_id": item_id, "load": None, "error": ""}
    if not graph_token:
        context["error"] = "No pudimos obtener tu token de Microsoft para verificar tu acceso a la solicitud."
    else:
        try:
            item = repository.read_item(graph_token, item_id)
            _, architecture = repository.edit_permissions(graph_token, item, user)
            if not architecture:
                raise HTTPException(403)
            today = datetime.now(BUSINESS_TZ).date()
            with ThreadPoolExecutor(max_workers=3) as pool:                  # lecturas independientes en paralelo
                sources = pool.submit(_roster_sources, graph_token, _roster_cache_scope(request), today, user.get("sub"))
                roster_f = pool.submit(repository.lookup_options, graph_token, (service.ASSIGNEES,))
                rows = solicitudes_snapshot.read(user.get("sub"), graph_token)
                roster = roster_f.result().get(service.ASSIGNEES, {})
                padron_ids, availability, estados, staffing = sources.result()
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
            context["error"] = _edit_error(exc)
        else:
            from webapp.services.timenotes_service import is_non_collaborator
            kept, excluded = service.depurate_roster(roster, padron_ids=padron_ids, availability=availability, estados=estados,
                                                     non_collaborator=is_non_collaborator)
            context["load"] = service.assignment_load(rows, kept, current_id=item_id, current_fields=item.get("fields") or {},
                                                      today=today.isoformat(), staffing=staffing,
                                                      availability=availability)
            context["excluded"] = sorted(((roster.get(pid) or pid, reason) for pid, reason in excluded.items()),
                                         key=lambda e: (e[1], str(e[0]).casefold()))
            context["partial_sources"] = [label for label, src in (("Colaboradores", padron_ids), ("Disponibilidad", availability),
                                                                   ("Asignaciones de Staffing", estados)) if src is None]
    return templates.TemplateResponse(request=request, name="partials/solicitudes_assignments.html", context=context)


def _roster_cache_scope(request: Request):
    # MISMA identidad estable de sesión que Asignaciones/Carga de Horas usan para su caché de dimensiones (nunca el token).
    user = auth_service.session_user(request) or {}
    return str(user.get("username") or user.get("email") or user.get("sub") or "") or None


def _staffing_bundle(actor, token, cache_scope):
    """(filas operativas de Staffing, proyecto → (cliente id, cliente)) con la MISMA lectura que Operaciones → Asignaciones / Carga de Horas
    (`StaffingService.get_overview`, sin Inactivo), en la instantánea corta de la edición (`solicitudes_snapshot.cached`): el warning de
    superposición y el panel Asignaciones comparten una sola lectura. None = Staffing no disponible (nunca se concluye nada)."""
    def load():
        try:
            from webapp.services.staffing_service import StaffingService
            staffing = StaffingService()
            rows = list(staffing.get_overview(token, cache_scope=cache_scope))
            return rows, dict(getattr(staffing, "last_project_clients", {}) or {})
        except Exception:                                                  # noqa: BLE001 — fuente no disponible: se informa como None
            return None
    return solicitudes_snapshot.cached(actor, token, "staffing", load)


def _roster_sources(token, cache_scope, today, actor=None):
    """(email→id de Colaboradores, id→disponibilidad, id→estados de asignación de la semana en curso, id→filas de Staffing), con las MISMAS
    lecturas de Carga de Horas. Las filas de Staffing son las MISMAS ya leídas para los estados (sin consulta ni caché adicional) y alimentan
    la ocupación de referencia. Cada fuente no disponible vuelve None (no excluye por esa regla). Solo lectura."""
    from datetime import timedelta
    from webapp.services import timenotes_service as tn
    padron, padron_ids = tn._resolve_padron(token, None)
    availability = tn._load_availability(token, cache_scope=cache_scope)
    monday = today - timedelta(days=today.weekday())
    bundle = _staffing_bundle(actor, token, cache_scope)                 # misma lectura que `_load_assignments` (operational)
    rows = bundle[0] if bundle is not None else None
    estados = tn.estados_por_consultor(rows, monday, monday + timedelta(days=4)) if rows is not None else None
    staffing = None
    if rows is not None:
        staffing = {}
        for r in rows:
            if getattr(r, "consultant_id", None):
                staffing.setdefault(str(r.consultant_id), []).append(r)
    return (padron_ids if padron else None), availability, estados, staffing


@router.post(PATH + "/{item_id}/superposicion", include_in_schema=False)
def solicitudes_staffing_overlap(request: Request, item_id: str, graph_token: str = Form("")):
    """Datos del warning «Posible redundancia con un servicio activo», pedidos por la edición DESPUÉS de renderizarse (mismo patrón diferido
    que las ausencias de Operaciones → Asignaciones): nunca está en el camino crítico de la edición. Misma autorización que el Funnel y el
    panel Asignaciones. Solo lectura; cualquier falla responde `state != ok` y la edición sigue igual (sin warning ni conclusiones)."""
    from datetime import datetime
    from fastapi.responses import JSONResponse
    from webapp.services.busqueda_repository import BUSINESS_TZ

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not item_id.isascii() or not item_id.isdecimal() or not graph_token:
        return JSONResponse({"state": "unavailable"})
    try:
        item = repository.read_item(graph_token, item_id)
        if not repository.edit_permissions(graph_token, item, user)[1]:
            return JSONResponse({"state": "forbidden"}, status_code=403)
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError):
        return JSONResponse({"state": "unavailable"})
    bundle = _staffing_bundle(user.get("sub"), graph_token, _roster_cache_scope(request))
    if bundle is None:
        return JSONResponse({"state": "unavailable"})
    rows, project_clients = bundle
    return JSONResponse({"state": "ok", **service.staffing_overlap_index(rows, project_clients, datetime.now(BUSINESS_TZ).date().isoformat())})


@router.post(PATH + "/{item_id}/historial", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_history(request: Request, item_id: str, graph_token: str = Form("")):
    user, contextual = _actor(request)
    if not user:
        raise HTTPException(401)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    if contextual:                                                       # sin token no se puede acreditar la asignación: nada se muestra
        try:
            if not graph_token or not _is_assignee(graph_token, repository.read_item(graph_token, item_id), user):
                _contextual_denied(request, item_id)
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError):
            _contextual_denied(request, item_id)
    return _history_response(request, item_id, graph_token)


def _history_response(request, item_id, graph_token):
    """Historial único de la solicitud: observaciones firmadas, apertura y movimientos de SharePoint + evaluaciones del Funnel (registros
    del Hub, independientes de que SharePoint responda)."""
    from webapp.services import solicitudes_funnel as funnel

    rows, coverage, failure = [], journal.coverage_summary(()), None
    if not graph_token:
        failure = ("auth", True, "No se obtuvo la autorización de Microsoft para consultar las versiones. Reintentá sin volver a guardar.")
    else:
        item = None
        try:
            item = repository.read_item(graph_token, item_id)
            rows = journal.history(item['fields'].get(service.COMMENTS), item_id, item['fields'].get(service.DESCRIPTION))   # las observaciones se conservan aunque fallen las versiones
            rows = journal.with_opening(rows, item, item_id)                       # la apertura es metadata del ítem: no depende de las versiones
            result = repository.read_item_versions(graph_token, item_id)
            rows, coverage = journal.version_history_coverage(item['fields'].get(service.COMMENTS), item_id, result['versions'],
                                                              description=item['fields'].get(service.DESCRIPTION),
                                                              issues=result.get('issues') or (('version_read_error',) if result.get('partial') else ()),
                                                              current_modified=item.get('lastModifiedDateTime'))
            rows = journal.with_opening(rows, item, item_id, result['versions'])   # contrastada con la versión 1.0 cuando se conserva
            if journal.opening_issues(rows):                                       # una discrepancia se declara (causa en la fila), nunca se oculta
                coverage = journal.coverage_summary(set(coverage['codes']) | journal.opening_issues(rows))
        except HTTPError as exc:
            failure = ({401: ("auth", True, "La autorización de Microsoft venció antes de leer las versiones. Las observaciones disponibles se conservan: reintentá la consulta."),
                        403: ("access", False, "Tu cuenta no tiene acceso a las versiones de esta solicitud en SharePoint. Las observaciones disponibles se conservan.")}
                       .get(exc.code, ("read", True, "SharePoint no respondió al leer las versiones. Las observaciones disponibles se conservan: reintentá la consulta; no vuelvas a guardar.")))
        except (URLError, TimeoutError):
            failure = ("read", True, "No se pudo conectar con SharePoint para leer las versiones. Las observaciones disponibles se conservan: reintentá la consulta; no vuelvas a guardar.")
        except (ValueError, KeyError):
            failure = ("read", True, "No se pudieron verificar los movimientos operativos en SharePoint. Las observaciones disponibles se conservan. Reintentá la consulta; no vuelvas a guardar.")
    # Diagnóstico sin datos: solo los códigos de cobertura (nunca contenido, actores ni tokens).
    logging.getLogger("danwor.solicitudes.history").info("solicitudes.history coverage=%s failure=%s",
                                                         ",".join(coverage["codes"]) or "complete", failure[0] if failure else "none")
    from webapp.services import solicitudes_reclassification as reclassification
    provenance_rows = reclassification.history_rows(item_id)
    replaced = {r["id"] for r in provenance_rows}                              # «Reclasificación» reemplaza a la «Apertura» del creador técnico
    from webapp.services import solicitudes_update_requests as update_requests
    from webapp.services import solicitudes_valoracion as valoracion
    rows = journal.merge_rows([r for r in rows if r.get("id") not in replaced],
                              funnel.history_rows(item_id) + provenance_rows + update_requests.history_rows(item_id) + valoracion.history_rows(item_id))
    return templates.TemplateResponse(request=request, name="partials/solicitudes_history.html", context={
        'item_id': item_id, 'history_rows': rows, 'history_loaded': True, 'history_coverage': coverage,
        'history_failure': {"kind": failure[0], "retryable": failure[1], "message": failure[2]} if failure else None,
    })


@router.post(PATH + "/{item_id}/funnel/{evaluation_id}/eliminar", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_funnel_discard(request: Request, item_id: str, evaluation_id: str, graph_token: str = Form("")):
    """Descarta UNA simulación del Funnel (registro del Hub). Autorización del servidor: el mismo criterio de edición de Arquitectura.
    Nunca alcanza movimientos verificables de SharePoint. Responde 204 SIN reconstruir el historial (que volvería a consultar el ítem y sus
    versiones en SharePoint): la página ya retiró la fila de forma optimista (`data-dw-optimistic-remove`, app.js) y la restaura si falla."""
    from webapp import same_origin_guard
    from webapp.services import solicitudes_funnel as funnel

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    if not graph_token:
        raise HTTPException(401)
    try:
        item = repository.read_item(graph_token, item_id)
        _, architecture = repository.edit_permissions(graph_token, item, user)
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        raise HTTPException(502, _edit_error(exc)) from exc
    if not architecture:
        raise HTTPException(403)
    try:
        if funnel.discard(item_id, evaluation_id, user) is None:            # «already» (otra pestaña/usuario ya la descartó) también es éxito
            raise HTTPException(404)
    except ValueError as exc:
        raise HTTPException(404) from exc
    return Response(status_code=204)


@router.post(PATH + "/{item_id}/guardar", response_class=HTMLResponse, include_in_schema=False)
async def solicitudes_save(request: Request, item_id: str, graph_token: str = Form("")):
    import logging
    from uuid import uuid4

    from webapp import same_origin_guard

    user, contextual = _actor(request)
    if not user:
        raise HTTPException(401)
    if not same_origin_guard.is_same_origin_write(request) or not user.get("sub"):
        raise HTTPException(403)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    form = await request.form()
    if contextual and set(form) - CONTEXTUAL_FIELDS - CONTEXTUAL_TRANSPORT:
        # Colaborador sin Operaciones: SOLO Status Arquitectura y la observación firmada. Cualquier otro campo (asignación, prioridad, proyecto,
        # fechas planificadas y real, título, descripción, admisión…) se rechaza antes de leer o escribir, aunque la petición esté manipulada.
        logging.getLogger("danwor.solicitudes.audit").info(
            "actor=%s item=%s fields=%s outcome=forbidden_contextual_fields", user.get("sub"), item_id,
            ",".join(sorted(set(form) - CONTEXTUAL_FIELDS - CONTEXTUAL_TRANSPORT)))
        raise HTTPException(403, "No autorizado para modificar esos campos de la solicitud")
    allowed = (set(service.EDITABLE) - {service.COMMENTS}) | {"graph_token", "token_diagnostic", "etag", "confirm_admission", "new_observation", "observation_ticket",
                                                              "new_clarification", "clarification_ticket", "Title"}
    if set(form) - allowed or any(len(form.getlist(key)) != 1 for key in form if key != service.ASSIGNEES):
        if request.headers.get("HX-Request") == "true":
            return _feedback(request, item_id, "invalid", "El formulario contiene campos inválidos. Revisá el borrador antes de volver a intentar.")
        raise HTTPException(422, "Campos de guardado inválidos")
    if not graph_token:
        return _feedback(request, item_id, "auth", "Volvé a autenticarte con Microsoft sin cerrar este formulario y después reintentá.")
    submitted = {key: str(form[key]) for key in service.EDITABLE if key in form and key != service.ASSIGNEES}
    for key in service.NARRATIVE_FIELDS:
        if key in submitted:
            submitted[key] = service.normalize_narrative(submitted[key])
    if service.ASSIGNEES in form:
        submitted[service.ASSIGNEES] = [str(value) for value in form.getlist(service.ASSIGNEES) if value != ""]
    correlation = uuid4().hex
    outcome = "read_error"
    payload = {}
    observation_id = clarification_id = ""
    try:
        item = await run_in_threadpool(repository.read_item, graph_token, item_id)
        can_edit, can_architecture = await run_in_threadpool(repository.edit_permissions, graph_token, item, user)
        if contextual and not can_architecture:                          # asignación verificada sobre el registro vigente (revocada → sin escritura)
            outcome = "forbidden"
            return _feedback(request, item_id, "error", "Ya no sos el colaborador asignado de esta solicitud: no se guardó ningún cambio.")
        # Descripción evolutiva, re-evaluada sobre el registro VIGENTE. Cualquier usuario de Operaciones puede, SIN obtener can_edit:
        # corregirla por reemplazo mientras no esté tomada, o agregar una aclaración firmada una vez tomada. Solo esos campos + ETag/token:
        # sin admisión, observaciones ni ningún otro campo; cualquier extra es 403 antes de escribir.
        description_mode = journal.description_mode(item.get("fields"), item_id)
        transport = {"etag", "graph_token", "token_diagnostic"}
        correcting = not can_edit and description_mode == "direct" and not set(form) - transport - {service.DESCRIPTION}
        clarifying = not can_edit and description_mode == "append" and not set(form) - transport - {"new_clarification", "clarification_ticket"}
        new_clarification = str(form.get("new_clarification", "")).strip()
        if not (can_edit or correcting or clarifying) or (not can_architecture and (
                any(key in form for key in (service.STATUS, service.ASSIGNEES, service.ACTUAL, service.COMMENTS, "Title"))   # Título: solo Reclasificar (Arquitectura)
                or str(form.get("new_observation", "")).strip())):
            outcome = "forbidden"
            raise HTTPException(403, "No autorizado para modificar esta solicitud o sus campos de Arquitectura")
        etag = _etag(item)
        if not etag or etag == "*" or etag != form.get("etag"):
            outcome = "conflict"
            return _feedback(request, item_id, "conflict", "La versión cambió. Consultá los valores vigentes antes de volver a guardar.")
        # Para TODOS (owner incluido): una descripción consolidada no se sobrescribe y solo se aclara en una solicitud tomada y vigente.
        if (service.DESCRIPTION in form and description_mode != "direct") or (new_clarification and description_mode != "append"):
            outcome = "forbidden"
            raise HTTPException(403, "La descripción consolidada no puede sobrescribirse; solo se admiten aclaraciones en solicitudes tomadas y vigentes")
        options = await run_in_threadpool(repository.lookup_options, graph_token)
        current = service.form_values(item["fields"])
        try:
            payload = service.changes(current, submitted, options)
            new_observation = str(form.get("new_observation", "")).strip()
            columns = None
            if "Title" in form:                                                  # misma validación que el alta (`creation.title_value`)
                columns = await run_in_threadpool(repository.read_creation_columns, graph_token)
                title = creation.title_value(form["Title"], columns)
                if title != str(item["fields"].get("Title") or ""):
                    payload["Title"] = title
            if new_observation:
                columns = await run_in_threadpool(repository.read_creation_columns, graph_token)
                payload[service.COMMENTS], observation_id = journal.append(
                    item["fields"].get(service.COMMENTS), new_observation,
                    str(form.get("observation_ticket", "")), item_id, user, columns,
                )
            if new_clarification:
                if columns is None:
                    columns = await run_in_threadpool(repository.read_creation_columns, graph_token)
                payload[service.DESCRIPTION], clarification_id = journal.append(
                    item["fields"].get(service.DESCRIPTION), new_clarification,
                    str(form.get("clarification_ticket", "")), item_id, user, columns,
                    movement=journal.CLARIFICATION, column=service.DESCRIPTION,
                )
            if contextual and admission.proposes_approval(item["fields"], submitted, payload):   # la admisión es de Arquitectura
                outcome = "forbidden"
                return _feedback(request, item_id, "invalid", "La solicitud todavía no fue admitida: su estado lo define Arquitectura e Innovación.")
            if not (correcting or clarifying) and admission.proposes_approval(item["fields"], submitted, payload):   # corregir o aclarar nunca admite la demanda
                if columns is None:
                    columns = await run_in_threadpool(repository.read_creation_columns, graph_token)
                payload = admission.approval_patch(
                    item["fields"], submitted, payload, columns,
                    confirmed=form.get("confirm_admission") == "yes",
                )
        except ValueError as exc:
            outcome = "invalid_fields"
            return _feedback(request, item_id, "invalid", str(exc))
        if not payload:
            outcome = "unchanged"
            return _feedback(request, item_id, "unchanged", "No hay cambios para guardar.")
        try:
            await run_in_threadpool(repository.update_item, graph_token, item_id, payload, etag)
        except HTTPError as exc:
            if exc.code == 412:
                outcome = "conflict"
                return _feedback(request, item_id, "conflict", "Otro usuario modificó la solicitud durante el guardado. Compará los valores vigentes con tu borrador.")
            if exc.code < 500:
                outcome = f"http_{exc.code}"
                return _feedback(request, item_id, "auth" if getattr(exc, "code", None) == 401 else "error", _edit_error(exc))
            outcome = "uncertain"
        except (URLError, TimeoutError, ValueError):
            outcome = "uncertain"
        except Exception:                                                     # noqa: BLE001 — falla imprevista del transporte (p. ej. escritura
            outcome = "uncertain"                                             # bloqueada): se RELEE y se informa; nunca un 500 mudo
        else:
            outcome = "verify"
        await run_in_threadpool(solicitudes_snapshot.invalidate, user["sub"])
        try:
            updated = await run_in_threadpool(repository.read_item, graph_token, item_id)
            observed = service.form_values(updated["fields"])
            matches = all(
                set(observed[key]) == set(value) if key == service.ASSIGNEES else observed[key] == value
                for key, value in submitted.items()
                if key in payload or key + "LookupId" in payload
            )
            if service.FUNNEL in payload:
                matches = matches and updated["fields"].get(service.FUNNEL) == payload[service.FUNNEL]
            if "Title" in payload:
                matches = matches and updated["fields"].get("Title") == payload["Title"]
            if observation_id:
                matches = matches and journal.confirms_append(
                    payload[service.COMMENTS], updated["fields"].get(service.COMMENTS), item_id, observation_id)
            if clarification_id:
                matches = matches and journal.confirms_append(
                    payload[service.DESCRIPTION], updated["fields"].get(service.DESCRIPTION), item_id, clarification_id, column=service.DESCRIPTION)
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError):
            matches = False
        if not matches or not _etag(updated):
            outcome = "uncertain"
            return _feedback(request, item_id, "uncertain", "No pudimos confirmar el guardado. Consultá los valores vigentes antes de reintentar.")
        outcome = "confirmed"
        if payload.get(service.FUNNEL) == admission.APPROVED:
            admission.audit_approval(user['sub'], item_id, correlation)
        if service.STATUS in payload:                                         # cierre notificado: SOLO la transición efectiva a «Finalizado»
            from webapp.services import solicitudes_valoracion as valoracion
            origin = request.headers.get("origin") or f"{request.url.scheme}://{request.url.netloc}"   # ya validado por same_origin_guard
            await run_in_threadpool(valoracion.announce_closure, graph_token, item, updated, user, origin=origin)
        return _feedback(request, item_id, "saved", "Guardado confirmado en SharePoint.",
                         history_rows=journal.history(updated["fields"].get(service.COMMENTS), item_id, updated["fields"].get(service.DESCRIPTION)),
                         refresh_history=True, funnel_action=can_architecture and not contextual, **_detail_context(updated),   # el hero conserva «Funnel» (formulario de edición)
                         **({"refresh_clarifications": True,
                             "description_clarifications": journal.description_view(updated["fields"].get(service.DESCRIPTION), item_id)[1]}
                            if clarification_id else {}))
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        return _feedback(request, item_id, "auth" if getattr(exc, "code", None) == 401 else "error", _edit_error(exc))
    finally:
        logging.getLogger("danwor.solicitudes.audit").info(
            "actor=%s item=%s fields=%s outcome=%s correlation=%s",
            user["sub"], item_id, ",".join(sorted(payload)), outcome, correlation,
        )


@router.post(PATH + "/{item_id}/rechazar", response_class=HTMLResponse, include_in_schema=False)
async def solicitudes_reject(request: Request, item_id: str, graph_token: str = Form("")):
    import logging
    from uuid import uuid4
    from webapp import same_origin_guard

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not user.get("sub") or not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)

    def feedback(state, message, **context):
        context.setdefault("notification_state", "not_attempted")
        context.setdefault("notification_message", "No se intentó notificar porque el rechazo no se confirmó.")
        return _feedback(request, item_id, state, message, rejection=True, **context)

    form = await request.form()
    allowed = {"graph_token", "token_diagnostic", "etag", "reason", "confirm_rejection", "observation_ticket", "decision"}
    if set(form) - allowed or any(len(form.getlist(key)) != 1 for key in form):
        return feedback("invalid", "El rechazo contiene campos no permitidos. No se guardaron cambios.")
    if not graph_token:
        return feedback("auth", "Autorizá la escritura con Microsoft; tu justificación se conserva.")
    # Dos decisiones de admisión con el MISMO mecanismo (justificación firmada, verificación, correo): «Derivar a Operaciones» (comportamiento
    # de siempre: «Rechazado, Aplica Operaciones») y «Rechazar» (no corresponde: «Rechazado», valor adicional del Status funnel existente).
    decision = str(form.get("decision") or "derive")
    if decision not in ("derive", "reject"):
        return feedback("invalid", "La decisión no es válida. No se guardaron cambios.")
    declining = decision == "reject"
    target_funnel = admission.DECLINED if declining else admission.REJECTED
    reason = str(form.get("reason", "")).strip()
    if not reason or form.get("confirm_rejection") != "yes":
        return feedback("invalid", "Ingresá una justificación y confirmá expresamente el rechazo.")
    outcome, payload, correlation = "read_error", {}, uuid4().hex
    notification = {"dispatch": "not_attempted", "state": "not_attempted", "category": "none", "http_status": None}
    try:
        item = await run_in_threadpool(repository.read_item, graph_token, item_id)
        if not (await run_in_threadpool(repository.edit_permissions, graph_token, item, user))[1]:
            outcome = "forbidden"
            raise HTTPException(403, "La decisión de Arquitectura requiere autorización")
        etag = _etag(item)
        if not etag or etag == "*" or etag != form.get("etag"):
            outcome = "conflict"
            return feedback("conflict", "La solicitud cambió. Conservá la justificación y consultá los valores vigentes antes de rechazar.")
        columns = await run_in_threadpool(repository.read_creation_columns, graph_token)
        admission.validate_column(columns)
        if declining and not admission.declined_available(columns):
            outcome = "declined_unavailable"
            return feedback("invalid", "La columna Status funnel de SharePoint todavía no ofrece «Rechazado». No se modificó la solicitud.")
        # Excepción del APP_OWNER (remediación administrativa): la MISMA acción en cualquier estado, incluso finalizada o cerrada. El resto de
        # los roles conserva la restricción a Funnel «Solicitado». Los movimientos previos del historial no se tocan (la justificación se anexa).
        owner = access.is_owner_user(user)
        any_state = owner and item["fields"].get(service.FUNNEL) != admission.REQUESTED
        if item["fields"].get(service.FUNNEL) != admission.REQUESTED and not any_state:
            outcome = "existing_decision"
            return feedback("conflict", "La solicitud ya tiene una decisión de admisión; no se modificó.")
        if any_state and item["fields"].get(service.FUNNEL) == target_funnel:
            outcome = "existing_decision"
            return feedback("conflict", f"La solicitud ya está en «{target_funnel}»; no se modificó.")
        silent = owner and admission.is_closed(item["fields"])           # cerrada: remediación administrativa, sin correo de rechazo
        reason = admission.rejection_reason(item["fields"], reason, columns, confirmed=True, any_state=any_state)
        comments, entry_id = journal.append(
            item["fields"].get(service.COMMENTS), reason,
            str(form.get("observation_ticket", "")), item_id, user, columns,
            movement="Rechazo" if declining else "Derivación a Operaciones",
        )
        payload = {service.FUNNEL: target_funnel, service.COMMENTS: comments}
        try:
            await run_in_threadpool(repository.update_item, graph_token, item_id, payload, etag)
        except HTTPError as exc:
            if exc.code == 412:
                outcome = "conflict"
                return feedback("conflict", "Otro usuario modificó la solicitud. No se sobrescribió su decisión.")
            if exc.code < 500:
                outcome = f"http_{exc.code}"
                return feedback("auth" if exc.code == 401 else "error", _edit_error(exc))
            outcome = "uncertain"
        except (URLError, TimeoutError, ValueError):
            outcome = "uncertain"
        await run_in_threadpool(solicitudes_snapshot.invalidate, user["sub"])
        try:
            updated = await run_in_threadpool(repository.read_item, graph_token, item_id)
            matches = (bool(_etag(updated)) and updated["fields"].get(service.FUNNEL) == target_funnel
                       and journal.confirms_append(comments, updated["fields"].get(service.COMMENTS), item_id, entry_id))
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError):
            matches = False
        if not matches:
            outcome = "uncertain"
            return feedback("uncertain", "No pudimos confirmar el rechazo. Revisá los valores vigentes antes de reintentar; la justificación se conserva.")
        outcome = "confirmed"
        origin = request.headers.get("origin") or f"{request.url.scheme}://{request.url.netloc}"   # ya validado por same_origin_guard (solo para el enlace del aviso)
        if silent:
            notification = {"dispatch": "skipped_closed", "state": "skipped_closed", "category": "none", "http_status": None}
        else:
            announce = admission.announce_decline if declining else admission.announce_rejection
            notification = await run_in_threadpool(announce, graph_token, columns, item_id, entry_id, updated, reason, user, origin=origin)
        notification_state = notification["state"]
        notification_message = {
            "skipped_closed": "Sin correo: la solicitud ya estaba cerrada (remediación administrativa). El movimiento quedó en el historial.",
            "accepted": "Notificación aceptada para envío por Microsoft Graph (HTTP 202). La entrega al destinatario no está acreditada.",
            "failed": "La notificación falló. El rechazo permanece confirmado; no repitas el rechazo para reenviar el correo.",
            "config_incomplete": "La notificación no pudo enviarse por configuración incompleta. El rechazo permanece confirmado.",
            "no_recipients": "Notificación omitida: no hay destinatarios de Operaciones configurados.",
            "disabled": "Notificación omitida: los avisos por correo están deshabilitados.",
            "pending": "Notificación registrada; la aceptación por Microsoft todavía no está verificada. No repitas el rechazo.",
            "sending": "Notificación en proceso; la aceptación por Microsoft todavía no está verificada. No repitas el rechazo.",
            "retry": "Notificación pendiente según la política existente del servicio. La aceptación no está verificada; no repitas el rechazo.",
            "uncertain": "Resultado de notificación no verificable. El correo podría haberse aceptado; no repitas el rechazo para reenviarlo.",
            "error": "No se pudo registrar la notificación. El rechazo permanece confirmado; no repitas el rechazo para reenviar el correo.",
        }.get(notification_state, "Resultado de notificación no verificable. El rechazo permanece confirmado; no repitas el rechazo para reenviar el correo.")
        return feedback("saved", "Rechazo confirmado en SharePoint." if declining else "Derivación a Operaciones confirmada en SharePoint.",
                        notification_state=notification_state, notification_message=notification_message,
                        history_rows=journal.history(updated["fields"].get(service.COMMENTS), item_id, updated["fields"].get(service.DESCRIPTION)),
                        refresh_history=True, funnel_action=True, **_detail_context(updated))   # rechazar exige Arquitectura (arriba), desde el formulario de edición
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        outcome = "invalid" if isinstance(exc, ValueError) else "read_error"
        return feedback("invalid" if isinstance(exc, ValueError) else "error", str(exc) if isinstance(exc, ValueError) else _edit_error(exc))
    finally:
        logging.getLogger("danwor.solicitudes.audit").info(
            "actor=%s item=%s fields=%s operation=reject outcome=%s notification=%s dispatch=%s category=%s http_status=%s correlation=%s",
            user["sub"], item_id, ",".join(sorted(payload)), outcome, notification["state"],
            notification["dispatch"], notification["category"], notification["http_status"], correlation,
        )


# ── Valoración del servicio (solicitante invitado) ──────────────────────────────────────────────────────────────────────────────────
# Autorización CONTEXTUAL por recurso y acción (mismo criterio que el colaborador asignado): sesión del Hub con admisión base + la invitación
# registrada para ESA solicitud y ESA identidad (`solicitudes_valoracion.invitation_for`). No requiere ni otorga Operaciones; no lee SharePoint.
RATING_DENIED = "No tenés una valoración pendiente para esta solicitud: solo puede valorarla el solicitante al que se le envió la invitación."


def _rating_user(request):
    user = auth_service.session_user(request)
    if user and not auth_service.is_authorized(str(user.get("sub") or "")):
        raise HTTPException(403, "No autorizado")
    return user


def _rating_page(request, item_id, user, status_code=200, **context):
    from webapp.services import solicitudes_valoracion as valoracion
    # Shell mínimo del Hub (sin sidebar ni navegación de Operaciones): la valoración es contextual, no requiere Operaciones.
    return templates.TemplateResponse(request=request, name="operations/solicitudes_valoracion.html", status_code=status_code, context={
        "item_id": item_id, "scale": list(valoracion.SCALE.items()), "comment_max": valoracion.COMMENT_MAX, **context,
    })


@router.get(PATH + "/{item_id}/valoracion", response_class=HTMLResponse, include_in_schema=False)
def solicitudes_rating(request: Request, item_id: str):
    """Abre la valoración con la estrella del correo PRESELECCIONADA. GET sin efectos: nunca registra (inspección automática de enlaces)."""
    from webapp.services import solicitudes_valoracion as valoracion
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    user = _rating_user(request)
    if not user:
        return workspaces.platform_login_redirect(request)
    invitation = valoracion.invitation_for(item_id, user)
    if not invitation:
        logging.getLogger("danwor.solicitudes.audit").info("operation=service_rating actor=%s item=%s outcome=forbidden_not_invited", user.get("sub"), item_id)
        return _rating_page(request, item_id, user, status_code=403, denied=RATING_DENIED)
    return _rating_page(request, item_id, user, invitation=invitation, current=valoracion.display(valoracion.rating(item_id)),
                        preselected=valoracion.parse_stars(request.query_params.get("estrellas")))


@router.post(PATH + "/{item_id}/valoracion", response_class=HTMLResponse, include_in_schema=False)
async def solicitudes_rating_submit(request: Request, item_id: str):
    """Registra la valoración (POST explícito «Enviar valoración»). Idempotente: una valoración vigente no se duplica ni se reescribe."""
    from webapp import same_origin_guard
    from webapp.services import solicitudes_valoracion as valoracion
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    user = _rating_user(request)
    if not user:
        raise HTTPException(401)
    if not user.get("sub") or not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403)
    form = await request.form()

    def partial(status_code=200, **context):
        # POST nativo del formulario: la respuesta es la misma página mínima con el código HTTP real.
        return _rating_page(request, item_id, user, status_code=status_code, invitation=valoracion.invitation_for(item_id, user), **context)

    if set(form) - {"stars", "comment"} or any(len(form.getlist(key)) != 1 for key in form):
        return partial(422, error="El formulario contiene campos no permitidos. No se registró la valoración.")
    try:
        record, created = await run_in_threadpool(valoracion.submit, item_id, user, form.get("stars"), form.get("comment"))
    except valoracion.RatingForbidden:
        logging.getLogger("danwor.solicitudes.audit").info("operation=service_rating actor=%s item=%s outcome=forbidden_not_invited", user.get("sub"), item_id)
        return partial(403, denied=RATING_DENIED)
    except ValueError as exc:
        return partial(422, error=str(exc), preselected=valoracion.parse_stars(form.get("stars")), comment=str(form.get("comment") or ""))
    if created:                                                           # feedback recibido: Arquitectura (correo) + bandeja del owner
        origin = request.headers.get("origin") or f"{request.url.scheme}://{request.url.netloc}"   # ya validado por same_origin_guard
        await run_in_threadpool(lambda: valoracion.announce_rating(item_id, record, origin=origin))
    return partial(current=valoracion.display(record), created=created)


@router.post(PATH + "/{item_id}/eliminar", response_class=HTMLResponse, include_in_schema=False)
async def solicitudes_delete(request: Request, item_id: str, graph_token: str = Form("")):
    import json
    import logging
    from uuid import uuid4
    from webapp import same_origin_guard

    user = _user(request)
    if not user:
        raise HTTPException(401)
    if not user.get("sub") or not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403)
    if not item_id.isascii() or not item_id.isdecimal():
        raise HTTPException(404)
    form = await request.form()
    if (set(form) - {"graph_token", "token_diagnostic", "etag", "confirm_delete"}
            or any(len(form.getlist(key)) != 1 for key in form)
            or form.get("confirm_delete") != "yes"):
        return _feedback(request, item_id, "invalid", "Confirmá explícitamente la eliminación de la solicitud.")
    if not graph_token:
        return _feedback(request, item_id, "auth", "Autorizá la escritura con Microsoft antes de eliminar. Tu borrador se conserva.")
    outcome = "read_error"
    correlation = uuid4().hex
    try:
        item = await run_in_threadpool(repository.read_item, graph_token, item_id)
        if not (await run_in_threadpool(repository.edit_permissions, graph_token, item, user))[0]:
            outcome = "forbidden"
            raise HTTPException(403, "No autorizado para modificar esta solicitud")
        etag = _etag(item)
        if not etag or etag == "*" or etag != form.get("etag"):
            outcome = "conflict"
            return _feedback(request, item_id, "conflict", "La solicitud cambió. Consultá los valores vigentes antes de eliminar.")
        outcome = "uncertain"
        try:
            await run_in_threadpool(repository.delete_item, graph_token, item_id, etag)
        except HTTPError as exc:
            if exc.code == 412:
                outcome = "conflict"
                return _feedback(request, item_id, "conflict", "Otro usuario modificó la solicitud. La eliminación fue rechazada.")
            if exc.code < 500 and exc.code != 404:
                outcome = f"http_{exc.code}"
                return _feedback(request, item_id, "auth" if exc.code == 401 else "error", _edit_error(exc))
        except (URLError, TimeoutError, ValueError):
            pass
        except Exception:                                                     # noqa: BLE001 — falla imprevista del transporte (p. ej. escritura
            pass                                                              # bloqueada): se RELEE y se informa; nunca un 500 mudo
        await run_in_threadpool(solicitudes_snapshot.invalidate, user["sub"])
        try:
            await run_in_threadpool(repository.read_item, graph_token, item_id)
        except HTTPError as exc:
            if exc.code == 404:
                outcome = "confirmed_absent"
                response = _feedback(request, item_id, "deleted", "La solicitud ya no está en la lista de SharePoint.")
                response.headers["HX-Trigger-After-Swap"] = json.dumps({"solicitudes-deleted": {"url": PATH}})
                return response
        except (URLError, TimeoutError, ValueError, KeyError):
            pass
        return _feedback(request, item_id, "uncertain", "No pudimos confirmar la eliminación. Revisá el listado antes de intentar nuevamente.")
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
        return _feedback(request, item_id, "auth" if getattr(exc, "code", None) == 401 else "error", _edit_error(exc))
    finally:
        logging.getLogger("danwor.solicitudes.audit").info(
            "actor=%s item=%s operation=delete outcome=%s correlation=%s",
            user["sub"], item_id, outcome, correlation,
        )
