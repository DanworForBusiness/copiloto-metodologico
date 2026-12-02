"""
catalog_assessment.py — Assessment de modelado dentro del Catálogo.

Rutas (todas exigen sesión, igual que el detalle del Catálogo; sin rol nuevo):

  GET  /catalog/flow/assessment        informe o estado, SOLO desde la caché. NUNCA genera ni escribe.
  POST /catalog/flow/assessment        generar / regenerar / reintentar; devuelve el informe estructurado.
  GET  /catalog/flow/assessment.json   el perfil canónico validado exacto que usa el UI.
  GET  /catalog/flow/assessment.md     ``render_markdown(perfil)`` del MISMO perfil.

  GET  /catalog/client/assessment       consolidado del CLIENTE del flujo ``flow`` (fragmento HTMX; "← Volver" regresa a ese flujo)
  GET  /catalog/client/assessment.json  el MISMO snapshot como JSON
  GET  /catalog/client/assessment.md    el MISMO snapshot como Markdown
                                        Solo LECTURA: jamás conectan a Datasphere ni ejecutan/generan assessments (ver
                                        ``client_assessment_portfolio``). No hay POST.

Política de acceso (verificada contra el repo, no supuesta): ``readonly`` (tier academy) significa SIN IA —
no hay asistente ni análisis de sección—; el Catálogo es "determinístico y sin tokens" y disponible para
cualquier usuario logueado, y ``POST /catalog/regenerate`` ya acepta a cualquier usuario logueado. El
assessment es determinista, no consume LLM y solo produce una caché operativa derivada: por eso generar NO
se bloquea para el perfil readonly. El POST, además, exige mismo origen (``same_origin_guard``), porque con
cookies de sesión ``SameSite=None`` es una acción que consume CPU y no debe poder forzarse desde otro sitio.

Regla de dependencia: NO importa ``webapp.main`` (main incluye este router). La resolución de entradas usa
``catalog_reads._catalog_entries`` (la misma fuente del Catálogo).
"""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core.content_registry import DEFAULT_PACK, resolve_pack
from webapp import access, nav, same_origin_guard
from webapp.services import catalog_model_activity
from webapp.services import assessment_presenter as presenter
from webapp.services import governed_decisions_presenter as gd_presenter
from webapp.services import review_resolution_presenter
from webapp.services import assessment_service as svc
from webapp.services import auth_service, catalog_reads
from webapp.services import client_assessment_portfolio as portfolio
from webapp.services import client_assessment_regeneration as regen
from webapp.services.activity_context import AREA_CATALOG, SCOPE_COPILOT
from webapp.services.activity_service import log_activity
from webapp.templating import templates

router = APIRouter()


def _require_user(request: Request) -> dict:
    user = auth_service.session_user(request)
    if not user:
        raise HTTPException(401, "Sin sesión")
    return user


def _entry_or_404(flow: str):
    mod, entries = catalog_reads._catalog_entries()
    entry = mod.find_flow_by_id(entries, flow) if (mod and flow) else None
    if entry is None:
        raise HTTPException(404, "Flujo no encontrado en el catálogo")
    return entry


def _pack(request: Request, pack: str) -> str:
    return resolve_pack(pack) if access.is_diagnostic(request) else DEFAULT_PACK


def regenerate_url(request: Request, entry, pack: str) -> str | None:
    """«Regenerar Catálogo» desde el detalle del flujo: el formulario de PUBLICACIÓN (Herramientas de Diagnóstico → Catálogo) precargado con cliente, modelo y el Space de su última
    publicación registrada en el ledger (vacío si no hay: lo elige el usuario, nunca se infiere). No publica nada: la confirma el usuario con sus credenciales, bajo la publicación
    transaccional y la guarda de identidad del pool. Solo para quien puede publicar sobre ese cliente y si el flujo resuelve un modelo terminal; ante cualquier duda, no se ofrece."""
    from webapp.services import datasphere_assessment_service as dsa
    from webapp.services import datasphere_publication_service as pub
    stem = next(iter(sorted(pub.PUBLICATION_MODULES)), None)
    try:
        if not stem or not pub.tool_enabled(stem) or not pub.can_execute(request):
            return None
        status = svc.status_for_entry(entry)
        if not status.terminal_am or not pub.client_authorized(request, status.client):
            return None
        return dsa.publication_prefill_url(stem, pack, status.client, status.terminal_am, _published_space(entry, status) or "")
    except Exception:                                    # noqa: BLE001 — acción opcional: nunca rompe el detalle del flujo
        return None


def evaluate_url(request: Request, status: svc.AssessmentStatus, pack: str, space: str | None) -> str | None:
    """«Evaluar la versión actual» desde el informe del Assessment: el Assessment AD HOC (Herramientas de Diagnóstico) del MISMO modelo, con cliente, modelo y el Space de su
    última publicación registrada precargados (editables). Evalúa con el mismo motor SIN publicar ni modificar el Catálogo ni su registro gobernado (regenerar el Catálogo es
    la acción del detalle del flujo). Solo para quien puede ejecutar esa herramienta; ante cualquier duda, no se ofrece."""
    from webapp.services import datasphere_assessment_service as dsa
    stem = next(iter(sorted(dsa.ASSESSMENT_MODULES)), None)
    try:
        if not stem or not status.terminal_am or not dsa.tool_enabled(stem) or not dsa.can_execute(request):
            return None
        return dsa.catalog_prefill_url(stem, pack, status.client, status.terminal_am, space or "")
    except Exception:                                    # noqa: BLE001 — acción opcional: nunca rompe el informe
        return None


def _published_space(entry, status: svc.AssessmentStatus) -> str | None:
    """Space de publicación del modelo, SOLO desde el ledger de publicación (evidencia persistida); si no hay, no se muestra."""
    try:
        return svc.published_space(svc.resolve_entry(entry).client_dir, status.terminal_am)
    except Exception:                                    # noqa: BLE001 — procedencia opcional: nunca rompe el informe
        return None


def _confirmed_activation(entry, status: svc.AssessmentStatus) -> str | None:
    """HCA-4/6D C4: activación CONFIRMADA (ledger) de ESTE sobre, o None (el informe muestra su propio ``generated_at``)."""
    try:
        return svc.confirmed_activation_at(svc.resolve_entry(entry).client_dir, status.client, status.terminal_am)
    except Exception:                                    # noqa: BLE001 — procedencia opcional: nunca rompe el informe
        return None


def _report_response(request: Request, status: svc.AssessmentStatus, entry, pack: str) -> HTMLResponse:
    user = auth_service.session_user(request)
    is_owner = bool(user and access.is_owner_user(user))
    space = _published_space(entry, status)
    view = presenter.report_view(status, entry, pack, space=space, activated_at=_confirmed_activation(entry, status))
    review_resolution_presenter.enrich(view, status, is_owner=is_owner)     # Iteración III: proyecta resoluciones sobre las revisiones (no toca perfil/Juicio)
    return templates.TemplateResponse(
        request=request, name="partials/catalog_assessment_report.html",
        context={"v": view, "pack": pack,
                 "evaluate_url": evaluate_url(request, status, pack, space),
                 "governed_contracts": gd_presenter.governed_contract_links(status.profile, status.client, pack)})


@router.get("/catalog/flow/assessment", response_class=HTMLResponse, include_in_schema=False)
def assessment_get(request: Request, flow: str = "", pack: str = Query(DEFAULT_PACK)):
    """Estado/informe desde la caché. Un miss de caché es ``NOT_YET_ASSESSED``: este GET JAMÁS ejecuta el motor."""
    user = auth_service.session_user(request)
    if not user:
        if request.headers.get("HX-Request"):
            raise HTTPException(401, "Sin sesión")
        return nav.login_redirect(request, _pack(request, pack))
    selected = _pack(request, pack)
    entry = _entry_or_404(flow)
    status = svc.status_for_entry(entry)
    if not request.headers.get("HX-Request"):          # el informe es un fragmento del panel; navegación directa → detalle del flujo
        return RedirectResponse(presenter.flow_url(entry, selected), status_code=303)
    catalog_model_activity.log_model_viewed(user, entry, "assessment", model=status.terminal_am or None)   # consulta del Assessment (deduplicada)
    return _report_response(request, status, entry, selected)


@router.post("/catalog/flow/assessment", response_class=HTMLResponse, include_in_schema=False)
def assessment_generate(request: Request, flow: str = "", pack: str = Query(DEFAULT_PACK)):
    """Generar / regenerar / reintentar. Idempotente sobre la vigencia (CURRENT no recalcula) y single-flight
    por (cliente, AM). Devuelve el informe estructurado resultante (o el estado de falla estable)."""
    user = _require_user(request)
    if not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403, "Origen no permitido")
    selected = _pack(request, pack)
    entry = _entry_or_404(flow)
    status = svc.generate(entry)
    log_activity("catalog_assessment_generate", user=user, scope=SCOPE_COPILOT, area=AREA_CATALOG,
                 flow=entry.entry_id, state=status.state, error_code=status.error_code)
    return _report_response(request, status, entry, selected)


def _export(request: Request, flow: str, ext: str) -> Response:
    _require_user(request)
    entry = _entry_or_404(flow)
    status = svc.status_for_entry(entry)
    if not status.viewable:
        raise HTTPException(404, "Este flujo no tiene un assessment disponible para exportar")
    if ext == "json":
        body, media = svc.export_json(status), "application/json; charset=utf-8"
    else:
        body, media = svc.export_markdown(status), "text/markdown; charset=utf-8"
    return Response(content=body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{svc.export_filename(status, ext)}"',
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.get("/catalog/flow/assessment.json", include_in_schema=False)
def assessment_json(request: Request, flow: str = ""):
    return _export(request, flow, "json")


@router.get("/catalog/flow/assessment.md", include_in_schema=False)
def assessment_markdown(request: Request, flow: str = ""):
    return _export(request, flow, "md")


# ═══════════════════ consolidado del cliente (solo lectura) ═══════════════════
@router.get("/catalog/client/assessment", response_class=HTMLResponse, include_in_schema=False)
def client_assessment_get(request: Request, flow: str = "", pack: str = Query(DEFAULT_PACK), origin: str = ""):
    """Assessment del cliente: lee las entradas del Catálogo del cliente del flujo ``flow`` y su estado canónico (caché). NUNCA genera.
    ``origin=assistant`` (único valor admitido): se abrió desde el asistente con un flujo de REFERENCIA técnica; «← Volver» cierra el detalle y restaura el módulo."""
    user = auth_service.session_user(request)
    if not user:
        if request.headers.get("HX-Request"):
            raise HTTPException(401, "Sin sesión")
        return nav.login_redirect(request, _pack(request, pack))
    selected = _pack(request, pack)
    entry = _entry_or_404(flow)
    if not request.headers.get("HX-Request"):          # el consolidado es un fragmento del panel; navegación directa → detalle del flujo
        return RedirectResponse(presenter.flow_url(entry, selected), status_code=303)
    snap = portfolio.build_snapshot(entry, selected)
    q = {"flow": entry.entry_id}
    return templates.TemplateResponse(
        request=request, name="partials/client_assessment_report.html",
        context={"v": portfolio.report_view(snap), "pack": selected, "back_url": presenter.flow_url(entry, selected), "back_close": origin == "assistant",
                 "regen_url": "/catalog/client/assessment/regenerate?" + urlencode({"flow": entry.entry_id, "pack": selected}),
                 "refresh_url": "/catalog/client/assessment?" + urlencode({"flow": entry.entry_id, "pack": selected}),
                 "json_url": "/catalog/client/assessment.json?" + urlencode(q), "md_url": "/catalog/client/assessment.md?" + urlencode(q)})


@router.post("/catalog/client/assessment/regenerate", include_in_schema=False)
def client_assessment_regenerate(request: Request, flow: str = "", pack: str = Query(DEFAULT_PACK)):
    """«Regenerar N Assessments» del Informe de Cliente: arranca UNA operación consolidada (hilo + ``operation_registry``) que regenera, con la MISMA
    regeneración individual, los modelos únicos desactualizados del cliente del flujo. El cliente sale SIEMPRE del flujo (nunca del navegador).
    202 + ``run_id`` (seguir con ``/copilot/operations/{run_id}``) · 409 si ya hay una para el cliente o hay una activación de ruleset en curso · 200 sin elegibles."""
    user = _require_user(request)
    if not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403, "Origen no permitido")
    from webapp.services.datasphere_assessment_service import owner_email
    selected = _pack(request, pack)
    entry = _entry_or_404(flow)
    snap = portfolio.build_snapshot(entry, selected)
    entries = {e.entry_id: e for e in portfolio.client_entries(snap["client"])}
    targets = regen.eligible_targets(snap, entries)
    out = regen.start(snap["client"], targets, owner_email(request), pack=selected, result_url=presenter.flow_url(entry, selected))
    log_activity("catalog_client_assessment_regenerate", user=user, scope=SCOPE_COPILOT, area=AREA_CATALOG, flow=entry.entry_id,
                 client=snap["client"], outcome=out["outcome"], total=out.get("total"), operation_id=out.get("run_id"))
    code = {regen.STARTED: 202, regen.NOTHING_TO_DO: 200}.get(out["outcome"], 409)
    msg = {regen.ALREADY_RUNNING: "Ya hay una regeneración en curso para este cliente.",
           regen.BLOCKED_TRANSITION: "Hay una activación de la metodología en curso: la regeneración no está disponible hasta que termine.",
           regen.NOTHING_TO_DO: "No hay Assessments desactualizados para regenerar."}.get(out["outcome"])
    return JSONResponse({**out, **({"message": msg} if msg else {})}, status_code=code, headers={"Cache-Control": "no-store"})


def _client_export(request: Request, flow: str, ext: str) -> Response:
    _require_user(request)
    snap = portfolio.build_snapshot(_entry_or_404(flow), DEFAULT_PACK)
    if ext == "json":
        body, media = portfolio.to_json(snap), "application/json; charset=utf-8"
    else:
        body, media = portfolio.to_markdown(snap), "text/markdown; charset=utf-8"
    return Response(content=body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{portfolio.export_filename(snap, ext)}"',
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.get("/catalog/client/assessment.json", include_in_schema=False)
def client_assessment_json(request: Request, flow: str = ""):
    return _client_export(request, flow, "json")


@router.get("/catalog/client/assessment.md", include_in_schema=False)
def client_assessment_markdown(request: Request, flow: str = ""):
    return _client_export(request, flow, "md")
