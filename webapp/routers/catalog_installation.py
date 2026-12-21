"""
catalog_installation.py — Installation desde el detalle del Catálogo (incremento 1: vínculo + disponibilidad). Sin wizard ni mutaciones a VanHaus.

Rutas (fragmentos HTMX del detalle del flujo):
  GET  /catalog/flow/installation          estado de las tres dimensiones (vínculo · paquete · derechos) del producto.
  POST /catalog/flow/installation/bind     ratifica el vínculo con una agrupación PROPIA del Hub (elegida o armada desde modelos del Catálogo del
                                           cliente) o, como alternativa, con un `supply_id` exacto que VanHaus lista HOY (solo APP_OWNER).
  POST /catalog/flow/installation/unbind   revoca el vínculo vigente (solo APP_OWNER).
  POST /catalog/flow/installation/delete   elimina del Hub instalaciones del modelo (solo APP_OWNER); no toca el destino ni el servicio.
  POST /catalog/flow/installation/transfer autoriza (decisión gobernada) y ENTREGA los paquetes del alcance vigente (solo APP_OWNER). Solo entrega.

Autorización (predicados VIGENTES, sin roles nuevos):
  * ver el panel: sesión + quien puede operar contra el tenant de un cliente (`datasphere_publication_service.can_execute`) +
    `client_authorized(cliente)` — un consultor restringido nunca ve productos ni paquetes de otros clientes;
  * vincular / desvincular: sesión + mismo origen + `APP_OWNER` (el mismo `_authorize_write` de las decisiones gobernadas) + `client_authorized`.
Sin `VANHAUS_API_KEY` válida el panel se ofrece igual (agrupaciones del Hub); los paquetes del servicio figuran «no configurados». La API Key solo vive en el backend: nunca llega a plantillas, respuestas ni logs.
Escritura del vínculo: el almacén gobernado existente (en desarrollo, su backend local opt-in; nunca se escribe al bucket desde localhost).
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from core.content_registry import DEFAULT_PACK
from webapp import access, same_origin_guard
from webapp.services import assessment_service as svc
from webapp.services import auth_service, catalog_reads
from webapp.services import datasphere_publication_service as pub
from webapp.services import installation_availability as ia
from webapp.services import installation_binding as ib
from webapp.services import installation_groupings as groupings
from webapp.services import installation_package as ipk
from webapp.services import datasphere_profiles as profiles
from webapp.templating import templates

router = APIRouter()


def _entry_or_404(flow: str):
    mod, entries = catalog_reads._catalog_entries()
    entry = mod.find_flow_by_id(entries, flow) if (mod and flow) else None
    if entry is None:
        raise HTTPException(404, "Flujo no encontrado en el catálogo")
    return entry


def _subject(entry) -> tuple[str, str] | None:
    """`{client, AM terminal}` del flujo, con la MISMA resolución del Assessment (grafo del pool, nunca por nombre). Sin AM: no hay producto."""
    status = svc.status_for_entry(entry)
    return (status.client, status.terminal_am) if status.client and status.terminal_am else None


def _can_view(request: Request, client: str) -> bool:
    """Sección 06 — Instalación: EXCLUSIVA de APP_OWNER (instrucción del owner 2026-12-14; se mantiene en producción hasta nueva instrucción
    explícita suya). Se suma a las reglas vigentes —ejecución del Catálogo y autorización por cliente—, nunca las reemplaza. Es la ÚNICA puerta
    de lectura: sin ella no se ofrece el slot (``panel_url``) ni se sirve el panel (lectura, vínculo, disponibilidad, diálogos)."""
    user = auth_service.session_user(request)
    return bool(user) and access.is_owner_user(user) and pub.can_execute(request) and pub.client_authorized(request, client)


def panel_url(request: Request, entry, pack: str) -> str | None:
    """URL del panel para el detalle del flujo, o None si no corresponde ofrecerlo (sin configuración, sin permiso o sin AM terminal).
    Nunca rompe el detalle."""
    try:
        subj = _subject(entry)
        if subj is None or not _can_view(request, subj[0]):
            return None
        return "/catalog/flow/installation?" + urlencode({"flow": entry.entry_id, "pack": pack})
    except Exception:                                    # noqa: BLE001 — sección opcional
        return None


def _memo(request: Request) -> dict:
    """Lecturas del servicio ya hechas en ESTA solicitud del Hub (p. ej. el listado de instalaciones y su falla): nunca se repiten."""
    memo = getattr(request.state, "installation_memo", None)
    if memo is None:
        memo = request.state.installation_memo = {}
    return memo


def _destination_labels(request: Request, client_name: str, model: str) -> dict[str, str]:
    """iid → cliente de destino: lo registrado por el Hub y, para referencias anteriores sin etiqueta, la referencia NO secreta de la conexión
    con la que se leyó el destino (perfil ya listado o host manual). Solo lecturas locales: ninguna consulta al servicio."""
    labels = flow_svc.destinations(client_name, model)
    for iid in flow_svc.remembered(client_name, model):
        if iid not in labels:
            got = flow_svc.destination_label(flow_svc.load_connection(request, iid))
            if got:
                labels[iid] = got
    return labels


def _destination_count(request: Request, client_name: str, model: str, labels: dict[str, str] | None = None) -> int:
    """Cuántos clientes de destino distintos tiene este modelo (referencias del Hub, sin las abandonadas)."""
    labels = _destination_labels(request, client_name, model) if labels is None else labels
    gone = flow_svc.abandoned(client_name, model)
    return len({labels.get(i) or flow_svc.UNKNOWN_DESTINATION for i in flow_svc.remembered(client_name, model) if i not in gone})


def destinations_url(entry, pack: str, back: str = "") -> str:
    return "/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, "destinos": "1", **({"back": back} if back else {})})


def install_action(request: Request, entry, pack: str) -> dict | None:
    """Acción del encabezado del flujo según el estado REGISTRADO de la instalación del modelo (APP_OWNER + cliente autorizado + vínculo
    vigente): Instalar · Continuar instalación · Ver progreso · Reanudar · Ver instalación · Revisar instalación. Con una instalación conocida
    el enlace lleva su iid. ``ready``/``evaluation`` = la evaluación única que muestran el encabezado y la sección 06 (sin ella no hay acción).
    None si no corresponde. Nunca rompe el detalle."""
    try:
        subj = _subject(entry)
        if subj is None or not _can_view(request, subj[0]) or not access.is_owner_user(auth_service.session_user(request)):
            return None
        if ib.read(*subj)["state"] != ib.BOUND:
            return None
        vh_client, allowed = ia.client_from_config(), flow_svc.allowed_supplies(*subj)
        st = flow_svc.catalog_state(vh_client, subj[0], subj[1], allowed, memo=_memo(request))
        ev = flow_svc.evaluation(st, vh_client, allowed, entry.entry_id, memo=_memo(request))
        st = {**st, "evaluation": ev, "ready": ev["ready"], **({} if ev["ready"] else {"label": flow_svc.CATALOG_ACTIONS["unavailable"]})}
        back = _origin(request)
        url = "/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, **({"iid": st["iid"]} if st.get("iid") else {}),
                                                              **({"back": back} if back else {})})
        new_url = ("/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, "new": st["iid"], **({"back": back} if back else {})})
                   if st.get("iid") else None)              # «Nueva instalación»: SIN iid (identidad nueva), con la base que se tenía a la vista
        if st["state"] == "none":                           # sin instalación vigente: la acción es preparar; las anteriores, aparte
            return {**st, "url": url, "new_url": None, "past_url": destinations_url(entry, pack, back) if st.get("residues") else None}
        many = _destination_count(request, *subj)
        if many > 1:                                        # más de un cliente de destino: primero la vista «Destinos» (nunca una al azar)
            return {**st, "url": destinations_url(entry, pack, back), "new_url": new_url, "label": "Ver instalaciones", "destinations": many,
                    "ready": True}                          # abrir el listado siempre se puede; la evaluación sigue a la vista
        return {**st, "url": url, "new_url": new_url}
    except Exception:                                    # noqa: BLE001 — acceso opcional
        return None


def install_url(request: Request, entry, pack: str) -> str | None:
    a = install_action(request, entry, pack)
    return a["url"] if a else None


def _authorize_owner_write(request: Request, client: str) -> str:
    user = auth_service.session_user(request)
    if not user:
        raise HTTPException(401, "Sin sesión")
    if not same_origin_guard.is_same_origin_write(request):
        raise HTTPException(403, "Origen no permitido")
    if not access.is_owner_user(user) or not pub.client_authorized(request, client):
        raise HTTPException(403, "No autorizado")
    return str(user.get("sub") or user.get("email") or "").strip().lower()


def _dialog_or_render(request: Request, entry, pack: str, n: int, notice: dict | None, slot: str) -> HTMLResponse:
    """Un error SIN cambio de estado vuelve al diálogo que lo pidió (sigue abierto, con lo cargado); éxito o cambio parcial reemplazan la sección."""
    if notice and notice.get("tone") == "error" and not notice.get("state_changed") and request.headers.get("hx-request"):
        from markupsafe import escape
        return HTMLResponse(f'<div class="callout callout--punch callout--feedback" role="alert"><div class="callout__body"><p>{escape(notice["text"])}</p></div></div>',
                            headers={"HX-Retarget": f"#{slot}", "HX-Reswap": "innerHTML"})
    return _render(request, entry, pack, n, notice=notice)


def _render(request: Request, entry, pack: str, n: int, *, notice: dict | None = None) -> HTMLResponse:
    subj = _subject(entry)
    if subj is None:
        raise HTTPException(404, "El flujo no resuelve un modelo terminal")
    client_name, model = subj
    if not _can_view(request, client_name):
        raise HTTPException(403, "No autorizado")
    vh_client = ia.client_from_config()                  # None ⇒ los paquetes del servicio quedan «no configurados»; las agrupaciones del Hub siguen
    state = ia.resolve(client_name, model, vh_client=vh_client)
    is_owner = access.is_owner_user(auth_service.session_user(request))
    choices = None
    if is_owner and state["binding"]["state"] in (ib.NONE, ib.BOUND):
        listing = state["supplies"] or ia.list_supplies(vh_client)        # una sola lectura por render
        bound = (state["binding"]["ref"] or {}).get("supply_id")
        options = [{**s, "same_root": s.get("root") == model, "bound": s["supply_id"] == bound} for s in listing["supplies"]]
        options.sort(key=lambda s: (not s["same_root"], (s.get("label") or "").lower(), s["supply_id"]))
        hub = groupings.options_for(client_name, entry)
        choices = {"state": listing["state"], "code": listing.get("code"), "options": options, "hub": hub}
    sources = None                                       # Space de origen por miembro, solo para el diálogo de transferencia del dueño
    if is_owner and state["binding"]["state"] == ib.BOUND and state.get("grouping") \
            and state["package"]["state"] in (ia.PKG_NOT_TRANSFERRED, ia.PKG_NOT_ACCESSIBLE, ia.PKG_PARTIAL):
        sources = [ipk.member_source(client_name, m) for m in state["binding"]["ref"]["members"]]
    action = None
    if is_owner and state["binding"]["state"] == ib.BOUND:
        flow_svc.note_supplies(_memo(request), state["supplies"])          # el botón evalúa los MISMOS paquetes que muestran las filas
        action = install_action(request, entry, pack) or {
            "state": "unavailable", "ready": False, "label": flow_svc.CATALOG_ACTIONS["unavailable"], "url": None, "iid": None,
            "evaluation": {"ready": False, "tone": "parcial", "badge": "No disponible", "code": "EVALUATION_FAILED",
                           "text": "No se pudo evaluar si este modelo se puede instalar. Volvé a intentarlo."}}
    return templates.TemplateResponse(
        request=request, name="partials/catalog_installation.html",
        context={"s": state, "flow": entry.entry_id, "pack": pack, "n": n, "client": client_name, "model": model, "inst_action": action,
                 "is_owner": is_owner, "choices": choices, "notice": notice,
                 "sources": sources, "simulated": ia.simulated(), "origin_url": _origin(request)})


@router.get("/catalog/flow/installation", response_class=HTMLResponse, include_in_schema=False)
def installation_panel(request: Request, flow: str = "", pack: str = Query(DEFAULT_PACK), n: int = Query(0, ge=0, le=99)):
    if not auth_service.session_user(request):
        raise HTTPException(401, "Sin sesión")
    return _render(request, _entry_or_404(flow), pack, n)


_SELECTION_ERRORS = {"GROUPING_MEMBER_INVALID": "La selección incluye modelos que no están hoy en el Catálogo de este cliente.",
                     "GROUPING_TOO_LARGE": "Un alcance admite hasta 50 modelos.",
                     "GROUPING_SCOPE_UNKNOWN": "El alcance elegido ya no está disponible. Volvé a cargar el panel."}


def _hub_grouping_ref(client: str, entry, scope: str) -> dict:
    """Alcance elegido (este modelo · una Línea de negocio vigente · todos), con miembros recalculados contra el Catálogo DE HOY del mismo cliente."""
    try:
        members, lob = groupings.members_for(client, entry, (scope or "flow").strip())
        return groupings.selection_ref(client, entry, members, lob=lob)
    except ValueError as exc:
        raise ib.BindingError(str(exc), _SELECTION_ERRORS.get(str(exc), "Selección inválida.")) from exc


@router.post("/catalog/flow/installation/bind", response_class=HTMLResponse, include_in_schema=False)
def installation_bind(request: Request, flow: str = Form(""), source: str = Form("hub"), supply_id: str = Form(""),
                      grouping: str = Form("flow"),
                      rationale: str = Form(""), base_event_id: str = Form(""), pack: str = Form(DEFAULT_PACK), n: int = Form(0)):
    entry = _entry_or_404(flow)
    subj = _subject(entry)
    if subj is None:
        raise HTTPException(404, "El flujo no resuelve un modelo terminal")
    actor = _authorize_owner_write(request, subj[0])
    ref, notice = None, None
    if source == "supply":
        listing = ia.list_supplies(ia.client_from_config())
        item = next((s for s in listing["supplies"] if s["supply_id"] == supply_id), None)
        if listing["state"] != ia.PKG_ACCESSIBLE:
            notice = {"tone": "error", "text": f"No se pudo verificar la disponibilidad del paquete ({listing.get('code')}). No se registró ningún alcance."}
        elif item is None:
            notice = {"tone": "error", "text": "El paquete elegido no figura hoy entre los disponibles para la organización. No se registró ningún alcance."}
        else:
            ref = {"supply_id": item["supply_id"], **{k: item[k] for k in ("label", "root", "space") if isinstance(item.get(k), str) and 0 < len(item[k]) <= 200}}
    else:
        try:
            ref = _hub_grouping_ref(subj[0], entry, grouping)
        except ib.BindingError as exc:
            notice = {"tone": "error", "text": str(exc)}
    if ref is not None:
        try:
            ib.bind(client=subj[0], model=subj[1], package_ref=ref, rationale=rationale, actor=actor, base_event_id=base_event_id or None)
            notice = {"tone": "ok", "text": "Alcance aprobado."}
        except ib.BindingError as exc:
            notice = {"tone": "error", "text": str(exc)}
        except Exception as exc:  # noqa: BLE001 — almacén no disponible/sin confirmar: nunca se informa éxito
            notice = {"tone": "error", "text": f"No se pudo registrar el alcance ({type(exc).__name__}). No hay cambios confirmados."}
    return _dialog_or_render(request, entry, pack, n, notice, "installation-bind-error")


@router.post("/catalog/flow/installation/unbind", response_class=HTMLResponse, include_in_schema=False)
def installation_unbind(request: Request, flow: str = Form(""), rationale: str = Form(""), base_event_id: str = Form(""),
                        pack: str = Form(DEFAULT_PACK), n: int = Form(0)):
    entry = _entry_or_404(flow)
    subj = _subject(entry)
    if subj is None:
        raise HTTPException(404, "El flujo no resuelve un modelo terminal")
    actor = _authorize_owner_write(request, subj[0])
    try:
        ib.unbind(client=subj[0], model=subj[1], rationale=rationale, actor=actor, base_event_id=base_event_id or None)
        notice = {"tone": "ok", "text": "Alcance revocado."}
    except ib.BindingError as exc:
        notice = {"tone": "error", "text": str(exc)}
    except Exception as exc:  # noqa: BLE001 — almacén no disponible/sin confirmar: nunca se informa éxito
        notice = {"tone": "error", "text": f"No se pudo revocar el alcance ({type(exc).__name__}). No hay cambios confirmados."}
    return _dialog_or_render(request, entry, pack, n, notice, "installation-unbind-error")


def ipk_transferred_for(client: str, model: str, current: dict) -> bool:
    """¿Hay ya una transferencia autorizada para ESTE alcance vigente? (otro alcance nunca cuenta: no se reutiliza su entrega)."""
    tr = ipk.latest_transfer(client, model)
    ref = (current.get("binding") or {}).get("package_ref") or {}
    return bool(tr) and tr.get("binding_event_id") == current["head"] and tr.get("grouping_id") == ref.get("grouping_id")


@router.post("/catalog/flow/installation/transfer", response_class=HTMLResponse, include_in_schema=False)
def installation_transfer(request: Request, flow: str = Form(""), rationale: str = Form(""), binding_event_id: str = Form(""),
                          source_entry: list[str] = Form([]), source_space: list[str] = Form([]), mode: str = Form(""),
                          pack: str = Form(DEFAULT_PACK), n: int = Form(0)):
    """Autoriza y entrega los paquetes del alcance VIGENTE (solo APP_OWNER). Ratificar el vínculo no autoriza enviar: esta es la decisión explícita,
    auditada en el almacén gobernado antes de enviar. Solo entrega paquetes (``POST …/supplies``): no crea, aprueba ni ejecuta instalaciones."""
    entry = _entry_or_404(flow)
    subj = _subject(entry)
    if subj is None:
        raise HTTPException(404, "El flujo no resuelve un modelo terminal")
    actor = _authorize_owner_write(request, subj[0])
    try:
        current = ib.read(subj[0], subj[1])
        if current["state"] != ib.BOUND or current["head"] != (binding_event_id or None):
            raise ipk.TransferError("BINDING_CHANGED", "El alcance cambió desde que lo viste. Volvé a cargar el panel antes de autorizar.")
        if mode == "retry":                                         # solo lo pendiente de la autorización YA registrada para este alcance
            out = ipk.retry_pending(client=subj[0], model=subj[1], binding=current["binding"], vh_client=ia.client_from_config())
        else:
            if ipk_transferred_for(subj[0], subj[1], current):
                raise ipk.TransferError("ALREADY_TRANSFERRED", "Este alcance ya tiene una transferencia autorizada. Si falta recibir algo, usá «Reintentar transferencia».")
            out = ipk.authorize_and_deliver(client=subj[0], model=subj[1], binding=current["binding"], rationale=rationale, actor=actor,
                                            vh_client=ia.client_from_config(), source_spaces=dict(zip(source_entry, source_space)))
        failed = [d for d in out["delivered"] if d["state"] == "FAILED"]
        notice = {"tone": "ok", "text": "No había paquetes pendientes de recepción."} if not out["delivered"] else ({"tone": "ok", "text": f"Paquete{'s' if len(out['delivered']) != 1 else ''} transferido{'s' if len(out['delivered']) != 1 else ''}."}
                  if not failed else {"tone": "error", "text": f"Transferencia autorizada; {len(failed)} de {len(out['delivered'])} paquetes no se entregaron "
                                                                f"({failed[0].get('code')}). Podés reintentar: reenviar el mismo paquete no lo duplica.", "state_changed": True})
    except ipk.TransferError as exc:
        notice = {"tone": "error", "text": str(exc)}
    except Exception as exc:  # noqa: BLE001 — almacén/servicio no disponible: nunca se informa éxito
        notice = {"tone": "error", "text": f"No se pudo completar la transferencia ({type(exc).__name__}). No hay cambios confirmados."}
    return _dialog_or_render(request, entry, pack, n, notice, "installation-retry-error" if mode == "retry" else "installation-transfer-error")


# ───────────────────────── Recorrido guiado (sección 06 · APP_OWNER + cliente autorizado) ─────────────────────────
from webapp.services import installation_flow as flow_svc  # noqa: E402


PROFILE_STEM = "04_Modelado_y_Desarrollo"                          # mismo endpoint de perfiles de clientes que Assessment/Catalog


def _origin(request: Request) -> str:
    """Pantalla del Catálogo desde la que se abrió la sección (``HX-Current-URL``), SOLO como ruta local: «Volver» regresa ahí, con su panel."""
    from urllib.parse import urlsplit
    raw = request.headers.get("HX-Current-URL") or request.query_params.get("back") or ""
    u = urlsplit(raw)
    if u.netloc and u.netloc != request.url.netloc:
        return ""
    if u.path.startswith("/catalog/flow/installation"):                # dentro de la propia página: su origen viaja en ``back``
        from urllib.parse import parse_qs
        u = urlsplit((parse_qs(u.query).get("back") or [request.query_params.get("back") or ""])[0])
    from urllib.parse import parse_qsl, urlencode as _ue
    q = _ue([(k, x) for k, x in parse_qsl(u.query, keep_blank_values=True) if k != "detail"])   # sin un «detail» previo: lo agrega «Volver»
    path = (u.path or "") + (("?" + q) if q else "")
    from webapp.safe_redirect import safe_internal_next             # autoridad única de destinos internos
    return path if len(path) <= 1000 and safe_internal_next(path) == path else ""


def _run_render(request: Request, entry, pack: str, n: int, *, iid: str = "", v: dict | None = None, notice: dict | None = None,
                block: dict | None = None, full: bool = False, conn: dict | None = None, spaces: dict | None = None) -> HTMLResponse:
    subj = _subject(entry)
    if subj is None:
        raise HTTPException(404, "El flujo no resuelve un modelo terminal")
    client_name, model = subj
    if not _can_view(request, client_name):
        raise HTTPException(403, "No autorizado")
    vh_client = ia.client_from_config()
    package, rights, held, foreign, past = None, ia.rights_state(None), None, False, []
    allowed = {}
    new_base = str(request.query_params.get("new") or "").strip()
    new_base = new_base if re.fullmatch(r"ins_[0-9a-z]{1,28}", new_base) else ""
    known_iid = iid                                                 # la instalación que se intentó leer, aunque el servicio no la devuelva
    try:
        allowed = flow_svc.allowed_supplies(client_name, model)
        package = flow_svc.package_for(allowed, entry.entry_id)
        if vh_client is not None:
            if v is None and iid:
                try:
                    v = flow_svc.view(vh_client, iid, memo=_memo(request))
                except flow_svc.FlowError as exc:
                    # Indisponibilidad al leer una instalación CONOCIDA: se conserva su iid, no se lista ni se ofrece crear, no se sigue
                    # consultando (sin polling); queda un reintento manual. Nunca se interpreta como ausencia.
                    if flow_svc.held_on_read(exc):
                        held = {"iid": iid, "code": exc.code, "status": exc.status}
                    raise
            if v is not None and (v.get("supply") or {}).get("supply") not in allowed:
                if v["installation_id"] in flow_svc.remembered(client_name, model):
                    foreign = True                                  # instalación anterior de ESTE modelo (otro alcance): se ve, no se opera
                else:
                    v = None
                    raise flow_svc.FlowError("SUPPLY_NOT_IN_SCOPE", "La instalación no corresponde al alcance aprobado de este modelo.")
            if v is None and package and not new_base:
                # Un enlace sin iid (p. ej. un «Instalar» viejo) recupera primero la instalación que el Hub ya referenció para este modelo;
                # si el servicio no responde se conserva esa referencia (sin listar ni ofrecer crear).
                gone = flow_svc.abandoned(client_name, model)          # abandonadas: solo historial
                try:
                    v, _missing = flow_svc.recover(vh_client, [k for k in flow_svc.remembered(client_name, model) if k not in gone], allowed,
                                                   memo=_memo(request))
                except flow_svc.FlowError as exc:
                    known_iid = getattr(exc, "iid", None) or ""
                    if known_iid and flow_svc.held_on_read(exc):
                        held = {"iid": known_iid, "code": exc.code, "status": exc.status}
                    raise
            if v is None and package and not new_base:
                existing = [e for e in flow_svc.installations(vh_client, {package["supply_id"]: package}, memo=_memo(request))
                            if e["installation_id"] not in flow_svc.abandoned(client_name, model)]
                if existing:                                        # recuperar: la instalación de este paquete ya existe ⇒ se retoma, nunca otra
                    v = flow_svc.view(vh_client, existing[0]["installation_id"])
            if v is None and package:
                listing = ia.list_supplies(vh_client)
                got = next((x for x in listing["supplies"] if x["supply_id"] == package["supply_id"]), None)
                package = {**package, "received": (got is not None) if listing["state"] == ia.PKG_ACCESSIBLE else None,   # None = no se pudo leer
                           "space": (got or {}).get("space")}   # espacio de origen, del servicio
                rights = ia.rights_state(listing.get("rights")) if listing.get("rights") is not None else rights
            elif v is not None:
                rights = flow_svc.rights_of(v)
    except flow_svc.FlowError as exc:
        block = block or {"code": exc.code, "text": str(exc), "service": exc.blocked}
    conn_proposed = False
    if v is not None:
        act_ = getattr(request.state, "inst_action", "") if request.method == "POST" else ""
        who = (auth_service.session_user(request) or {}).get("name") if act_ else None   # persona del Hub (el servicio no la registra)
        flow_svc.remember(client_name, model, v["installation_id"], v.get("created_at"),
                          created_by=who if (act_ == "create" or getattr(request.state, "inst_created", False)) else None,
                          installed_by=who if act_ == "approve_run" and not block and flow_svc.stage(v)["id"] in ("running", "result") else None)
        if flow_svc.stage(v)["id"] == "running" and not foreign:    # aviso global de operaciones (como Assessment y Catálogo); idempotente
            from webapp.services import datasphere_assessment_service as asd
            from webapp.services import installation_operations as iops
            iops.track(asd.owner_email(request), v["installation_id"], client=client_name, model=model,
                       space=(v.get("destination") or {}).get("space"), pack=pack,
                       page_url="/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, "iid": v["installation_id"]}))
        if vh_client is not None and not v.get("operation"):           # también en la preparación y tras cada paso (sin polling en curso)
            past = flow_svc.history(vh_client, client_name, model, allowed, v["installation_id"], memo=_memo(request))
        # La referencia (no secreta) de la conexión distingue la ACEPTADA (la que el servicio acreditó leyendo el destino) de la PROPUESTA.
        # Una lectura del destino que se inicia con una conexión (crear, leer espacios, elegir espacio, releer, ampliar) solo la PROPONE: el
        # retorno de esa operación asíncrona no prueba nada. La acepta la vista del servicio cuando acredita una lectura hecha con su identidad
        # (``read_by``) y la descarta si esa lectura falla. Aprobar, iniciar o reanudar la USAN y nunca la reemplazan: otra conexión ahí la
        # rechaza el servicio antes de aprobar (TARGET_CHANGED · READER_CHANGED) y exige releer el destino.
        reads_target = getattr(request.state, "inst_action", "") in flow_svc.READ_ACTIONS and request.method == "POST"
        if conn and reads_target and not block:
            flow_svc.propose_connection(request, v["installation_id"], conn, ident=getattr(request.state, "inst_reader", None),
                                        label=flow_svc.destination_label(conn, getattr(request.state, "inst_destination", None)),
                                        inv_at=(v.get("inventory") or {}).get("at"))
        settled = flow_svc.settle_connection(request, v["installation_id"], v)
        if settled and settled["state"] == "accepted":
            flow_svc.remember(client_name, model, v["installation_id"], v.get("created_at"), destination=settled.get("label"))
        elif settled and settled["state"] == "rejected":
            flow_svc.drop_secret(request, v["installation_id"])
            notice = notice or {"tone": "error", "text": "La conexión propuesta no se aceptó: la lectura del destino con ella falló"
                                f"{' (' + settled['code'] + ')' if settled.get('code') else ''}. No reemplaza a la conexión anterior."}
        last_ev = (v.get("history") or [{}])[-1]
        if last_ev.get("kind") == "EXECUTION_FAILED_TO_COMPLETE" and any(t in str(last_ev.get("code") or "") for t in ("CREDENTIAL", "AUTH", "TOKEN")):
            flow_svc.drop_secret(request, v["installation_id"])    # secreto renovado rechazado al abrir la sesión OAuth: no se conserva
        stored = flow_svc.load_connection(request, v["installation_id"])
        conn = stored or conn
        conn_proposed = bool(flow_svc.connection_record(request, v["installation_id"])["proposed"])
    labels = _destination_labels(request, client_name, model)
    dest_label = labels.get(v["installation_id"]) if v is not None else None
    dests_url = destinations_url(entry, pack, _origin(request)) if _destination_count(request, client_name, model, labels) > 1 else ""
    if dests_url and past:                                          # con varios destinos, el historial del pie es el de ESTE cliente
        past = [{**r, "destination": labels.get(r["iid"])} for r in past if (labels.get(r["iid"]) or None) == dest_label]
    # Revisión y aprobación = vista propia (como el Workspace): «Iniciar instalación» la pide (?review=1); un intento de aprobar que vuelve sin
    # ejecutar se queda en ella para mostrar el motivo.
    review = request.query_params.get("review") == "1" or (request.method == "POST" and getattr(request.state, "inst_action", "") == "approve_run")
    shell = {}
    if full:
        from webapp.routers.governed_updates import _shell
        from webapp.services import assessment_presenter as ap
        try:                                                        # MISMO título que el detalle del Catálogo (nombre de negocio del modelo terminal)
            title, _tech = ap.flow_heading(entry, ap.header_for(entry, pack))
        except Exception:                                           # noqa: BLE001 — sin título resoluble: el identificador técnico
            title = None
        shell = {**_shell(request, auth_service.session_user(request), pack), "model_title": title if title and title != ap.NO_TERMINAL_TITLE else None}
    removable = v["installation_id"] if v is not None else (known_iid if block and known_iid in flow_svc.remembered(client_name, model) else "")
    st, run = flow_svc.stage(v), None
    if vh_client is not None and v is not None and st["id"] in ("running", "result"):     # misma vista elegida antes y después de terminar
        qp = request.query_params
        paging = dict(view_mode=qp.get("view") or "artifacts", page=qp.get("pg") or 1, size=qp.get("rows"), base_url="/catalog/flow/installation/run",
                      params={"flow": entry.entry_id, "pack": pack, "n": n, "iid": v["installation_id"],
                              **({"back": _origin(request)} if _origin(request) else {})})
        run = flow_svc.live(vh_client, v, **paging) if st["id"] == "running" else flow_svc.result(vh_client, v, st["last"], **paging)
    resp = templates.TemplateResponse(
        request=request, name="catalog_installation_page.html" if full else "partials/catalog_installation_run.html",
        context={**shell, "flow": entry.entry_id, "pack": pack, "n": n, "client": client_name, "model": model, "v": v, "package": package,
                 "stage": st, "run": run, "elapsed_ms": flow_svc.elapsed_ms(v), "clock": flow_svc.clock,
                 "state_labels": flow_svc.LIVE_STATE_LABEL if st["id"] == "running" else flow_svc.STATE_LABEL, "op_labels": flow_svc.OP_LABEL,
                 "family_labels": flow_svc.FAMILY_LABEL, "attention_states": flow_svc.ATTENTION,
                 "duration": flow_svc.duration, "summary": flow_svc.summary(v), "rights": rights, "configured": vh_client is not None,
                 "notice": notice, "block": block, "conn_proposed": conn_proposed,
                 "secret_held": bool(v is not None and (conn or {}).get("host") and flow_svc.secret_held(request, v["installation_id"], conn)), "simulated": ia.simulated(), "review": review, "held": held, "conn": conn or {}, "spaces": spaces,
                 "steps": flow_svc.steps(v, spaces), "origin_url": _origin(request),
                 "removable": removable, "foreign": foreign, "past": past, "new_base": new_base, "catalog_actions": flow_svc.CATALOG_ACTIONS,
                 **_expansion_urls(request, entry, pack, v, st),
                 "full_page": full, "destination_label": dest_label, "destinations_url": dests_url,
                 "unknown_destination": flow_svc.UNKNOWN_DESTINATION,
                 "new_url": (("/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, "new": v["installation_id"],
                                                                               **({"back": _origin(request)} if _origin(request) else {})}))
                             if v is not None and (foreign or (st["id"] == "result" and (st.get("last") or {}).get("outcome") in
                                                               ("COMPLETED", "FAILED", "PARTIAL", "INDETERMINATE", "REFUSED"))) else None),
                 "scope_label": flow_svc.SCOPE_LABEL, "scope_sub": flow_svc.SCOPE_SUB, "plan_counts": flow_svc.plan_counts,
                 "focus_step": {"scope": "scope", "naming": "scope", "spaces": "space"}.get(
                     getattr(request.state, "inst_action", "") if request.method == "POST" else "", ""),
                 "profiles_url": profiles.selector_url(PROFILE_STEM, access.is_owner_user(auth_service.session_user(request)))})
    if v and not full:                                              # la URL de la página conserva la identidad: recargar o volver retoma ESTA instalación
        resp.headers["HX-Push-Url"] = "/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, "iid": v["installation_id"],
                                                                                       **({"back": _origin(request)} if _origin(request) else {}),
                                                                                       **({"review": "1"} if review else {})})
    return resp


def _resume_url(request: Request, flow: str, pack: str, iid: str) -> str:
    """URL de la página propia que retoma ESTA instalación (identidad + origen de «Volver»)."""
    q = {"flow": flow, "pack": pack, **({"iid": iid} if iid.startswith("ins_") else {}),
         **({"destinos": "1"} if not iid.startswith("ins_") and request.query_params.get("destinos") == "1" else {})}
    if _origin(request):
        q["back"] = _origin(request)
    return "/catalog/flow/installation/page?" + urlencode(q)


def _session_lost(request: Request, flow: str, pack: str, iid: str):
    """Sin sesión: la página propia pide ingresar y vuelve a la misma instalación; un fragmento (polling o acción) se REEMPLAZA por el aviso
    (200 para que htmx lo pinte y el polling termine) y la acción NO se ejecuta. Nunca se pierde el iid ni se repite un inicio."""
    resume = _resume_url(request, flow, pack, iid)
    if not request.headers.get("HX-Request"):
        return RedirectResponse("/?" + urlencode({"pack": pack, "next": resume}) + "#acceso", status_code=307)
    login = "/?" + urlencode({"pack": pack, "next": resume}) + "#acceso"
    resp = templates.TemplateResponse(request=request, name="partials/catalog_installation_session.html",
                                      context={"iid": iid if iid.startswith("ins_") else "", "login_url": login})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/catalog/flow/installation/run", response_class=HTMLResponse, include_in_schema=False)
def installation_run(request: Request, flow: str = "", iid: str = "", pack: str = Query(DEFAULT_PACK), n: int = Query(0, ge=0, le=99)):
    user = auth_service.session_user(request)
    if not user:
        return _session_lost(request, flow, pack, iid)
    entry = _entry_or_404(flow)
    subj = _subject(entry)
    if subj is None or not access.is_owner_user(user):
        raise HTTPException(403, "No autorizado")
    if iid in flow_svc.deleted(*subj):                              # eliminada mientras otra pestaña la seguía: sale de ella
        return HTMLResponse("", headers={"HX-Redirect": destinations_url(entry, pack, _origin(request))})
    return _run_render(request, entry, pack, n, iid=iid)


@router.get("/catalog/flow/installation/page", response_class=HTMLResponse, include_in_schema=False)
def installation_page(request: Request, flow: str = "", iid: str = "", pack: str = Query(DEFAULT_PACK)):
    """Página PROPIA del recorrido (no reemplaza la sección 06). Mismas puertas: sesión + APP_OWNER + cliente autorizado (``_can_view``)."""
    user = auth_service.session_user(request)
    if not user:
        return _session_lost(request, flow, pack, iid)
    entry = _entry_or_404(flow)
    if _subject(entry) is None or not access.is_owner_user(user):
        raise HTTPException(403, "No autorizado")
    if request.query_params.get("destinos") == "1" and not iid:
        return _destinations_render(request, entry, pack)
    if iid and iid in flow_svc.deleted(*_subject(entry)):           # enlace viejo a una eliminada del Hub
        return RedirectResponse(destinations_url(entry, pack, _origin(request)), status_code=303)
    return _run_render(request, entry, pack, 1, iid=iid if iid.startswith("ins_") else "", full=True)


def _catalog_url(entry, pack: str, back: str) -> str:
    """El detalle del flujo en su pantalla de origen (mismo destino que «← Volver»)."""
    flow_url = "/catalog/flow?" + urlencode({"flow": entry.entry_id, "pack": pack})
    return back + ("&" if "?" in back else "?") + urlencode({"detail": flow_url}) if back.startswith("/modules/") else (back or flow_url)


@router.post("/catalog/flow/installation/delete", response_class=HTMLResponse, include_in_schema=False)
def installation_delete(request: Request, flow: str = Form(""), pack: str = Form(DEFAULT_PACK), iids: str = Form(""), current: str = Form(""),
                        back: str = Form("")):
    """Elimina del Hub las instalaciones indicadas. Éxito: vuelve a la instalación abierta (si sigue) o a «Destinos»; rechazo: aviso, sin cambios."""
    entry = _entry_or_404(flow)
    subj = _subject(entry)
    if subj is None:
        raise HTTPException(404, "El flujo no resuelve un modelo terminal")
    _authorize_owner_write(request, subj[0])
    if not _can_view(request, subj[0]):
        raise HTTPException(403, "No autorizado")
    from webapp.safe_redirect import safe_internal_next
    back = back if back and safe_internal_next(back) == back else ""
    picked = [i for i in iids.split(",") if i]
    try:
        vh_client = ia.client_from_config()
        if vh_client is None:
            raise flow_svc.FlowError("NOT_CONFIGURED", "El Hub no tiene configurado el servicio de instalación.")
        if len(picked) > 50 or any(not re.fullmatch(r"ins_[0-9a-z]{1,28}", i) for i in picked):
            raise flow_svc.FlowError("INSTALLATION_NOT_FOUND", "La instalación ya no figura en este modelo. Volvé a cargar la página.")
        flow_svc.delete(vh_client, *subj, picked, (auth_service.session_user(request) or {}).get("name"))
    except flow_svc.FlowError as exc:
        return HTMLResponse("", headers={"HX-Reswap": "none", "HX-Trigger": json.dumps({"dw-busy-result": {"tone": "warn", "text": str(exc)}})})
    for iid in picked:
        flow_svc.drop_secret(request, iid)
    stay = current if current in flow_svc.remembered(*subj) else ""
    url = ("/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, "iid": stay, **({"back": back} if back else {})})
           if stay else destinations_url(entry, pack, back))
    return HTMLResponse("", headers={"HX-Redirect": url})


def _destinations_render(request: Request, entry, pack: str) -> HTMLResponse:
    """Vista «Destinos»: una fila por cliente de destino con su instalación más reciente (misma tabla y estados del historial del modelo).
    Usa la MISMA lectura del historial (sin consultas nuevas al servicio). Con un solo destino, va directo a su instalación."""
    subj = _subject(entry)
    client_name, model = subj
    if not _can_view(request, client_name):
        raise HTTPException(403, "No autorizado")
    vh_client, back = ia.client_from_config(), _origin(request)
    labels = _destination_labels(request, client_name, model)
    past, block = [], None
    try:
        allowed = flow_svc.allowed_supplies(client_name, model)
        if vh_client is None:
            raise flow_svc.FlowError("NOT_CONFIGURED", "El Hub no tiene configurado el servicio de instalación.")
        who = flow_svc.people(client_name, model)
        past = [{**r, "destination": labels.get(r["iid"]), **who.get(r["iid"], {})}
                for r in flow_svc.history(vh_client, client_name, model, allowed, None, memo=_memo(request))]
    except flow_svc.FlowError as exc:
        block = {"code": exc.code, "text": str(exc), "service": exc.blocked}
    groups = flow_svc.destination_groups(past)
    if not groups and not block:                                     # sin instalaciones (p. ej. se eliminó la última): vuelve al Catálogo
        return RedirectResponse(_catalog_url(entry, pack, back), status_code=303)
    if len(groups) == 1 and not block and groups[0]["latest"]["state"] != "unavailable":                               # un único destino: su instalación, sin un paso intermedio
        q = {"flow": entry.entry_id, "pack": pack, "iid": groups[0]["latest"]["iid"], **({"back": back} if back else {})}
        return RedirectResponse("/catalog/flow/installation/page?" + urlencode(q), status_code=303)
    from webapp.routers.governed_updates import _shell
    from webapp.services import assessment_presenter as ap
    try:
        title, _tech = ap.flow_heading(entry, ap.header_for(entry, pack))
    except Exception:                                               # noqa: BLE001
        title = None
    act = install_action(request, entry, pack) or {}
    resp = templates.TemplateResponse(
        request=request, name="catalog_installation_page.html",
        context={**_shell(request, auth_service.session_user(request), pack),
                 "model_title": title if title and title != ap.NO_TERMINAL_TITLE else None,
                 "flow": entry.entry_id, "pack": pack, "n": 1, "client": client_name, "model": model, "v": None, "foreign": False, "stage": {},
                 "origin_url": back, "destinations": groups, "block": block,
                 "new_url": act.get("new_url") or (act.get("url") if act.get("state") == "none" and act.get("ready") else None),
                 "unknown_destination": flow_svc.UNKNOWN_DESTINATION,
                 "page_url_base": "/catalog/flow/installation/page?" + urlencode({"flow": entry.entry_id, "pack": pack, **({"back": back} if back else {})})})
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _expansion_urls(request: Request, entry, pack: str, v: dict | None, st: dict) -> dict:
    """Ampliación: la instalación COMPLETADA ofrece «Agregar componentes» (``add_url``); con ``add=1`` se muestra la preparación enfocada
    (``add_mode``) y «Cancelar ampliación» vuelve a la instalación completada (``completed_url``) sin persistir nada."""
    rv = (v or {}).get("revision") or {}
    done = st.get("id") == "result" and rv.get("can_add_components") and ((st.get("last") or {}).get("outcome") == "COMPLETED" or st.get("closed"))
    if not v or not done:
        return {"add_mode": False, "add_url": None, "completed_url": None}
    q = {"flow": entry.entry_id, "pack": pack, "iid": v["installation_id"], **({"back": _origin(request)} if _origin(request) else {})}
    base = "/catalog/flow/installation/page?" + urlencode(q)
    return {"add_mode": str(request.query_params.get("add") or "") == "1", "add_url": base + "&add=1", "completed_url": base}


@router.post("/catalog/flow/installation/run", response_class=HTMLResponse, include_in_schema=False)
async def installation_run_act(request: Request):
    """UNA acción del recorrido (crear · Space · inventario · ubicación · decisión · aprobar · ejecutar · reanudar · detener). La conexión SAP llega
    en el formulario del dueño, se reenvía al servicio en esta misma solicitud y se descarta: nunca se guarda ni vuelve a la plantilla."""
    raw_form = await request.form()
    form = dict(raw_form)
    if not auth_service.session_user(request):                             # sin sesión: la acción NO se ejecuta; aviso con retorno al mismo iid
        return _session_lost(request, str(form.get("flow") or ""), str(form.get("pack") or DEFAULT_PACK), str(form.get("iid") or ""))
    picked = [str(x) for x in raw_form.getlist("items")]                    # selección por objeto (casillas múltiples)
    entry = _entry_or_404(str(form.get("flow") or ""))
    subj = _subject(entry)
    if subj is None:
        raise HTTPException(404, "El flujo no resuelve un modelo terminal")
    _authorize_owner_write(request, subj[0])
    if str(form.get("iid") or "") in flow_svc.deleted(*subj):       # eliminada en otra pestaña: no se opera
        return HTMLResponse("", headers={"HX-Redirect": destinations_url(entry, str(form.get("pack") or DEFAULT_PACK), _origin(request))})
    pack, n = str(form.get("pack") or DEFAULT_PACK), int(form.get("n") or 0) if str(form.get("n") or "0").isdigit() else 0
    vh_client = ia.client_from_config()
    v, block, iid, conn, data, spaces = None, None, str(form.get("iid") or ""), {}, {}, None
    try:
        if vh_client is None:
            raise flow_svc.FlowError("NOT_CONFIGURED", "El Hub no tiene configurado el servicio de instalación.")
        data = {k: str(x) for k, x in form.items()}
        data["items"] = "\n".join(picked)
        if iid and not data.get("conn_change") and not data.get("profile_id") and not data.get("host"):   # conexión ya elegida para ESTA instalación:
            data.update({("datasphere_client_id" if k == "client_id" else k): x   # el secreto manual nunca se guarda y se vuelve a pedir
                         for k, x in flow_svc.load_connection(request, iid).items()})
        if data.get("conn_change") or data.get("profile_id"):
            flow_svc.drop_secret(request, iid or None)                 # reemplazar conexión (o usar un perfil): la custodia anterior no vale
        elif iid and data.get("host") and not data.get("datasphere_client_secret"):
            held = flow_svc.held_secret(request, iid, data)            # misma conexión vigente en esta sesión: no se vuelve a pedir el secret
            if held:
                data["datasphere_client_secret"] = held
            else:
                data["_secret_missing"] = "1"
        conn = flow_svc.public_connection(data)
        action, allowed = str(form.get("action") or ""), flow_svc.allowed_supplies(*subj)
        request.state.inst_action = action
        if action in flow_svc.READ_ACTIONS:                         # huella no secreta de quien va a leer: la que el servicio debe acreditar
            request.state.inst_reader = flow_svc.reader_of(data, resolve_profile=profiles.resolve)
        if action == "spaces":                                      # lectura de Spaces del tenant con la conexión del miembro (sin crear nada)
            c = flow_svc.connection_from(data, resolve_profile=profiles.resolve)
            if c is None:
                raise flow_svc.FlowError("CREDENTIALS_REQUIRED", flow_svc.BLOCKS["CREDENTIALS_REQUIRED"])
            cur = flow_svc.view(vh_client, iid, memo=_memo(request)) if iid else None
            pkg = flow_svc.package_for(allowed, entry.entry_id) or {}
            if cur is None and pkg:                                 # conectar crea la instalación (sin espacio): el alcance ya se puede elegir
                # Recuperación OBLIGATORIA antes de crear (una sola lectura del listado en toda la solicitud; si es incierto, no se crea).
                existing = [e for e in flow_svc.installations(vh_client, {pkg["supply_id"]: pkg}, memo=_memo(request))
                            if e["installation_id"] not in flow_svc.abandoned(*subj)]   # una abandonada nunca se retoma sola
                fresh = str(data.get("new_base") or "")              # «Nueva instalación» explícita sobre la más reciente que se tenía a la vista
                if existing and existing[0]["installation_id"] != fresh:
                    cur = flow_svc.view(vh_client, existing[0]["installation_id"])
                else:
                    cur = flow_svc.act(vh_client, allowed, "create", {**data, "supply_id": pkg["supply_id"], "space": "", "space_pick": ""},
                                       resolve_profile=profiles.resolve, memo=_memo(request))
                    request.state.inst_created = True                # la creó ESTA solicitud: su autor es quien la hizo
                v, iid = cur, cur["installation_id"]
            if not cur and pkg:
                pkg = {**pkg, "space": next((x.get("space") for x in ia.list_supplies(vh_client)["supplies"] if x["supply_id"] == pkg["supply_id"]), None)}
            spaces = flow_svc.list_spaces(vh_client, c, origin=((cur or {}).get("supply") or {}).get("space") or pkg.get("space") or "",
                                          chosen=((cur or {}).get("destination") or {}).get("space") or "", request=request)
            c = None
        elif action == "abandon":
            cur = flow_svc.view(vh_client, iid, memo=_memo(request))
            if flow_svc.stage(cur)["id"] == "running":
                # Ejecución activa: primero la pausa segura existente; se abandona solo cuando el servicio confirma que se detuvo.
                v = cur if cur.get("stop_request") else flow_svc.act(vh_client, allowed, "stop", data, resolve_profile=profiles.resolve, memo=_memo(request))
                request.state.inst_notice = {"tone": "note", "text": "Pedimos la pausa segura: se completa la operación en curso y se detiene. "
                                             "Cuando el servicio confirme que se detuvo, vas a poder abandonarla e iniciar otra."}
            else:
                flow_svc.abandon(*subj, iid)
                flow_svc.drop_secret(request, iid)
                from webapp.safe_redirect import safe_internal_next
                back = str(data.get("back") or "")
                return HTMLResponse("", headers={"HX-Redirect": "/catalog/flow/installation/page?" + urlencode(
                    {"flow": entry.entry_id, "pack": pack, "new": iid, **({"back": back} if back and safe_internal_next(back) == back else {})})})
        elif action == "approve_run":
            v = flow_svc.approve_and_run(vh_client, allowed, data, resolve_profile=profiles.resolve)
        else:
            v = flow_svc.act(vh_client, allowed, action, data, resolve_profile=profiles.resolve, memo=_memo(request),
                             known=flow_svc.remembered(*subj))
        # el Client Secret ingresado (al leer el destino, o al aprobar/iniciar/reanudar, que también lo usan contra él) queda SOLO en memoria
        # de esta sesión, para no volver a pedirlo en la misma instalación; nunca en disco, HTML, URL ni navegador
        if action in ("create", "spaces", "space", "inventory", "revision", "approve_run", "execute", "resume") \
                and not data.get("profile_id") and data.get("datasphere_client_secret"):
            inv = ((v or {}).get("inventory") or {}).get("code") or ""
            if any(t in inv for t in ("CREDENTIAL", "AUTH", "TOKEN")):
                flow_svc.drop_secret(request, (v or {}).get("installation_id") or iid)   # credenciales rechazadas: no se conservan
            else:
                flow_svc.hold_secret(request, (v or {}).get("installation_id") or iid, data)
    except flow_svc.FlowError as exc:
        block = {"code": exc.code, "text": str(exc), "service": exc.blocked}
        if exc.code in flow_svc.REREAD_CODES[:-1] and iid and (data.get("conn_change") or data.get("profile_id")):
            # otra conexión rechazada ANTES de aprobar o ejecutar: queda PROPUESTA (no aceptada) para releer el destino con ella; su secreto,
            # solo en memoria de esta sesión. La referencia aceptada no cambia hasta que el servicio acredite esa lectura.
            flow_svc.propose_connection(request, iid, conn, ident=flow_svc.reader_of(data, resolve_profile=profiles.resolve),
                                        label=flow_svc.destination_label(conn, data.get("_destination_label")))
            if not data.get("profile_id") and data.get("datasphere_client_secret"):
                flow_svc.hold_secret(request, iid, data)
        if any(t in exc.code for t in ("CREDENTIAL", "AUTH", "TOKEN", "INVALID_CONNECTION")):
            flow_svc.drop_secret(request, iid or None)
            if data.get("_secret_missing"):                         # reinicio, otro worker o sesión nueva: reconexión segura, mismo iid
                block = {"code": "RECONNECT_REQUIRED", "service": False,
                         "text": "La conexión manual ya no está disponible en este servidor (sesión nueva, reinicio o vencimiento). "
                                 "Ingresá de nuevo el Client Secret: seguís en la misma instalación."}
    finally:
        request.state.inst_destination = data.get("_destination_label")   # etiqueta NO secreta del perfil usado (vista «Destinos»)
        form.clear()                                                # la conexión (con su secret) no sobrevive a la solicitud
        data.clear()
    return _run_render(request, entry, pack, n, iid=(v or {}).get("installation_id") or iid, v=v, block=block, conn=conn, spaces=spaces,
                       notice=getattr(request.state, "inst_notice", None))
