"""installation_flow.py — Recorrido guiado de Installation desde el Catálogo (sección 06). El Hub gobierna QUIÉN y SOBRE QUÉ (APP_OWNER,
cliente autorizado, alcance aprobado y paquetes transferidos bajo ese alcance); el servicio de instalación conserva planificación, hashes,
aprobación técnica, ejecución, custodia y medición. Aquí no se calcula nada de eso: se lee la vista que devuelve el servicio y se la presenta.

La conexión SAP de destino (host, URL de token, client id, secret) viaja SOLO en la solicitud del dueño al servidor y del servidor al servicio,
en cada paso que la exige (el servicio nunca hereda una autorización); jamás se guarda, se registra ni vuelve a una plantilla.
Un rechazo del servicio (saldo, servicio no operativo, plan cambiado…) se muestra como bloqueo con su código, sin reintentar ni sortearlo.
"""
from __future__ import annotations

import functools
import re
import threading as _threading

from webapp.services import installation_availability as ia
from webapp.services import installation_binding as ib
from webapp.services import installation_package as ipk
from webapp.services import vanhaus_client as vh

import logging
from pathlib import Path
import time
_log = logging.getLogger(__name__)

CONN_KEYS = ("host", "token_url", "client_id", "client_secret")
SPACE_RE = re.compile(r"^[A-Z0-9_]{1,64}$")
ACTIONS = ("create", "space", "inventory", "location", "decide", "approve", "execute", "resume", "stop", "scope", "naming", "revision", "cancel_revision")
PRESETS = ("FULL", "SEMANTIC_ONLY", "ORCHESTRATION_ONLY")                  # solo para validar la FORMA del pedido; cuáles aplican lo dice el servicio
NAMING = ("ORIGINAL", "SUFFIX")
SOURCE_RE = __import__("re").compile(r"^[A-Za-z0-9_./:]{1,80}$")   # nombre técnico de una fuente del destino
# Homologación con el destino REAL (``INSTALLATION_HOMOLOGATION_READ_ONLY=1``): solo lecturas SAP. Nada que apruebe, escriba en el destino o
# consuma unidades: el Hub lo rechaza antes de llamar al servicio. Por defecto apagado.
WRITES_TARGET = {"approve", "execute", "resume", "stop"}


def read_only() -> bool:
    import os
    return os.environ.get("INSTALLATION_HOMOLOGATION_READ_ONLY", "").strip() == "1"
NEEDS_CONNECTION = {"create", "space", "inventory", "execute", "resume", "revision"}
READ_ACTIONS = ("create", "spaces", "space", "inventory", "revision")   # leen el destino: la conexión usada queda PROPUESTA hasta acreditarse   # «Agregar componentes» relee el destino

STEPS = (("package", "Paquete recibido"), ("destination", "Conexión y Space de destino"), ("location", "Ubicación"),
         ("decisions", "Decisiones"), ("review", "Revisión y aprobación del plan"), ("execution", "Ejecución y resultado"))

BLOCKS = {
    "NO_ENTITLEMENT": "La organización no tiene unidades disponibles para ejecutar.",
    "SERVICE_NOT_OPERATIONAL": "El servicio de instalación no admite nuevas ejecuciones por ahora.",
    "SCOPE_NOT_GRANTED": "La credencial de la organización no tiene habilitado el servicio de instalación.",
    "API_KEY_SCOPE_NOT_PERMITTED": "La credencial de la organización no tiene habilitado el servicio de instalación.",
    "CREDENTIAL_INVALID": "El servicio rechazó la credencial de la organización.",
    "CREDENTIALS_REQUIRED": "Falta la conexión al tenant de destino.",
    "INVALID_CONNECTION": "La conexión al tenant de destino está incompleta o no es válida.",
    "SPACE_NOT_RESOLVED": "Falta el Space de destino.",
    "SPACE_NOT_AUTHORIZED": "El Space indicado no está autorizado para este destino.",
    "INSTALLATION_NOT_FOUND": "El servicio no tiene esta instalación para la organización de la credencial vigente: puede ser de otra organización o "
                              "haberse dado de baja. No impide preparar una nueva; si ya no la necesitás, podés eliminarla del Catálogo.",
    "SUPPLY_NOT_FOUND": "El paquete no figura entre los recibidos por la organización.",
    "ALREADY_EXECUTED": "Esta instalación ya se ejecutó. Para continuar, usá la reanudación si corresponde.",
    "APPROVAL_MISSING_OR_INVALID": "El plan no tiene una aprobación vigente.",
    "PLAN_CHANGED_SINCE_READ": "El plan cambió desde que lo revisaste. Volvé a revisarlo antes de aprobar.",
    "PLAN_NOT_APPROVABLE": "El plan todavía no admite aprobación.",
    "PLAN_NOT_EXECUTABLE": "El plan no es ejecutable en este destino.",
    "OPERATION_IN_PROGRESS": "Hay una operación en curso. Esperá a que termine.",
    "INSTALLATION_LOCKED": "La instalación está en ejecución: el plan aprobado ya no admite cambios.",
    "NOTHING_TO_RESUME": "La última ejecución no admite reanudación.",
    "NOT_THE_LAST_EXECUTION": "Solo se puede reanudar la última ejecución.",
    "NO_EXECUTION_RUNNING": "No hay una ejecución en curso para detener.",
    "REVISION_ALREADY_OPEN": "Ya hay una revisión de alcance abierta en esta instalación: completala (aprobar y ejecutar) antes de agregar otros componentes.",
    "NOTHING_TO_ADD": "Lo seleccionado ya está instalado. Elegí al menos un componente que falte.",
    "INSTALLATION_NOT_COMPLETED": "La última ejecución de esta instalación no terminó: reanudala antes de agregar componentes.",
    "INSTALLATION_NOT_EXECUTED": "Esta instalación todavía no se ejecutó: completá su alcance actual antes de agregar componentes.",
    "PACKAGE_CHANGE_NOT_ADDITIVE": "La versión elegida cambia objetos que esta instalación ya tiene: solo una versión que agrega componentes puede ampliarla.",
    "REVISION_DIFFERENCES_PENDING": "Hay diferencias en el destino sobre objetos ya instalados que entran en esta revisión: resolvelas antes de aprobar.",
    "REVISION_KEEPS_IDENTITY": "Una revisión conserva los nombres, el sufijo y el destino de la instalación.",
    "CONSUMPTION_CLASSIFICATION_REQUIRED": "Esta revisión solo vuelve a crear objetos que la instalación ya había creado; su consumo todavía no está definido y no se puede ejecutar.",
    "NO_REVISION_IN_PROGRESS": "No hay una ampliación en curso para cancelar: la instalación ya está completada.",
    "REVISION_SCOPE_MISMATCH": "El plan no contiene todo lo que pediste agregar: no se aprueba ni se ejecuta un alcance distinto. Revisá la selección.",
    "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_REQUEST": "Esa solicitud ya se usó con otra selección: volvé a abrir «Agregar componentes».",
    "INVALID_LOCATION": "La ubicación indicada no es válida.",
    "INVALID_CHOICE": "La opción elegida no es válida para esa decisión.",
    "UNKNOWN_DECISION": "La decisión ya no corresponde al plan vigente.",
    "CONNECTION_INCOMPATIBLE": "La conexión elegida no es compatible.",
    "CONTROL_PLANE_UNAVAILABLE": "El servicio de autorización no está disponible. Probá más tarde.",
    "ENGINE_BUSY": "El servicio de instalación está ocupado. Probá más tarde.",
}


class FlowError(Exception):
    """Rechazo para mostrar al dueño. ``code`` = código del servicio (o del Hub); ``blocked`` = lo devolvió el servicio (no se sortea)."""

    def __init__(self, code: str, text: str, *, blocked: bool = False, status: int | None = None):
        super().__init__(text)
        self.code, self.blocked, self.status = code, blocked, status


def allowed_supplies(client: str, model: str) -> dict[str, dict]:
    """Paquetes que el Hub autoriza instalar para este modelo: los del alcance APROBADO vigente (agrupación transferida o paquete exacto)."""
    cur = ib.read(client, model)
    if cur["state"] != ib.BOUND:
        return {}
    ref = cur["binding"].get("package_ref") or {}
    gone = deleted(client, model)                                   # las eliminadas del Hub no cuentan como instalaciones de este alcance
    if ref.get("supply_id"):
        return {ref["supply_id"]: {"supply_id": ref["supply_id"], "label": ref.get("label") or ref["supply_id"], "entry_id": None, "deleted": gone}}
    t = ipk.latest_transfer(client, model)
    if not t or t.get("binding_event_id") != cur["head"] or t.get("grouping_id") != ref.get("grouping_id"):
        return {}                                                   # sin transferencia de ESTE alcance vigente no hay nada que instalar
    pkgs = t.get("packages") or []
    return {p["supply_id"]: {"supply_id": p["supply_id"], "label": p.get("label") or p.get("root") or p["supply_id"], "entry_id": p.get("entry_id"),
                             "root": p.get("root"), "since": t.get("decided_at"), "deleted": gone} for p in pkgs}


def package_for(allowed: dict[str, dict], entry_id: str) -> dict | None:
    """El paquete aprobado de ESTE modelo del Catálogo (contexto de la página, no un paso): el del miembro, o el único del alcance."""
    own = [p for p in allowed.values() if p.get("entry_id") == entry_id]
    return own[0] if own else (next(iter(allowed.values())) if len(allowed) == 1 else None)


# Nombres del formulario COMPARTIDO de conexión Datasphere (``partials/datasphere_form_fields.html``) → claves del contrato de Installation.
FORM_FIELDS = {"host": "host", "token_url": "token_url", "client_id": "datasphere_client_id", "client_secret": "datasphere_client_secret"}


def connection_from(form: dict, *, resolve_profile=None) -> dict | None:
    """Conexión de destino de ESTA solicitud. Con ``profile_id`` (solo APP_OWNER) el secreto se resuelve en el SERVIDOR desde el perfil del cliente
    (mismo mecanismo de Assessment/Catalog); si no, el formulario manual. Nunca se guarda: vive solo durante la solicitud."""
    pid = (form.get("profile_id") or "").strip()
    if pid:
        prof = resolve_profile(pid, form.get("graph_token") or "") if resolve_profile else None
        if prof is None:
            raise FlowError("PROFILE_UNRESOLVED", "No se pudo resolver el perfil del cliente. Volvé a elegirlo o usá la conexión manual.")
        try:                                                            # etiqueta NO secreta del destino (vista «Destinos»)
            form["_destination_label"] = prof.client
        except Exception:                                               # noqa: BLE001 — formulario inmutable: sin etiqueta
            pass
        return {"host": prof.host, "token_url": prof.token_url, "client_id": prof.client_id, "client_secret": prof.secret}
    c = {k: (form.get(f) or form.get(k) or "").strip() for k, f in FORM_FIELDS.items()}
    if not any(c.values()):
        return None
    if not all(c.values()) or any(len(v) > 2048 for v in c.values()):
        raise FlowError("INVALID_CONNECTION", BLOCKS["INVALID_CONNECTION"])
    return c


def public_connection(form: dict) -> dict:
    """Lo NO secreto de la conexión usada, para no volver a pedirlo en los pasos siguientes de esta visita (nunca el secreto ni el token)."""
    pid = (form.get("profile_id") or "").strip()
    if pid:
        return {"profile_id": pid}
    c = {k: (form.get(FORM_FIELDS[k]) or form.get(k) or "").strip() for k in ("host", "token_url", "client_id")}
    return c if all(c.values()) else {}


def _route(path: str) -> str:
    """Ruta SIN datos: identificadores y nombres de Space reemplazados por su rol (para mensajes y logs)."""
    path = re.sub(r"/installations/ins_[0-9a-z]+", "/installations/{iid}", path)
    path = re.sub(r"/executions/[A-Za-z0-9_-]+", "/executions/{eid}", path)
    return re.sub(r"/spaces/[A-Za-z0-9_]+", "/spaces/{space}", path)


# Fallas SIN código del servicio: se dice qué pasó (no se presentan como un rechazo del servicio).
_NO_CODE = {
    vh.TIMEOUT_ERROR: "El servicio de instalación no respondió a tiempo",
    vh.TRANSPORT_ERROR: "No se pudo conectar con el servicio de instalación",
    vh.TLS_ERROR: "No se pudo establecer una conexión segura con el servicio de instalación",
    vh.REDIRECT_REFUSED: "El servicio de instalación respondió con una redirección, que el Hub no sigue",
    vh.UNAUTHORIZED: "El servicio de instalación rechazó la credencial de la organización",
    vh.RESPONSE_INVALID: "El servicio de instalación devolvió una respuesta que no se puede leer",
}
BLOCKS["BODY_TOO_LARGE"] = ("El servicio de instalación no pudo completar la respuesta: su registro comercial rechazó el tamaño de la vista de la "
                            "instalación (BODY_TOO_LARGE). La instalación se conserva y un cambio recién enviado puede haber quedado guardado; "
                            "no lo repitas sin volver a leer su estado.")


def _call(client: vh.InstallationClient, method: str, path: str, body: dict | None = None) -> dict:
    import time
    from datetime import datetime, timezone
    started, t0 = datetime.now(timezone.utc), time.monotonic()
    try:
        return client.flow(method, path, body)
    except vh.VanHausError as e:
        code, route = e.service_code or e.code, f"{method} {_route(path)}"
        # Diagnóstico saneado: hora UTC, duración, método, ruta sin datos, estado, código y FORMA del cuerpo (nunca cuerpo, conexión ni clave).
        _log.warning("installation_flow failure at=%s elapsed_ms=%d request=%s http=%s code=%s service_code=%s body_shape=%s reason=%s",
                     started.strftime("%Y-%m-%dT%H:%M:%SZ"), (time.monotonic() - t0) * 1000, route, e.http_status, e.code, e.service_code,
                     e.body_shape, e.reason)
        if e.service_code:
            text = BLOCKS.get(code, f"El servicio de instalación rechazó la operación ({code}).")
        elif e.code == vh.HTTP_ERROR:
            text = (f"El servicio de instalación respondió HTTP {e.http_status} sin código de servicio en {route}"
                    f"{' (la ruta no existe en ese servicio)' if e.http_status in (404, 405) else ''}.")
        else:
            text = f"{_NO_CODE.get(e.code, 'Falla de integración con el servicio de instalación')} ({route})."
        raise FlowError(code, text, blocked=e.service_code is not None, status=e.http_status) from None


def view(client: vh.InstallationClient, iid: str, *, memo: dict | None = None) -> dict:
    """Vista de UNA instalación. Con ``memo`` (una solicitud del Hub): se lee una sola vez y su FALLA también se recuerda (sin reintentos)."""
    key = ("view", iid)
    if memo is not None and key in memo:
        got = memo[key]
        if isinstance(got, FlowError):
            raise got
        return got
    try:
        out = _call(client, "GET", f"/installations/{iid}")
    except FlowError as exc:
        if memo is not None:
            memo[key] = exc
        raise
    if memo is not None:
        memo[key] = out
    return out


def _supplies_failure(status: int | None) -> FlowError:
    return FlowError("SUPPLIES_UNCERTAIN", "No se pudo confirmar que el servicio de instalación haya recibido el paquete; no se crea la "
                                           "instalación. Volvé a intentarlo cuando el servicio responda.", status=status)


def note_supplies(memo: dict, listing: dict | None) -> None:
    """Deja en ``memo`` los paquetes YA leídos en esta solicitud (también su falla): el panel y la acción evalúan la MISMA lectura."""
    if listing is not None and "supplies" not in memo:
        memo["supplies"] = ({s["supply_id"] for s in listing["supplies"]} if listing["state"] == "ACCESSIBLE"
                            else _supplies_failure(listing.get("http_status")))


def received(client: vh.InstallationClient, sid: str, *, memo: dict | None = None) -> None:
    """El paquete ``sid`` figura en ``GET /supplies`` de la organización de la clave. Fail-closed: si no figura, o la lectura falla, no se crea
    (una creación sobre un paquete no recibido solo puede fallar en el servicio y no aporta nada). UNA lectura por solicitud (``memo``)."""
    if memo is not None and "supplies" in memo:
        listed = memo["supplies"]
        if isinstance(listed, FlowError):
            raise listed
    else:
        t0 = time.monotonic()
        try:
            listed = {s["supply_id"] for s in client.supplies()}
        except vh.VanHausError as exc:
            _log.warning("installation_flow failure at=GET /supplies elapsed_ms=%d http=%s code=%s service_code=%s",
                         round((time.monotonic() - t0) * 1000), exc.http_status, exc.code, exc.service_code)
            raise _supplies_failure(exc.http_status) from None
        if memo is not None:
            memo["supplies"] = listed
    if sid not in listed:
        raise FlowError("SUPPLY_NOT_RECEIVED", "El servicio de instalación todavía no tiene este paquete: la transferencia autorizada no figura "
                                               "como recibida. Reintentá la transferencia desde el Catálogo antes de instalar.")


# Respuesta que el servicio no pudo completar DESPUÉS de leer o guardar la instalación (su registro comercial rechazó el tamaño de la vista).
# No es ausencia ni rechazo de la operación: la instalación se conserva y un cambio recién enviado puede haber quedado guardado.
INCOMPLETE_RESPONSE_CODES = {"BODY_TOO_LARGE"}


def held_on_read(exc: FlowError) -> bool:
    """Una lectura de una instalación CONOCIDA que falla así conserva su iid, sin polling ni acciones, con reintento manual."""
    return unavailable(exc) or exc.code in INCOMPLETE_RESPONSE_CODES


# Falla de DISPONIBILIDAD (no una respuesta del servicio sobre la instalación): sin estado HTTP (timeout, transporte, TLS), 5xx, o códigos de
# indisponibilidad del servicio. Nunca significa «no existe»: la instalación se conserva y no se crea otra.
UNAVAILABLE_CODES = {vh.TIMEOUT_ERROR, vh.TRANSPORT_ERROR, vh.TLS_ERROR, vh.RESPONSE_INVALID, vh.REDIRECT_REFUSED, vh.ENGINE_BUSY,
                     "CONTROL_PLANE_UNAVAILABLE", "INSTALLATION_CUSTODY_UNAVAILABLE", "INSTALLATIONS_UNCERTAIN", "SUPPLIES_UNCERTAIN"}


def unavailable(exc: FlowError) -> bool:
    return exc.code in UNAVAILABLE_CODES or exc.status is None or exc.status >= 500


def absent(exc: FlowError) -> bool:
    """El servicio RESPONDIÓ que esta instalación no existe para la organización de la credencial vigente (dada de baja o de otra organización).
    Exige el código del servicio: un 404 sin código (ruta, proxy) no acredita ausencia."""
    return exc.status == 404 and exc.code == "INSTALLATION_NOT_FOUND"


def _rows(client: vh.InstallationClient, memo: dict | None = None) -> list[dict]:
    """``GET /installations`` de la organización: UNA lectura por solicitud (``memo``, también su falla)."""
    if memo is not None and "rows" in memo:
        if isinstance(memo["rows"], FlowError):
            raise memo["rows"]
        return memo["rows"]
    try:
        out = _call(client, "GET", "/installations").get("installations") or []
    except FlowError as exc:
        if memo is not None:
            memo["rows"] = exc
        raise
    if memo is not None:
        memo["rows"] = out
    return out


def recover(client: vh.InstallationClient, known: list[str], allowed: dict[str, dict], *, memo: dict | None = None) -> tuple[dict | None, list[str]]:
    """La instalación referenciada más reciente del alcance vigente y las referencias AUSENTES del servicio que se saltearon.

    Una referencia ausente (p. ej. de la organización anterior, tras cambiar la credencial) no es una falla: se saltea, y las siguientes solo se
    leen si el listado de la organización las trae. Cualquier otra falla se propaga con su iid (``exc.iid``): ante la duda nunca se ofrece crear."""
    missing, listed, read = [], None, 0
    for iid in known:
        if listed is not None and iid not in listed:
            missing.append(iid)
            continue
        if read == 3:
            break
        try:
            got = view(client, iid, memo=memo)
        except FlowError as exc:
            if not absent(exc):
                exc.iid = iid
                raise
            missing.append(iid)
            if listed is None:
                listed = {r.get("installation_id") for r in _rows(client, memo)}
            continue
        read += 1
        if (got.get("supply") or {}).get("supply") in allowed:
            return got, missing
    return None, missing


def _utc(value):
    from datetime import datetime, timezone
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def installations(client: vh.InstallationClient, allowed: dict[str, dict], limit: int = 12, *, memo: dict | None = None) -> list[dict]:
    """Instalaciones de la organización sobre paquetes de ESTE alcance (recuperación: recargar, volver o reenviar nunca crea otra).

    UNA lectura del listado por solicitud del Hub (``memo``, también su falla: tras un listado fallido no se vuelve a pedir en la misma
    solicitud). Solo se leen las vistas de filas cuyo rótulo coincide con el de un paquete del alcance (el rótulo sale del mismo documento).
    Si el listado es INCIERTO (una vista candidata falló o hay más candidatas que el tope) se rechaza: ante la duda, nunca se crea otra."""
    if memo is not None and "installations" in memo:
        got = memo["installations"]
        if isinstance(got, FlowError):
            raise got
        return got
    try:
        out = _installations(client, allowed, limit, memo)
    except FlowError as exc:
        if memo is not None:
            memo["installations"] = exc
        raise
    if memo is not None:
        memo["installations"] = out
    return out


def _installations(client: vh.InstallationClient, allowed: dict[str, dict], limit: int, memo: dict | None = None) -> list[dict]:
    rows = _rows(client, memo)
    # Las eliminadas del Hub siguen en el listado del servicio: se descartan ANTES de leerlas (no agotan el tope ni vuelven incierto el listado).
    gone = set().union(*(p.get("deleted") or () for p in allowed.values()))
    rows = [r for r in rows if r.get("installation_id") not in gone]
    # Una instalación creada ANTES de la transferencia autorizada de los paquetes vigentes no puede ser de ellos: el listado solo trae el rótulo
    # (todas las versiones de un modelo comparten «Sales Document Item»), y sin este corte las de paquetes anteriores agotan el tope y el
    # listado queda incierto para siempre. Sin fecha en alguna de las dos puntas no se descarta nada.
    since = [_utc(p.get("since")) for p in allowed.values()]
    if since and all(since):
        from datetime import timedelta
        floor = min(since) - timedelta(minutes=5)                  # margen por diferencia de reloj Hub↔servicio: esas filas se leen igual
        rows = [r for r in rows if (_utc(r.get("created_at")) or floor) >= floor]
    # La identidad del paquete es su supply_id (de la VISTA), nunca el rótulo del listado: el rótulo solo prioriza qué filas leer primero.
    labels = {p.get("label") for p in allowed.values()}
    cands = [r for r in rows if r.get("supply") in labels] + [r for r in rows if r.get("supply") not in labels]
    out, uncertain = [], len(cands) > limit
    for r in cands[:limit]:
        try:
            v = view(client, r["installation_id"])
        except FlowError:
            uncertain = True
            continue
        if (v.get("supply") or {}).get("supply") in allowed:
            out.append({**r, "supply_id": v["supply"]["supply"], "phase": (v.get("guide") or {}).get("phase")})
    if uncertain and not out:
        raise FlowError("INSTALLATIONS_UNCERTAIN", "No se pudo confirmar si ya existe una instalación de este paquete; no se crea otra. "
                                                   "Volvé a intentarlo cuando el servicio responda.")
    return out


def current_executions(v: dict | None) -> list[dict]:
    """Ejecuciones de la revisión de alcance VIGENTE (cada «Agregar componentes» abre una revisión de la MISMA instalación)."""
    if not isinstance(v, dict):
        return []
    rev = ((v.get("revision") or {}).get("number")) or 1
    return [e for e in v.get("executions") or [] if (e.get("revision") or 1) == rev]


def revision_key(iid: str, number: int, items: list[str], supply: str | None) -> str:
    """Clave de idempotencia de «Agregar componentes»: la MISMA selección sobre la misma revisión repite la misma solicitud (recargar,
    reenviar o doble clic nunca abren otra revisión)."""
    import hashlib
    h = hashlib.sha256(("|".join(sorted(items)) + "#" + (supply or "")).encode()).hexdigest()[:16]
    return f"hub-{iid}-r{number + 1}-{h}"


def act(client: vh.InstallationClient, allowed: dict[str, dict], action: str, form: dict, *, resolve_profile=None,
        memo: dict | None = None, known=None) -> dict:
    """Ejecuta UNA acción del recorrido y devuelve la vista resultante del servicio. Valida solo la forma y el gobierno del Hub.
    ``known``: instalaciones que el Hub ya referenció para este modelo (una de una versión anterior puede ampliarse con la vigente)."""
    if action not in ACTIONS:
        raise FlowError("INVALID_ACTION", "Acción no reconocida.")
    if action in WRITES_TARGET and read_only():
        raise FlowError("HOMOLOGATION_READ_ONLY", "Homologación de solo lectura: aprobar, ejecutar, reanudar o detener están deshabilitados en este entorno.")
    conn = connection_from(form, resolve_profile=resolve_profile) if action in NEEDS_CONNECTION else None
    if action in NEEDS_CONNECTION and conn is None:
        raise FlowError("CREDENTIALS_REQUIRED", BLOCKS["CREDENTIALS_REQUIRED"])
    pick = (form.get("space_pick") or "").strip()                    # tarjeta elegida en «Espacio de destino»; «Otro espacio» = nombre técnico indicado
    space = ((form.get("space_other") if pick == "__OTHER__" else pick) or form.get("space") or "").strip().upper()
    if (action == "space" or (action == "create" and space)) and not SPACE_RE.match(space):   # crear sin espacio: queda esperando el espacio
        raise FlowError("SPACE_NOT_RESOLVED", "Indicá el nombre técnico del Space de destino (letras, números y _).")
    if action == "create":
        sid = form.get("supply_id") or ""
        if sid not in allowed:
            raise FlowError("SUPPLY_NOT_IN_SCOPE", "El paquete elegido no pertenece al alcance aprobado de este modelo.")
        existing = installations(client, {sid: allowed[sid]}, memo=memo)  # recargar, volver o reenviar nunca crea otra; listado incierto ⇒ no se crea
        # «Nueva instalación» (acción explícita): solo si la más reciente sigue siendo la que el usuario tenía a la vista (``new_base``). Un
        # reenvío, otra pestaña o un doble clic ya encuentran la nueva y no crean una tercera.
        fresh = (form.get("new_base") or "").strip()
        if existing and not (fresh and existing[0]["installation_id"] == fresh):
            # La instalación de este paquete ya existe: se ABRE (en curso, terminada o lista para «Agregar componentes»); nunca otra ni un
            # bloqueo que obligue a iniciar una nueva para completar su alcance.
            return view(client, existing[0]["installation_id"], memo=memo)
        received(client, sid, memo=memo)                            # solo se crea sobre un paquete que el servicio lista como recibido
        try:
            return _call(client, "POST", "/installations", {"supply": sid, "connection": conn, **({"space": space} if space else {})})
        finally:
            if memo is not None:                                    # intento de creación (incluso incierto): el listado previo ya no vale
                memo.pop("installations", None)
                memo.pop("rows", None)
    iid = form.get("iid") or ""
    current = view(client, iid, memo=memo)                          # gobierno del Hub en CADA paso: el paquete debe ser del alcance aprobado
    p = f"/installations/{iid}"
    if action == "revision":
        # «Agregar componentes» sobre la MISMA instalación: con su paquete vigente o con una versión aprobada de ESTE modelo (el servicio
        # admite solo una versión exclusivamente aditiva). Una instalación de una versión anterior se amplía si el Hub ya la referenció.
        have = (current.get("supply") or {}).get("supply")
        target = (form.get("supply_id") or "").strip() or have
        if target not in allowed or (have not in allowed and iid not in set(known or ())):
            raise FlowError("SUPPLY_NOT_IN_SCOPE", "La instalación no corresponde al alcance aprobado de este modelo.")
        items = [x for x in (form.get("items") or "").split("\n") if x]
        if not items:
            raise FlowError("SCOPE_EMPTY", "Elegí al menos un componente para agregar.")
        rev = ((current.get("revision") or {}).get("number")) or 1
        supply = target if target != have else None
        return _call(client, "POST", p + "/revisions", {"items": items, "idempotency_key": revision_key(iid, rev, items, supply),
                                                        "connection": conn, **({"supply": supply} if supply else {})})
    if (current.get("supply") or {}).get("supply") not in allowed:
        raise FlowError("SUPPLY_NOT_IN_SCOPE", "La instalación no corresponde al alcance aprobado de este modelo.")
    if action == "cancel_revision":                                 # cierra SOLO la ampliación en curso; la instalación completada queda
        return _call(client, "POST", p + "/revision/cancel", {})
    if action == "space":
        return _call(client, "POST", p + "/space", {"space": space, "connection": conn})
    if action == "inventory":
        return _call(client, "POST", p + "/inventory", {"connection": conn})
    if action == "location":
        mode = form.get("mode") or "ROOT"
        body = {"mode": mode}
        if mode == "EXISTING":
            body["folder"] = form.get("folder") or ""
        elif mode == "NEW":
            body["name"] = (form.get("name") or "").strip()
            if form.get("parent"):
                body["parent"] = form["parent"]
        return _call(client, "POST", p + "/location", body)
    if action == "decide":
        key, choice = form.get("key") or "", form.get("choice") or ""
        item = next((i for i in current.get("decisions") or [] if i.get("id") == key), None)
        opts = [o for o in (item or {}).get("options") or [] if isinstance(o, dict)]
        idx = int(choice) if choice.isdigit() else -1
        if item is None or not 0 <= idx < len(opts):
            raise FlowError("INVALID_CHOICE", BLOCKS["INVALID_CHOICE"])
        o = opts[idx]
        if item.get("kind") == "source" and o.get("action") == "SUBSTITUTE":
            # Sustituir la fuente = construcción adaptada (como el Workspace): el nombre en el destino lo indica el dueño y, al confirmar,
            # autoriza la sustitución y declara que la estructura corresponde. Ambas quedan como declaraciones suyas.
            target = (form.get("target") or "").strip()
            if not SOURCE_RE.match(target):
                raise FlowError("SOURCE_TARGET_INVALID", "Indicá el nombre técnico de la fuente en el destino (letras, números y _ . : /).")
            rationale = (form.get("rationale") or "").strip()[:300]
            return _call(client, "POST", p + "/decisions", {"key": key, "choice": {
                "action": "SUBSTITUTE", "target": target, "authorized": True, "structure_declared": True, **({"rationale": rationale} if rationale else {})}})
        if item.get("kind") == "business_name" and o.get("action") == "EDIT":     # nombre de negocio personalizado: el valor lo indica el dueño
            value = (form.get("value") or "").strip()
            if not value or len(value) > 120:
                raise FlowError("BUSINESS_NAME_INVALID", "Indicá el nombre de negocio (hasta 120 caracteres).")
            return _call(client, "POST", p + "/decisions", {"key": key, "choice": {"action": "EDIT", "value": value}})
        return _call(client, "POST", p + "/decisions", {"key": key, "choice": {k: o[k] for k in ("action", "target") if k in o}})
    if action == "scope":                                           # alcance DENTRO del paquete autorizado: el servicio resuelve presets, cierre y validez
        if form.get("preset"):
            if form["preset"] not in PRESETS:
                raise FlowError("INVALID_SCOPE", "Selección de alcance no reconocida.")
            return _call(client, "POST", p + "/scope", {"preset": form["preset"]})
        items = [x for x in (form.get("items") or "").split("\n") if x]
        if not items:
            raise FlowError("SCOPE_EMPTY", "Elegí al menos un objeto.")
        return _call(client, "POST", p + "/scope", {"items": items})
    if action == "naming":
        if form.get("naming") not in NAMING:
            raise FlowError("INVALID_CHOICE", BLOCKS["INVALID_CHOICE"])
        return _call(client, "POST", p + "/decisions", {"key": "naming|identity", "choice": {"action": form["naming"]}})
    if action == "approve":
        if pending_suggestions(view(client, iid, memo=memo)):       # una sugerencia sin confirmar no es una decisión registrada
            raise FlowError("SUGGESTION_NOT_CONFIRMED", "Hay una sugerencia del servicio sin confirmar. Confirmala en su paso antes de aprobar el plan.")
        # con la conexión de la ejecución: el servicio compara destino e identidad técnica con la lectura ANTES de aprobar
        try:
            conn = connection_from(form, resolve_profile=resolve_profile)
        except FlowError:
            conn = None
        return _call(client, "POST", p + "/approve", {"plan_sha256": form.get("plan_sha256") or "", **({"connection": conn} if conn else {})})
    if action == "execute":
        return _call(client, "POST", p + "/execute", {"connection": conn})
    if action == "resume":
        return _call(client, "POST", f"{p}/executions/{form.get('eid') or ''}/resume", {"connection": conn})
    return _call(client, "POST", p + "/stop", {})


def step_states(v: dict | None) -> dict[str, str]:
    """Estado de cada paso (``done`` · ``current`` · ``pending``) leído de la vista del servicio; el Hub no lo deduce de otra fuente."""
    if v is None:
        return {"package": "current", **{k: "pending" for k, _ in STEPS[1:]}}
    inv = (v.get("inventory") or {}).get("state")
    g = v.get("guide") or {}
    ap = (v.get("approval") or {}).get("state")
    execs = current_executions(v)
    dest_ok = inv == "ACQUIRED"
    dec_ok = dest_ok and g.get("phase") in ("READY_FOR_APPROVAL", "NOT_EXECUTABLE")
    s = {"package": "done", "destination": "done" if dest_ok else "current",
         "location": "done" if dest_ok and (v.get("location") or {}).get("resolution", {}).get("state") == "RESOLVED" else ("current" if dest_ok else "pending"),
         "decisions": "done" if dec_ok else ("current" if dest_ok else "pending"),
         "review": "done" if ap == "VALID" or execs else ("current" if dec_ok else "pending"),
         "execution": "done" if execs and execs[-1].get("outcome") == "COMPLETED" else ("current" if ap == "VALID" or execs else "pending")}
    return s


def rights_of(v: dict | None) -> dict:
    return ia.rights_state(v.get("rights")) if isinstance(v, dict) and "rights" in v else ia.rights_state(None)


KIND_GROUP = {"existing": "Objetos existentes", "connection": "Mapeo de conexiones", "external": "Objetos externos", "source": "Fuentes",
              "orchestration": "Orquestación"}


# Rechazos de una ejecución antes de iniciarla: qué significa y cómo se sigue (nunca «reintentar la ejecución» a ciegas).
EXEC_REFUSALS = {
    "TARGET_CHANGED": ("La aprobación liga el destino exacto que se leyó (tenant y espacio). La conexión con la que se inició no corresponde a la "
                       "que leyó el espacio. Volvé a leer el espacio con la conexión con la que vas a instalar: el plan se recompone y se aprueba "
                       "de nuevo."),
}


# Otra conexión ANTES de aprobar o ejecutar (barrera previa del servicio): la lectura anterior y su aprobación dejaron de valer.
REREAD_REQUIRED = {
    "TARGET_CHANGED": "La conexión nueva corresponde a otro destino (tenant o espacio) que el que se leyó.",
    "READER_CHANGED": "La conexión nueva usa otra identidad técnica (client id) que la que leyó el destino; lo leído con la anterior "
                      "(objetos, conexiones y permisos) ya no se puede dar por válido.",
}
REREAD_CODES = (*REREAD_REQUIRED, "DESTINATION_REREAD_REQUIRED")
_REREAD_NEXT = (" La lectura anterior y la aprobación que dependía de ella dejaron de valer: volvé a leer el destino con esta conexión y "
                "revisá el plan nuevo antes de aprobar. No se aplicó ningún cambio en el destino.")
BLOCKS.update({c: t + _REREAD_NEXT for c, t in REREAD_REQUIRED.items()})
BLOCKS["DESTINATION_REREAD_REQUIRED"] = ("Otra conexión anuló la lectura del destino. Volvé a leer el destino y revisá el plan nuevo antes de "
                                         "aprobar. No se aplicó ningún cambio en el destino.")


def unconfirmed(i: dict) -> bool:
    """Sugerencia del servicio (p. ej. la ÚNICA conexión compatible) que el dueño todavía no confirmó: el servicio la aplica al plan, pero no
    es una decisión registrada. El Hub la muestra con su opción y fundamento y la deja pendiente hasta que se confirme (un clic la registra)."""
    return bool(i.get("suggested") or ((i.get("current") or {}).get("origin") == "ENGINE_SUGGESTED"))


def registered(i: dict) -> bool:
    """Decisión REGISTRADA: resuelta por el servicio y elegida (o declarada) por el dueño; nunca una sugerencia sin confirmar."""
    return bool(i.get("resolved")) and not unconfirmed(i)


def derived(i: dict) -> bool:
    """Objeto existente que el servicio resolvió por relación técnica (p. ej. la tabla ``_Delta`` que acompaña a su tabla base): no es una
    decisión propia, sigue a la de su base. Se informa como dependencia, sin tarjeta ni conteo."""
    return i.get("kind") == "existing" and bool(i.get("resolved")) and not i.get("current")


def pending_suggestions(v: dict | None) -> list[dict]:
    return [i for i in (v or {}).get("decisions") or [] if i.get("blocking") and i.get("resolved") and unconfirmed(i)]


def stage(v: dict | None) -> dict:
    """La ÚNICA interacción pertinente ahora (resolución progresiva, como el recorrido de referencia): leída de la vista del servicio."""
    if v is None:
        return {"id": "connect"}
    op, inv, g = v.get("operation"), (v.get("inventory") or {}).get("state"), v.get("guide") or {}
    execs, ap = current_executions(v), (v.get("approval") or {}).get("state")
    if op and op.get("kind") in ("EXECUTE", "RESUME"):
        return {"id": "running", "op": op}
    if op or inv in ("PENDING", "RUNNING"):
        return {"id": "acquiring"}
    ri = (v.get("destination") or {}).get("read_invalidated")
    if ri and not execs:
        # otra conexión anuló la lectura (y la aprobación que dependía de ella): solo una lectura nueva del destino regenera el plan
        return {"id": "reread", "code": ri.get("code"), "at": ri.get("at"), "text": REREAD_REQUIRED.get(ri.get("code"))}
    hist = v.get("history") or []
    last_ev = hist[-1] if hist else {}
    if last_ev.get("kind") == "EXECUTION_FAILED_TO_COMPLETE":
        # El servicio rechazó la ejecución ANTES de crearla (sin execution_id): se muestra el rechazo con su código y nunca se vuelve en silencio
        # al plan ni se ofrece otra ejecución; sale de este estado solo con un evento nuevo (p. ej. volver a leer el espacio).
        code = last_ev.get("code") or "EXECUTION_FAILED_TO_COMPLETE"
        return {"id": "refused", "code": code, "at": last_ev.get("at"), "text": EXEC_REFUSALS.get(code), "last": execs[-1] if execs else None}
    if inv in ("FAILED", "AWAITING_SPACE"):
        return {"id": "destination", "code": (v.get("inventory") or {}).get("code")}
    if execs:
        return {"id": "result", "last": execs[-1]}
    if (v.get("revision") or {}).get("closed"):                     # revisión sin nada que crear: cerrada antes de ejecutar, sin consumo
        return {"id": "result", "last": (v.get("executions") or [None])[-1], "closed": True}
    if ap == "VALID":
        return {"id": "ready"}
    if g.get("next"):
        items = v.get("decisions") or []
        cur = next((i for i in items if i.get("id") == g["next"]), None)
        group = [i for i in items if i.get("blocking") and i.get("kind") == (cur or {}).get("kind")]
        return {"id": "decide", "item": cur, "group": KIND_GROUP.get((cur or {}).get("kind"), "Decisiones"),
                "done": len([i for i in group if i.get("resolved")]), "total": len(group)}
    sug = pending_suggestions(v)
    if sug:                                                         # el servicio ya la aplicó, pero falta que el dueño la confirme
        group = [i for i in v.get("decisions") or [] if i.get("blocking") and i.get("kind") == sug[0].get("kind")]
        return {"id": "decide", "item": sug[0], "group": KIND_GROUP.get(sug[0].get("kind"), "Decisiones"),
                "done": len([i for i in group if registered(i)]), "total": len(group)}
    if g.get("phase") == "READY_FOR_APPROVAL":
        return {"id": "review"}
    return {"id": "blocked", "phase": g.get("phase"), "reasons": g.get("reasons") or g.get("insufficient") or g.get("rejected") or []}


def summary(v: dict | None) -> list[tuple[str, str]]:
    """Lo ya resuelto, en una línea por tema (contexto para el paso actual)."""
    if v is None:
        return []
    out = []
    sc = (v.get("destination") or {}).get("space_choice") or {}
    if (v.get("inventory") or {}).get("state") == "ACQUIRED":
        out.append(("Conexión y Space", f"{sc.get('origin') or '—'} → {(v.get('destination') or {}).get('space') or sc.get('target') or '—'}"
                    f" · {(v.get('destination_inventory') or {}).get('objects', 0)} objetos leídos del destino"))
        loc = (v.get("location") or {}).get("choice") or {"mode": "ROOT"}
        out.append(("Ubicación", {"ROOT": "raíz del Space", "EXISTING": f"carpeta {loc.get('folder')}", "NEW": f"carpeta nueva «{loc.get('name')}»"}[loc["mode"]]))
    items = [i for i in v.get("decisions") or [] if i.get("blocking") and registered(i) and not derived(i)]
    for kind, label in KIND_GROUP.items():
        done = [i for i in items if i.get("kind") == kind]
        if done:
            out.append((label, " · ".join(f"{i['subject']} → {(i.get('current') or {}).get('target') or (i.get('current') or {}).get('action', '')}"
                                          for i in done[:6]) + (f" · y {len(done) - 6} más" if len(done) > 6 else "")))
    ap = v.get("approval") or {}
    if ap.get("state") == "VALID" or v.get("executions"):
        out.append(("Plan aprobado", f"{(v.get('plan') or {}).get('integrity', {}).get('plan_sha256', '')[:12]} · {(v.get('operations') or {}).get('count', '—')} operaciones"))
    return out


# Conexión elegida al conectar: SOLO lo no secreto (perfil o host/token/client id), por sesión e instalación, con el MISMO almacén de contexto
# no sensible de Assessment/Publicación (clave = hash de la cookie de sesión; misma caducidad). Volver o recargar no vuelve a pedirla.
def _conn_path(request, iid: str):
    """Dónde vive la REFERENCIA (no secreta) de la conexión con la que se leyó el destino de esta instalación: por USUARIO e instalación, no por
    cookie de sesión. Así un nuevo ingreso (sesión vencida, logout/login, otro navegador del mismo dueño) conserva la misma conexión y el inicio
    no cambia de destino sin que el usuario lo decida (el servicio rechazaría con TARGET_CHANGED). Nunca guarda secretos ni tokens."""
    import hashlib
    from webapp.services import auth_service
    user = auth_service.session_user(request) or {}
    email = str(user.get("sub") or user.get("email") or "").strip().lower()   # identidad de la sesión (claim `sub` = email)
    if not email or not re.fullmatch(r"ins_[0-9a-z]{1,28}", iid or ""):
        return None
    key = hashlib.sha256(("installation-connection:" + email).encode("utf-8")).hexdigest()[:32]
    # Carpeta PROPIA bajo la base del Hub: no depende de la caché ad hoc de Assessment (que se vacía al arrancar cada proceso y puede no
    # estar disponible), así un reinicio del Hub tampoco cambia la conexión con la que se leyó el destino.
    import config
    return Path(config.BASE_DIR) / config.CATALOG_INSTALLATION_NAME / "connections" / f"{key}-{iid}.json"


_CONN_PUBLIC = ("profile_id", "host", "token_url", "client_id")
READER_CONTRACT = "installation-reader/v1"


def reader_ref(conn: dict | None) -> str | None:
    """Huella NO secreta de la identidad técnica declarada (host + token URL + client id), la MISMA que registra el servicio como ``read_by``
    (``installation-reader/v1``). El secreto no participa: renovarlo para la misma identidad no cambia la huella."""
    c = {k: str((conn or {}).get(k) or (conn or {}).get(FORM_FIELDS.get(k, k)) or "").strip() for k in ("host", "token_url", "client_id")}
    if not all(c.values()):
        return None
    import hashlib
    raw = "|".join((READER_CONTRACT, c["host"].rstrip("/").lower(), c["token_url"].rstrip("/").lower(), c["client_id"]))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def reader_of(form: dict, *, resolve_profile=None) -> str | None:
    """Huella de la conexión de ESTA solicitud (perfil resuelto en el servidor o formulario manual); ``None`` si no se puede derivar."""
    try:
        return reader_ref(connection_from(dict(form), resolve_profile=resolve_profile))
    except FlowError:
        return None


def _conn_rec(request, iid: str) -> tuple:
    """(ruta, registro) de la referencia NO secreta: ``conn`` = conexión ACEPTADA (la que el servicio acreditó leyendo el destino) y
    ``proposed`` = conexión PROPUESTA, en uso hasta que una lectura del servicio la acredite o la rechace. Nunca secretos ni tokens."""
    import json
    import time
    from webapp.services import datasphere_assessment_service as dsa
    path = _conn_path(request, iid)
    if path is None or not path.is_file():
        return path, {}
    rec = json.loads(path.read_text(encoding="utf-8"))
    if time.time() - float(rec.get("created_at", 0)) > dsa.RESULT_TTL_S:
        path.unlink(missing_ok=True)
        from core import remote_store
        remote_store.delete_path(path)                                  # vencida: también fuera del almacén durable
        return path, {}
    return path, rec


def _write_rec(path, rec: dict) -> None:
    import json
    import time
    from core import remote_store                                       # durable: mismo write-through que el resto de lo persistido del Hub
    remote_store.write_through(path, json.dumps({**rec, "created_at": time.time()}))


def _public(conn: dict | None) -> dict:
    return {k: str(conn[k]) for k in _CONN_PUBLIC if (conn or {}).get(k)}


def save_connection(request, iid: str, conn: dict, ident: str | None = None) -> None:
    """Conexión ACEPTADA directamente (sin propuesta pendiente)."""
    try:
        path, rec = _conn_rec(request, iid)
        if path is None or not conn:
            return
        _write_rec(path, {"conn": _public(conn), "ident": ident or reader_ref(conn)})
    except Exception:                                                   # noqa: BLE001 — solo comodidad: sin contexto se vuelve a pedir
        return


def propose_connection(request, iid: str, conn: dict, *, ident: str | None, label: str | None = None, inv_at: str | None = None) -> None:
    """Conexión PROPUESTA (una lectura del destino en curso, u otra conexión que el servicio rechazó antes de aprobar). No reemplaza a la
    aceptada: la reemplaza ``settle_connection`` solo cuando el servicio acredita una lectura hecha con ESTA identidad. Misma identidad que la
    aceptada (p. ej. solo se renovó el secreto) ⇒ no hay nada que proponer."""
    try:
        path, rec = _conn_rec(request, iid)
        if path is None or not conn:
            return
        pub = _public(conn)
        if rec.get("conn") and (ident and ident == (rec.get("ident") or reader_ref(rec["conn"])) or pub == rec["conn"]):
            rec.pop("proposed", None)
        else:
            import time
            rec["proposed"] = {"conn": pub, "ident": ident, "label": label, "inv_at": inv_at, "at": time.time()}
        _write_rec(path, rec)
    except Exception:                                                   # noqa: BLE001
        return


def connection_record(request, iid: str) -> dict:
    try:
        _, rec = _conn_rec(request, iid)
    except Exception:                                                   # noqa: BLE001
        rec = {}
    return {"accepted": rec.get("conn") or {}, "proposed": rec.get("proposed")}


def load_connection(request, iid: str) -> dict:
    """La conexión EN USO para esta instalación: la propuesta mientras está pendiente; si no, la aceptada."""
    try:
        _, rec = _conn_rec(request, iid)
        got = (rec.get("proposed") or {}).get("conn") or rec.get("conn") or {}
        return {k: str(v) for k, v in got.items() if k in _CONN_PUBLIC}
    except Exception:                                                   # noqa: BLE001
        return {}


def settle_connection(request, iid: str, v: dict | None) -> dict | None:
    """Resuelve una conexión propuesta con la vista del SERVICIO (nunca con el mero retorno de una operación asíncrona): se ACEPTA cuando el
    servicio acredita una lectura del destino hecha con su identidad (``read_by``); se RECHAZA cuando esa lectura falla. Mientras tanto sigue
    propuesta. Devuelve ``{"state": "accepted"|"rejected"|"pending", ...}`` o ``None`` si no hay propuesta."""
    try:
        path, rec = _conn_rec(request, iid)
        prop = rec.get("proposed")
        if path is None or not prop or not v:
            return None
        dest, inv = v.get("destination") or {}, v.get("inventory") or {}
        if v.get("operation") or inv.get("state") in ("PENDING", "RUNNING"):
            return {"state": "pending"}
        newer = inv.get("at") and inv.get("at") != prop.get("inv_at")
        if inv.get("state") == "ACQUIRED" and not dest.get("read_invalidated") and (
                (prop.get("ident") and dest.get("read_by") == prop["ident"]) or (not prop.get("ident") and newer)):
            _write_rec(path, {"conn": prop["conn"], "ident": prop.get("ident")})
            return {"state": "accepted", "conn": prop["conn"], "label": prop.get("label")}
        if inv.get("state") == "FAILED" and newer:
            rec.pop("proposed", None)
            _write_rec(path, rec)
            return {"state": "rejected", "code": inv.get("code")}
        return {"state": "pending"}
    except Exception:                                                   # noqa: BLE001
        return None


def _affinity(origin: str, space: str) -> tuple:
    """Orden por afinidad con el Space de origen (nombre técnico): igual > mismo prefijo > tokens en común. Solo ordena; nunca autoriza."""
    o, s = (origin or "").upper(), space.upper()
    shared = len(set(o.split("_")) & set(s.split("_")))
    prefix = len(next((o[:i] for i in range(min(len(o), len(s)), 0, -1) if o[:i] == s[:i]), ""))
    return (s != o, -shared, -prefix, s)


def list_spaces(client: vh.InstallationClient, conn: dict, *, origin: str = "", chosen: str = "", request=None) -> dict:
    """Spaces del tenant con la conexión del miembro (lectura pública coordinada). Si SAP rechaza el listado global, NO se infiere nada:
    el Space ya elegido se verifica con la lectura específica de ese Space y la entrada manual sigue disponible. Con ``request``, el resultado
    de cada lectura se recuerda en memoria para ESTA sesión y ESTA conexión (``_spaces_seen``): no se repiten lecturas SAP de ~10 s."""
    seen = _spaces_seen(request, conn)
    try:
        if seen.get("refused"):
            raise FlowError("SOURCE_AUTHORIZATION_FAILED", "", status=422)
        raw = seen["listed"] if "listed" in seen else _call(client, "POST", "/spaces", {"connection": conn}).get("spaces") or []
        seen["listed"] = raw
        items = [{"space": x["space"], "business_name": x.get("business_name")} for x in raw
                 if isinstance(x, dict) and isinstance(x.get("space"), str) and SPACE_RE.match(x["space"])]
        items.sort(key=lambda x: _affinity(origin, x["space"]))
        return {"state": "LISTED", "spaces": items}
    except FlowError as exc:
        # Rechazo de SAP al listado, o servicio que todavía no publica la lectura coordinada (404/405): nada se infiere; queda la entrada manual.
        if exc.code not in ("SOURCE_AUTHORIZATION_FAILED", "SPACES_LIST_REFUSED", "SAP_FORBIDDEN") and not exc.code.endswith("FORBIDDEN") and exc.status not in (403, 404, 405):
            raise
        seen["refused"] = True
    out = {"state": "REFUSED", "spaces": []}
    if chosen and SPACE_RE.match(chosen):
        acc = chosen in seen.setdefault("verified", set())
        if not acc:
            try:
                acc = _call(client, "POST", f"/spaces/{chosen}", {"connection": conn}).get("accessible") is True   # verificación específica
            except FlowError:
                acc = False
            if acc:
                seen["verified"].add(chosen)
        out["spaces"] = [{"space": chosen, "business_name": None, "access": "VERIFIED" if acc else "NOT_VERIFIED"}]
    return out


def approve_and_run(client: vh.InstallationClient, allowed: dict, form: dict, *, resolve_profile=None) -> dict:
    """«Iniciar instalación»: aprueba el plan EXACTO revisado (``plan_sha256``) y lo ejecuta. Si el plan cambió, el servicio rechaza la aprobación."""
    if read_only():
        raise FlowError("HOMOLOGATION_READ_ONLY", "Homologación de solo lectura: aprobar, ejecutar, reanudar o detener están deshabilitados en este entorno.")
    v = view(client, form.get("iid") or "")
    if (v.get("approval") or {}).get("state") != "VALID":
        act(client, allowed, "approve", form, resolve_profile=resolve_profile)
    return act(client, allowed, "execute", form, resolve_profile=resolve_profile)


# ───────────────────────── Los 7 pasos del recorrido (estructura FIJA; textos homologados del recorrido de referencia) ─────────────────────────
STEP_DEFS = (
    ("scope", "Qué vas a instalar", "Elegí qué parte del modelo querés instalar. El motor completa lo que esa selección necesita para funcionar y te lo muestra."),
    ("space", "Espacio de destino", "Elegí entre los espacios disponibles para instalar, o decinos cuál querés usar indicando su nombre técnico."),
    ("location", "Ubicación en el destino", "Elegí dónde quedan los objetos dentro del espacio: en su raíz, en una carpeta existente o en una carpeta nueva. Cambiar el espacio descarta esta elección."),
    ("connections", "Conexiones", ""),
    ("sources", "Fuentes de datos", "Algunas fuentes de datos del modelo podrían no estar disponibles en tu entorno de destino. Necesitamos que confirmes cómo continuar en cada caso."),
    ("orchestration", "Orquestación", "La Task Chain que estás por instalar orquesta procesos que no forman parte del alcance seleccionado. ¿Cómo querés avanzar?"),
    ("names", "Nombres de negocio", "Algunos nombres de negocio repiten el nombre técnico o se repiten entre objetos. Por defecto se conserva el original; podés aceptar una sugerencia metodológica o personalizarlo."),
)
STEP_KINDS = {"connections": ("connection",), "sources": ("source", "external", "existing"), "orchestration": ("orchestration",), "names": ("business_name",)}
LATER = "Tras elegir el espacio"
NO_DECISIONS_LEAD = {"connections": "El plan no requiere mapear conexiones en este destino.",
                     "sources": "El plan no tiene fuentes de datos ni objetos por confirmar en este destino.",
                     "orchestration": "El plan no incluye orquestación para adaptar en este destino."}


def steps(v: dict | None, spaces: dict | None = None) -> dict:
    """Pasos con número, título, resumen, estado (DONE · PENDING · BLOCKED · OPTIONAL · LATER), lead y decisiones; ``current`` = primero
    bloqueado o, si no hay, primero pendiente; ``left`` = pasos no resueltos (guía superior)."""
    acquired = bool(v) and (v.get("inventory") or {}).get("state") == "ACQUIRED"
    items = (v or {}).get("decisions") or []
    out = []
    for n, (sid, title, lead) in enumerate(STEP_DEFS, 1):
        st = {"id": sid, "n": n, "title": title, "lead": lead, "summary": "", "status": "PENDING", "pending": 0, "decisions": []}
        if sid == "scope":
            st["status"] = "DONE"
            if v:
                sc, pk = v.get("scope") or {}, v.get("package") or {}
                comp = companions(v)
                pa = [a["artefacto"] for a in (v.get("plan") or {}).get("artifacts") or []]
                names = pa or [a["artefacto"] for a in sc.get("artifacts") or [] if a.get("seleccionado")]
                n, tech = len([x for x in names if x not in comp]), len([x for x in names if x in comp])
                st["summary"] = (f"{SCOPE_LABEL.get(sc.get('preset') or 'FULL', 'Selección propia')} · {n} objeto{'s' if n != 1 else ''}"
                                 + (f" + {tech} tabla{'s' if tech != 1 else ''} delta técnica{'s' if tech != 1 else ''}" if tech else ""))
                if pk.get("status") not in (None, "BUILT"):          # el servicio no puede componer esa selección: se informa, no se corrige solo
                    st.update(status="BLOCKED", pending=1)
        elif sid == "space":
            sc = ((v or {}).get("destination") or {}).get("space_choice") or {}
            target = ((v or {}).get("destination") or {}).get("space") or sc.get("target")
            inv = ((v or {}).get("inventory") or {}).get("state")
            reading = bool(target) and inv in ("PENDING", "RUNNING")         # elegido: se lee el destino (el loader lo muestra); la elección ya está resuelta
            st["status"] = "DONE" if acquired or reading else ("BLOCKED" if inv == "FAILED" else "PENDING")
            st["summary"] = f"{sc.get('origin') or '—'} → {target}" if v and target else ""     # sin elegir: el badge ya lo dice
            st["pending"] = 0 if st["status"] == "DONE" else 1
        elif not acquired:
            st.update(status="LATER" if sid != "names" else "OPTIONAL")        # el badge ya dice «Tras elegir el espacio»: sin resumen duplicado
        elif sid == "location":
            loc = v.get("location") or {}
            ch, res = loc.get("choice") or {"mode": "ROOT"}, loc.get("resolution") or {}
            st["summary"] = {"ROOT": "Raíz del espacio", "EXISTING": f"Carpeta {ch.get('folder')}", "NEW": f"Carpeta nueva «{ch.get('name')}»"}[ch["mode"]]
            st["status"] = "DONE" if res.get("state") in (None, "RESOLVED") else "BLOCKED"
        else:
            every = [i for i in items if i.get("kind") in STEP_KINDS[sid]]
            decs = [i for i in every if not derived(i)]
            st["decisions"] = decs
            st["derived"] = [i for i in every if derived(i)]
            if sid == "names":
                changed = [i for i in decs if i.get("resolved")]
                st.update(status="OPTIONAL", summary=f"{len(changed)} de {len(decs)} personalizados" if decs else "Sin observaciones")
            else:
                pend = [i for i in decs if i.get("blocking") and not registered(i) and not i.get("rejected")]
                st["pending"] = len(pend)
                st["status"] = "BLOCKED" if any(i.get("rejected") for i in decs) else ("PENDING" if pend else "DONE")
                st["summary"] = " · ".join(f"{i['subject']} → {_chosen(i)}"
                                           for i in decs[:4]) + (f" · y {len(decs) - 4} más" if len(decs) > 4 else "") if decs else "Sin decisiones"
                if not decs:                                          # el plan no pide nada en este paso: el lead no invita a elegir
                    st["lead"] = NO_DECISIONS_LEAD[sid]
                elif sid == "connections":
                    compat = sum(1 for i in decs for o in (i.get("options") or []) if o and o.get("selectable"))
                    st["lead"] = ("Identificamos una conexión compatible con tu modelo en el entorno de destino. Revisá el mapeo sugerido antes de continuar."
                                  if compat == 1 else "Identificamos varias conexiones compatibles en tu entorno de destino. Seleccioná la que corresponda a tu modelo.")
        out.append(st)
    current = next((s["id"] for s in out if s["status"] == "BLOCKED"), None) or next((s["id"] for s in out if s["status"] == "PENDING"), None)
    left = [s for s in out if s["status"] in ("PENDING", "BLOCKED")]
    return {"rows": out, "current": current, "left": len(left), "ready": bool(v) and acquired and not left and not pending_suggestions(v)
            and ((v.get("guide") or {}).get("phase") == "READY_FOR_APPROVAL" or (v.get("approval") or {}).get("state") == "VALID")}


ACT_LABEL = {"MAP": "Asignar", "DECLARE_AVAILABLE": "Declarada disponible", "SUBSTITUTE": "Sustituir", "REJECT": "Rechazada", "ADAPT": "Adaptar",
             "EXCLUDE": "Excluir", "DEPENDENCIES_PRESENT": "Dependencias presentes", "INCLUDE": "Incluir", "REUSE": "Reutilizar", "USE_SUFFIX": "Usar sufijo"}


SCOPE_LABEL = {"FULL": "Flujo completo", "SEMANTIC_ONLY": "Solo modelo semántico", "ORCHESTRATION_ONLY": "Solo orquestación", "CUSTOM": "Selección propia"}
SCOPE_SUB = {"FULL": "Todo lo que el Catálogo identificó: ingesta, modelo y orquestación.",
             "SEMANTIC_ONLY": "Tablas, vistas y modelo analítico, sin ingesta ni orquestación.",
             "ORCHESTRATION_ONLY": "Replication Flows y Task Chains, sobre objetos de datos que ya existen en el destino."}


def _chosen(i: dict) -> str:
    """Lo ELEGIDO para una decisión; una sugerencia sin confirmar no es una asignación (ni evidencia de que exista)."""
    c = i.get("current") or {}
    if not i.get("resolved"):
        return "sin asignar"
    if unconfirmed(i):
        return f"{c.get('target') or ACT_LABEL.get(c.get('action'), '…')} (sugerida, sin confirmar)"
    return c.get("target") or ACT_LABEL.get(c.get("action"), "…")


# ───────────────────────── Seguimiento y resultado de la ejecución (una misma experiencia) ─────────────────────────
# Todo sale del servicio: la agrupación por artefacto LÓGICO (su _Delta incluido) la hace el servicio al resumir la ejecución; el Hub no
# reconstruye relaciones por nombre ni recalcula estados de objeto. Los textos replican la semántica del servicio con voz del Hub.
OP_LABEL = {"PRECHECK_TARGET": "Verificación previa", "CREATE_OBJECT_NO_DEPLOY": "Crear", "VERIFY_DESIGN_TIME": "Verificar definición",
            "DEPLOY_OBJECT": "Desplegar", "VERIFY_RUN_TIME": "Verificar despliegue", "VERIFY_FINAL_STATE": "Verificación final",
            "CREATE_FOLDER": "Crear carpeta", "MOVE_TO_FOLDER": "Ubicar en carpeta"}
READ_ONLY_OPS = ("PRECHECK_", "VERIFY_")                          # leen el destino; nunca lo modifican


def companions(v: dict | None) -> dict[str, str]:
    """Compañeras técnicas del alcance (p. ej. ``_Delta``) → su tabla base, según la relación que declara el SERVICIO en ``scope.artifacts``
    (``companion``/``companion_of``). El Hub no las deduce por el nombre."""
    return {a["artefacto"]: a.get("companion_of") or "" for a in ((v or {}).get("scope") or {}).get("artifacts") or [] if a.get("companion")}


def plan_counts(v: dict | None) -> dict:
    """Resumen del PLAN EFECTIVO: objetos lógicos por modo de instalación (las compañeras técnicas aparte, siguen a su base) y operaciones
    separadas en las que MODIFICAN el destino y las verificaciones de solo lectura."""
    comp = companions(v)
    pa = ((v or {}).get("plan") or {}).get("artifacts") or []
    logical = [a for a in pa if a.get("artefacto") not in comp]
    new = sum(1 for a in logical if a.get("instalacion") == "CREATE")
    reuse = sum(1 for a in logical if a.get("instalacion") == "REUSE")
    ops = (v or {}).get("operations") or {}
    kinds = ops.get("by_kind") or {}
    modify = {k: c for k, c in kinds.items() if not k.startswith(READ_ONLY_OPS)}
    checks = {k: c for k, c in kinds.items() if k.startswith(READ_ONLY_OPS)}
    return {"new": new, "reuse": reuse, "other": len(logical) - new - reuse, "technical": len(pa) - len(logical),
            "modify": ops.get("mutative") if ops.get("mutative") is not None else sum(modify.values()),
            "modify_kinds": [(OP_LABEL.get(k, k), c) for k, c in modify.items()],
            "checks": sum(checks.values()), "check_kinds": [(OP_LABEL.get(k, k), c) for k, c in checks.items()]}


STATE_LABEL = {"SUCCEEDED": ("green", "Completado"), "UNVERIFIED": ("amber", "Aplicado sin verificar"), "PARTIAL": ("amber", "Parcial"),
               "PENDING": ("grey", "No intentado"), "NOT_ATTEMPTED": ("grey", "No intentado"), "BLOCKED": ("red", "Bloqueado"),
               "INTERRUPTED": ("amber", "Interrumpido"), "FAILED": ("red", "Falló"), "INDETERMINATE": ("amber", "Indeterminado"),
               "NOT_VERIFIED": ("grey", "Sin verificar"), "NOT_REQUESTED": ("grey", "No solicitado"), "RUNNING": ("amber", "En curso")}
OUTCOME_LABEL = {"COMPLETED": ("green", "Instalación completada"), "STOPPED_ON_REQUEST": ("amber", "Instalación pausada"),
                 "STOPPED": ("amber", "Instalación pausada"), "INTERRUPTED": ("amber", "La instalación se interrumpió"),
                 "INDETERMINATE": ("amber", "Resultado indeterminado"), "PARTIAL": ("amber", "Instalación parcial"), "FAILED": ("red", "La instalación falló"),
                 "REFUSED": ("red", "Rechazada por el ejecutor")}
FAMILY_LABEL = {"LOCAL_TABLE": "Tabla local", "VIEW_SQL": "Vista SQL", "VIEW_GRAPHICAL": "Vista gráfica", "ANALYTIC_MODEL": "Modelo analítico",
                "REPLICATION_FLOW": "Replication Flow", "TASK_CHAIN": "Task Chain", "DATA_FLOW": "Data Flow", "TRANSFORMATION_FLOW": "Transformation Flow"}
DIM_LABEL = {"object_creation": "Creación de objetos", "table_creation": "Creación de tablas", "structural": "Verificación de definiciones",
             "deployment": "Despliegue", "relations": "Relaciones entre objetos", "semantic_layer": "Capa semántica", "final_state": "Estado final verificado",
             "folder_creation": "Creación de carpetas", "organization": "Organización en carpetas", "activation": "Activación",
             "initial_load": "Carga inicial", "incremental_load": "Carga incremental", "orchestration_run": "Ejecución de la orquestación"}
METRIC_LABEL = (("elapsed_ms", "Tiempo total"), ("preparation_ms", "Preparación"), ("operations_ms", "Operaciones"), ("closing_ms", "Cierre"))
from webapp.services import pagination as _pagination                # paginador COMPARTIDO del Hub (el de CCHH → CVs)
ATTENTION = ("FAILED", "INDETERMINATE", "INTERRUPTED", "BLOCKED", "UNVERIFIED", "PARTIAL", "NOT_ATTEMPTED")


def duration(ms) -> str:
    if not isinstance(ms, (int, float)):
        return ""
    if ms < 1000:
        return f"{int(ms)} ms"
    if ms < 60000:
        return f"{ms / 1000:.1f} s".replace(".", ",")
    return f"{int(ms // 60000)} min {round((ms % 60000) / 1000)} s"


def _soft(client: vh.InstallationClient, path: str) -> dict | None:
    """Lectura complementaria: si falla, la pantalla sigue con lo que ya trae la vista (nunca bloquea ni se interpreta como ausencia)."""
    try:
        return _call(client, "GET", path)
    except FlowError:
        return None


def clock(ms) -> str:
    """Tiempo transcurrido de un proceso en curso, en segundos enteros (avanza en pantalla sin saltos de formato)."""
    if not isinstance(ms, (int, float)):
        return ""
    s = max(0, int(ms // 1000))
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h} h {m} min {s} s" if h else f"{m} min {s} s" if m else f"{s} s"


def elapsed_ms(v: dict | None) -> int | None:
    """Milisegundos desde que el servicio inició la operación en curso (``operation.started_at``); sin marca válida, ``None``."""
    from datetime import datetime, timezone
    try:
        at = datetime.fromisoformat(str(((v or {}).get("operation") or {}).get("started_at") or "").replace("Z", "+00:00"))
        return max(0, int((datetime.now(timezone.utc) - at).total_seconds() * 1000))
    except (ValueError, TypeError):
        return None


LIVE_STATE_LABEL = {**STATE_LABEL, "PENDING": ("grey", "Pendiente")}       # en curso, lo no hecho está pendiente (no «No intentado»)
_WORST = ("FAILED", "INDETERMINATE", "INTERRUPTED", "BLOCKED", "UNVERIFIED")
_DELTA = "_Delta"


def _live_artifacts(v: dict, totals: dict, ops: list[dict]) -> list[dict]:
    """Un renglón por artefacto LÓGICO. Los artefactos y su total de operaciones los declara el servicio al iniciar (la tabla delta cuenta en su
    tabla); acá solo se cuentan las operaciones informadas y se conserva el peor estado registrado."""
    suffix = (v.get("destination") or {}).get("suffix")
    fam = {}
    for a in (v.get("plan") or {}).get("artifacts") or []:
        fam[a.get("artefacto")] = fam[f"{a.get('artefacto')}_{suffix}"] = a.get("familia")
    rows = {k: {"object": k, "family": fam.get(k), "total": n, "done": 0, "worst": None} for k, n in totals.items()}
    for op in ops:
        k = op["object"]
        if not k or op["kind"] == "CREATE_FOLDER":                           # operaciones globales y carpeta: no son de un artefacto
            continue
        if k not in rows and k.endswith(_DELTA) and k[:-len(_DELTA)] in rows:
            k = k[:-len(_DELTA)]
        r = rows.setdefault(k, {"object": k, "family": fam.get(k), "total": 0, "done": 0, "worst": None})
        r["done"] += 1
        if op["state"] in _WORST and not r["worst"]:
            r["worst"] = op["state"]
    for r in rows.values():
        r["state"] = r["worst"] or ("PENDING" if not r["done"] else "SUCCEEDED" if r["total"] and r["done"] >= r["total"] else "RUNNING")
    return list(rows.values())


def live(client: vh.InstallationClient, v: dict, *, view_mode: str = "artifacts", page=1, size=None, base_url: str = "",
         params: dict | None = None) -> dict:
    """Ejecución en curso: avance del servicio y, desde los eventos de la operación, el detalle por artefacto o por operación (lo más reciente
    primero). ``detail`` = hay eventos que mostrar; ``unavailable`` = la lectura falló o el servicio no los conserva (se dice, no se oculta)."""
    op = v.get("operation") or {}
    prog = op.get("progress") or {}
    ev = _soft(client, f"/installations/{v['installation_id']}/operation/events?since=0")
    events = (ev or {}).get("events") or []
    ops = []
    for e in events:
        if e.get("kind") == "OPERATION":
            d = e.get("data") or {}
            ops.append({"kind": d.get("operation"), "object": None if d.get("object") in (None, "", "*") else str(d["object"]), "state": d.get("state"),
                        **{k: d[k] for k in ("duration_ms", "code", "sap_error") if d.get(k) is not None}})
    started = next((e.get("data") or {} for e in reversed(events) if e.get("kind") == "EXECUTION_STARTED"), {})
    totals = started.get("objects") if isinstance(started.get("objects"), dict) else {}
    done, total = prog.get("done") or 0, prog.get("total") or started.get("operations") or 0
    artifacts = _live_artifacts(v, totals, ops)
    mode = "operations" if view_mode == "operations" else "artifacts"
    pg = _pagination.paginate(artifacts if mode == "artifacts" else ops[::-1], page=page, page_size=size, base_url=base_url,
                              params={**(params or {}), "view": mode}, page_param="pg", size_param="rows")
    return {"done": done, "total": total, "pct": min(100, int(done * 100 / total)) if total else 0, "phase": op.get("phase"),
            "attempt": started.get("attempt"), "detail": bool(artifacts or ops), "unavailable": ev is None or ev.get("source") == "UNAVAILABLE",
            "artifacts": len(artifacts), "artifacts_done": len([a for a in artifacts if a["state"] == "SUCCEEDED"]), "ops": len(ops), "mode": mode, "page": pg}


def result(client: vh.InstallationClient, v: dict, last: dict, *, view_mode: str = "artifacts", page=1, size=None, base_url: str = "",
           params: dict | None = None) -> dict:
    """Resultado de la última ejecución: el resumen del servicio (objetos lógicos con sus operaciones, operaciones globales, dimensiones) y,
    si está disponible, su detalle (tiempos, espacio, registro de custodia). Conteos tal como los informa el servicio."""
    x = _soft(client, f"/installations/{v['installation_id']}/executions/{last.get('execution_id')}") or {}
    x = {**last, **x}
    objects, glob = x.get("objects") or [], x.get("global_operations") or []
    ops = [op for o in objects for op in o.get("operations") or []] + list(glob)
    ok = len([op for op in ops if op.get("state") == "SUCCEEDED"])
    flat = ([{**g, "object": None} for g in glob[:1]] + [{**op, "object": o.get("object")} for o in objects for op in o.get("operations") or []]
            + [{**g, "object": None} for g in glob[1:]])
    by_state: dict[str, int] = {}
    for o in objects:
        by_state[o.get("state") or "NOT_ATTEMPTED"] = by_state.get(o.get("state") or "NOT_ATTEMPTED", 0) + 1
    attention = [o for o in objects if o.get("state") in ATTENTION]
    ordered = attention + [o for o in objects if o.get("state") not in ATTENTION]   # lo que requiere atención primero; el resto, en su orden
    dims = x.get("dimensions") or {}
    metrics = [(lbl, duration((x.get("metrics") or {}).get(k))) for k, lbl in METRIC_LABEL if isinstance((x.get("metrics") or {}).get(k), (int, float))]
    if not metrics and x.get("operations_measured_ms"):
        metrics = [("Operaciones", duration(x["operations_measured_ms"]))]
    mode = "operations" if view_mode == "operations" else "artifacts"
    return {"x": x, "outcome": x.get("outcome"), "label": OUTCOME_LABEL.get(x.get("outcome"), ("amber", x.get("outcome") or "Sin resultado")),
            "done": x.get("outcome") == "COMPLETED", "objects": len(objects), "ops": len(ops), "ok": ok, "by_state": by_state,
            "attention": len(attention), "space": x.get("space") or (v.get("destination") or {}).get("space"), "executed_at": x.get("executed_at"),
            "metrics": metrics, "dims": [(DIM_LABEL.get(k, k), s) for k, s in dims.items() if s != "NOT_REQUESTED"],
            "not_requested": [DIM_LABEL.get(k, k) for k, s in dims.items() if s == "NOT_REQUESTED"], "journal": x.get("journal") or [],
            "reconciled": len([op for op in ops if op.get("reconciled")]), "resumable": bool(x.get("resumable")), "location": x.get("location"),
            "mode": mode, "page": _pagination.paginate(ordered if mode == "artifacts" else flat, page=page, page_size=size, base_url=base_url,
                                                       params={**(params or {}), "view": mode}, page_param="pg", size_param="rows")}


# ───────────────────────────── Referencia de instalaciones del modelo (Hub) y acción del catálogo
# El Hub recuerda QUÉ instalaciones (iid) abrió para cada modelo del Catálogo de un cliente: una referencia no secreta, por cliente y modelo,
# que permite volver siempre a la MISMA instalación (también desde un enlace viejo de «Instalar») sin reconstruirla por rótulos. El estado
# sale SIEMPRE del servicio; la referencia solo dice a qué iid preguntar.

def _refs_path(client: str, model: str) -> Path:
    import hashlib
    import config
    key = hashlib.sha256(f"{client}\x00{model}".encode("utf-8")).hexdigest()[:32]
    return Path(config.BASE_DIR) / config.CATALOG_INSTALLATION_NAME / "refs" / f"{key}.json"


_REFS_LOCK = _threading.RLock()                                      # leer-modificar-escribir: un polling no puede pisar una eliminación


def remembered(client: str, model: str) -> list[str]:
    """iids conocidos para este modelo, del más reciente al más antiguo (sin las eliminadas del Hub)."""
    import json
    try:
        rows = json.loads(_refs_path(client, model).read_text(encoding="utf-8")).get("installations") or []
        return [r["iid"] for r in sorted(rows, key=lambda r: r.get("at") or "", reverse=True)
                if re.fullmatch(r"ins_[0-9a-z]{1,28}", r.get("iid") or "") and not r.get("deleted_at")]
    except Exception:                                                   # noqa: BLE001 — sin referencia se recurre al listado del servicio
        return []


def _locked(fn):
    @functools.wraps(fn)
    def inner(*args, **kw):
        with _REFS_LOCK:
            return fn(*args, **kw)
    return inner


@_locked
def remember(client: str, model: str, iid: str, at: str | None = None, destination: str | None = None,
             created_by: str | None = None, installed_by: str | None = None) -> None:
    """Referencia del Hub a una instalación de este modelo. ``destination`` = etiqueta NO secreta del cliente de destino (la registra la
    lectura del destino que salió bien); una referencia existente solo se completa o actualiza con ella, nunca se duplica."""
    import json
    from datetime import datetime, timezone
    if not re.fullmatch(r"ins_[0-9a-z]{1,28}", iid or ""):
        return
    label = _clean_label(destination)
    people = {k: x for k, x in (("created_by", _clean_label(created_by)), ("installed_by", _clean_label(installed_by))) if x}
    try:
        path = _refs_path(client, model)
        rows = json.loads(path.read_text(encoding="utf-8")).get("installations") if path.is_file() else []
        hit = next((r for r in rows or [] if r.get("iid") == iid), None)
        if hit is not None and hit.get("deleted_at"):                   # eliminada del Hub: nunca reaparece
            return
        if hit is not None:
            # quién la creó queda fijo (el primero); quién la instaló es quien inició su ejecución más reciente
            upd = {**({"destination": label} if label else {}), **({"created_by": people["created_by"]} if people.get("created_by") and not hit.get("created_by") else {}),
                   **({"installed_by": people["installed_by"]} if people.get("installed_by") else {})}
            if all(hit.get(k) == x for k, x in upd.items()):
                return
            hit.update(upd)
        else:
            rows = (rows or []) + [{"iid": iid, "at": at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                    **({"destination": label} if label else {}), **people}]
        from core import remote_store                                   # durable: sobrevive al redeploy (restore al arrancar)
        remote_store.write_through(path, json.dumps({"client": client, "model": model, "installations": rows}))
    except Exception:                                                   # noqa: BLE001
        return


# ── Cliente de destino (vista «Destinos») ──────────────────────────────────────────────────────────────────────────────────────────
# El servicio no expone el tenant en claro: el Hub registra, junto a su referencia, una etiqueta NO secreta del destino leído (el cliente del
# perfil de conexión o el host de la conexión manual). Nunca credenciales ni tokens. Sin etiqueta: «Destino sin identificar».
UNKNOWN_DESTINATION = "Destino sin identificar"


def _clean_label(label: str | None) -> str | None:
    label = re.sub(r"\s+", " ", str(label or "")).strip()
    return label[:80] if label else None


def destinations(client: str, model: str) -> dict[str, str]:
    """iid → etiqueta del cliente de destino registrada por el Hub (solo las que la tienen)."""
    import json
    try:
        rows = json.loads(_refs_path(client, model).read_text(encoding="utf-8")).get("installations") or []
        return {r["iid"]: r["destination"] for r in rows if r.get("iid") and r.get("destination")}
    except Exception:                                                   # noqa: BLE001
        return {}


def people(client: str, model: str) -> dict[str, dict]:
    """iid → {created_by, installed_by}: nombres de las personas que la crearon e iniciaron su ejecución desde el Hub (el servicio no los
    registra: actúa con la clave de la organización). Sin registro: vacío."""
    import json
    try:
        rows = json.loads(_refs_path(client, model).read_text(encoding="utf-8")).get("installations") or []
        return {r["iid"]: {k: r[k] for k in ("created_by", "installed_by") if r.get(k)} for r in rows if r.get("iid")}
    except Exception:                                                   # noqa: BLE001
        return {}


def _profile_labels_path() -> Path:
    import config
    return Path(config.BASE_DIR) / config.CATALOG_INSTALLATION_NAME / "refs" / "_profile_labels.json"


def learn_profile_labels(public_profiles: list[dict]) -> None:
    """profile_id → cliente, aprendido de los perfiles PÚBLICOS que ya se listaron (sin hosts, ids ni secretos): permite nombrar el destino de
    una instalación que se leyó con un perfil antes de registrar su etiqueta."""
    import json
    try:
        got = {str(p["profile_id"]): _clean_label(p.get("client")) for p in public_profiles or [] if p.get("profile_id") and p.get("client")}
        if not got:
            return
        path = _profile_labels_path()
        cur = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if all(cur.get(k) == x for k, x in got.items()):
            return
        from core import remote_store
        remote_store.write_through(path, json.dumps({**cur, **got}))
    except Exception:                                                   # noqa: BLE001 — solo comodidad
        return


def destination_label(conn: dict | None, profile_client: str | None = None) -> str | None:
    """Etiqueta del destino desde la referencia NO secreta de la conexión: el cliente del perfil, o «Conexión manual · host»."""
    import json
    conn = conn or {}
    if profile_client:
        return _clean_label(profile_client)
    if conn.get("profile_id"):
        try:
            path = _profile_labels_path()
            return _clean_label((json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}).get(conn["profile_id"]))
        except Exception:                                               # noqa: BLE001
            return None
    host = str(conn.get("host") or "").strip()
    host = re.sub(r"^https?://", "", host).split("/")[0]
    return _clean_label(f"Conexión manual · {host}") if host else None


def destination_groups(past: list[dict]) -> list[dict]:
    """Una fila por cliente de destino (la instalación más reciente de cada uno, sin las abandonadas salvo que no haya otra), primero las que
    requieren atención. ``past`` = filas de ``history`` con ``destination``."""
    order = {"attention": 0, "running": 1, "paused": 2, "preparing": 3, "completed": 4, "unavailable": 5}
    groups: dict[str, dict] = {}
    for r in past:                                                      # ``past`` viene del más reciente al más antiguo
        key = r.get("destination") or UNKNOWN_DESTINATION
        g = groups.setdefault(key, {"destination": key, "known": bool(r.get("destination")), "count": 0, "latest": None, "rows": []})
        g["count"] += 1
        g["rows"].append(r)
        gone = r.get("abandoned") and r.get("state") != "completed"
        if g["latest"] is None or (g["latest"].get("_gone") and not gone):
            from webapp.services.catalog_governance import business_datetime_label   # formateador institucional (hora de Argentina)
            g["latest"] = {**r, "_gone": bool(gone), "created_label": business_datetime_label(r.get("created_at"))}
    out = list(groups.values())
    out.sort(key=lambda g: (not g["known"], order.get(g["latest"]["state"], 9) if not g["latest"]["_gone"] else 8,
                            "".join(chr(0x10FFFF - ord(c)) for c in (g["latest"].get("created_at") or ""))))
    return out


# Acción del catálogo por estado REGISTRADO (nunca inferido por haber enviado una acción).
CATALOG_ACTIONS = {"none": "Instalar", "preparing": "Continuar instalación", "running": "Ver progreso", "paused": "Reanudar",
                   "completed": "Ver instalación", "attention": "Revisar instalación", "unavailable": "Instalación no disponible"}
_PAUSED = ("STOPPED_ON_REQUEST", "STOPPED")


def lifecycle(client: vh.InstallationClient, v: dict) -> str:
    """Momento de la instalación para el catálogo, desde la vista del servicio."""
    st = stage(v)
    if st["id"] == "running":
        return "running"
    if st["id"] == "refused":
        return "attention"
    if st["id"] != "result":
        return "preparing"
    last = st.get("last") or {}
    outcome = last.get("outcome")
    if outcome == "COMPLETED":
        return "completed"
    if outcome in _PAUSED or outcome == "INTERRUPTED":
        x = _soft(client, f"/installations/{v['installation_id']}/executions/{last.get('execution_id')}") if last.get("execution_id") else None
        if (x or {}).get("resumable") or ((x is None) and outcome in _PAUSED):
            return "paused"
    return "attention"


def catalog_state(client: vh.InstallationClient | None, client_name: str, model: str, allowed: dict[str, dict], *, memo: dict | None = None) -> dict:
    """Estado de la instalación de ESTE modelo para la acción del catálogo y la sección 06. Ante una consulta fallida conserva la referencia
    conocida y queda «no disponible»: nunca vuelve a ofrecer crear. Una referencia que el servicio declara inexistente para la organización
    vigente no es una consulta fallida: no bloquea (``residues`` = hay referencias así)."""
    if client is None or not allowed:
        return {"state": "none", "label": CATALOG_ACTIONS["none"], "iid": None}
    gone = abandoned(client_name, model) | deleted(client_name, model)
    known = [k for k in remembered(client_name, model) if k not in gone]   # abandonadas: solo historial, nunca se retoman solas
    try:
        v, missing = recover(client, known, allowed, memo=memo)        # la más reciente del alcance aprobado vigente
        if v is None:
            rows = installations(client, allowed, memo=memo)
            for r in rows:
                remember(client_name, model, r["installation_id"], r.get("created_at"))
            rows = [r for r in rows if r["installation_id"] not in gone]
            v = view(client, rows[0]["installation_id"], memo=memo) if rows else None
    except FlowError as exc:
        return {"state": "unavailable", "label": CATALOG_ACTIONS["unavailable"], "iid": getattr(exc, "iid", None), "code": exc.code, "text": str(exc)}
    if v is None:
        return {"state": "none", "label": CATALOG_ACTIONS["none"], "iid": None, "residues": bool(missing)}
    state = lifecycle(client, v)
    return {"state": state, "label": CATALOG_ACTIONS[state], "iid": v["installation_id"], "space": (v.get("destination") or {}).get("space")}


# Evaluación ÚNICA de la acción (encabezado del flujo y sección 06): si se puede abrir y, si no, por qué y qué hacer. Preparar un plan exige
# alcance, paquete recibido y una lectura cierta de las instalaciones existentes; NO exige un plan previo ni saldo (eso se exige al ejecutar).
_IN_COURSE = {"preparing": ("parcial", "En preparación", "Hay una instalación en preparación: continuala para completar y aprobar su plan."),
              "running": ("parcial", "En ejecución", "Hay una instalación en ejecución."),
              "paused": ("parcial", "En pausa", "Hay una instalación en pausa: podés reanudarla."),
              "completed": ("plena", "Completada", "La última instalación de este modelo se completó. Podés iniciar otra con «Nueva instalación»."),
              "attention": ("parcial", "Requiere revisión", "La última instalación no se completó: revisala antes de iniciar otra.")}


def evaluation(st: dict, client: vh.InstallationClient | None, allowed: dict[str, dict], entry_id: str, *, memo: dict | None = None) -> dict:
    """``{ready, tone, badge, text, code}`` para el estado ``st`` de ``catalog_state``. Nunca lanza."""
    def out(ready, tone, badge, text, code=None):
        return {"ready": ready, "tone": tone, "badge": badge, "text": text, "code": code}
    if st["state"] == "unavailable":
        return out(False, "parcial", "No disponible", "No pudimos confirmar si ya hay una instalación de este modelo, y hasta confirmarlo no se "
                   f"ofrece crear otra. {st.get('text') or ''}".strip(), st.get("code"))
    if st["state"] != "none":
        return out(True, *_IN_COURSE[st["state"]])
    if client is None:
        return out(False, "neutra", "No configurada", "El Hub no tiene configurado el servicio de instalación.", "NOT_CONFIGURED")
    if not allowed:
        return out(False, "neutra", "Falta transferir", "El alcance vigente no tiene una transferencia autorizada: usá «Transferir paquete».", "NOT_TRANSFERRED")
    pkg = package_for(allowed, entry_id)
    if pkg is None:
        return out(False, "parcial", "Sin paquete", "El alcance vigente no incluye un paquete de este modelo: usá «Cambiar paquete».", "PACKAGE_NOT_IN_SCOPE")
    try:
        received(client, pkg["supply_id"], memo=memo)
    except FlowError as exc:
        return out(False, "parcial", "No disponible", str(exc), exc.code)
    return out(True, "plena", "Lista para preparar", "Podés preparar el plan de instalación. Prepararlo no modifica el destino ni consume unidades; "
                                                     "ejecutarlo exige aprobar ese plan y tener una unidad disponible.")


def history(client: vh.InstallationClient, client_name: str, model: str, allowed: dict[str, dict], current: str | None, *,
            memo: dict | None = None, limit: int = 12) -> list[dict]:
    """Instalaciones de este modelo (referencia del Hub ∪ listado del servicio, identidad por iid y supply_id), la más reciente primero.
    Incluye las de alcances anteriores ya referenciadas: nunca se pierde el acceso porque cambie el alcance aprobado."""
    ids, gone, out_of_hub = remembered(client_name, model), abandoned(client_name, model), deleted(client_name, model)
    try:
        for r in installations(client, allowed, memo=memo):
            if r["installation_id"] not in ids and r["installation_id"] not in out_of_hub:
                remember(client_name, model, r["installation_id"], r.get("created_at"))
                ids.append(r["installation_id"])
    except FlowError:
        pass
    out = []
    for iid in ids[:limit]:
        got = _soft(client, f"/installations/{iid}")
        if got is None:
            out.append({"iid": iid, "state": "unavailable", "label": "No disponible", "current": iid == current})
            continue
        st = lifecycle(client, got)
        plan = got.get("plan") or {}
        out.append({"iid": iid, "state": st, "current": iid == current, "space": (got.get("destination") or {}).get("space"),
                    "created_at": got.get("created_at"), "in_scope": (got.get("supply") or {}).get("supply") in allowed,
                    "package_sha256": (plan.get("inputs") or {}).get("package_sha256"), "supply": (got.get("supply") or {}).get("label"),
                    "abandoned": iid in gone})
    out.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return out


# ── Custodia TEMPORAL del Client Secret de una conexión manual ─────────────────────────────────────────────────────────────────────────────
# Solo en memoria de ESTE proceso, aislada por usuario + sesión (cookie vigente) + instalación + conexión (host/token/client id). Vence con la
# sesión (claim `exp` del token, fijo: el polling no la renueva). Nunca se escribe en disco, cookies, HTML, URL ni logs. Tras un reinicio, en otro
# worker o con otra sesión no está: el recorrido vuelve a pedir el secret y conserva el mismo iid.
_SECRET_LOCK = _threading.Lock()
_SECRETS: dict[tuple[str, str], tuple[str, float, str]] = {}


def _session_of(request) -> tuple[str, float] | None:
    import hashlib
    from webapp.services import auth_service
    token = request.cookies.get(auth_service.COOKIE_NAME) or ""
    claims = auth_service.decode_session(token) if token else None
    if not claims:
        return None
    email = str(claims.get("sub") or "").strip().lower()
    return hashlib.sha256(f"installation-secret:{email}:{token}".encode("utf-8")).hexdigest(), float(claims.get("exp") or 0)


def _conn_fp(conn: dict) -> str:
    import hashlib
    get = lambda k, f: str(conn.get(f) or conn.get(k) or "").strip()    # noqa: E731 — nombres del formulario o del contrato
    return hashlib.sha256("|".join(get(k, f) for k, f in FORM_FIELDS.items() if k != "client_secret").encode("utf-8")).hexdigest()


def _sweep(now: float) -> None:
    for k in [k for k, (_, exp, _) in _SECRETS.items() if exp <= now]:
        _SECRETS.pop(k, None)


_SPACES: dict[tuple[str, str], dict] = {}


def _spaces_seen(request, conn: dict) -> dict:
    """Lecturas de Spaces ya hechas en ESTA sesión con ESTA conexión (listado o su rechazo, Spaces verificados). Solo memoria del proceso,
    vence con la sesión; sin sesión, un dict descartable (no se recuerda nada). Nunca guarda credenciales."""
    import time
    sess = _session_of(request) if request is not None else None
    if not sess or sess[1] <= time.time():
        return {}
    with _SECRET_LOCK:
        for k in [k for k, v in _SPACES.items() if v["exp"] <= time.time()]:
            _SPACES.pop(k, None)
        return _SPACES.setdefault((sess[0], _conn_fp(conn)), {"exp": sess[1]})


def hold_secret(request, iid: str, conn: dict) -> None:
    import time
    sess, secret = _session_of(request), str(conn.get("datasphere_client_secret") or conn.get("client_secret") or "")
    if not sess or not secret or not re.fullmatch(r"ins_[0-9a-z]{1,28}", iid or "") or sess[1] <= time.time():
        return
    with _SECRET_LOCK:
        _sweep(time.time())
        _SECRETS[(sess[0], iid)] = (secret, sess[1], _conn_fp(conn))


def held_secret(request, iid: str, conn: dict) -> str | None:
    """El secret de ESTA conexión para esta instalación en esta sesión, o None (vencido, otra conexión, otro proceso o reinicio)."""
    import time
    sess = _session_of(request)
    if not sess:
        return None
    with _SECRET_LOCK:
        _sweep(time.time())
        got = _SECRETS.get((sess[0], iid))
    return got[0] if got and got[2] == _conn_fp(conn) else None


def secret_held(request, iid: str, conn: dict) -> bool:
    return held_secret(request, iid, conn) is not None


def drop_secret(request, iid: str | None = None) -> None:
    """Invalida la custodia de esta sesión: de una instalación (reemplazar conexión, abandonar) o toda (cerrar sesión)."""
    sess = _session_of(request)
    if not sess:
        return
    with _SECRET_LOCK:
        for k in [k for k in _SECRETS if k[0] == sess[0] and (iid is None or k[1] == iid)]:
            _SECRETS.pop(k, None)
        if iid is None:                                                 # cierre de sesión: tampoco quedan lecturas de Spaces recordadas
            for k in [k for k in _SPACES if k[0] == sess[0]]:
                _SPACES.pop(k, None)


@_locked
def abandon(client: str, model: str, iid: str) -> None:
    """Marca en la referencia DURABLE del Hub que el dueño abandonó esta instalación: deja de retomarse sola, sigue en el historial y su custodia
    del servicio no se toca (no elimina objetos SAP ni revierte operaciones)."""
    import json
    from datetime import datetime, timezone
    from core import remote_store
    path = _refs_path(client, model)
    rows = (json.loads(path.read_text(encoding="utf-8")).get("installations") or []) if path.is_file() else []
    if not any(r.get("iid") == iid for r in rows):
        rows.append({"iid": iid, "at": datetime.now(timezone.utc).isoformat()})
    for r in rows:
        if r.get("iid") == iid:
            r["abandoned_at"] = datetime.now(timezone.utc).isoformat()
    remote_store.write_through(path, json.dumps({"client": client, "model": model, "installations": rows}))


def abandoned(client: str, model: str) -> set[str]:
    import json
    try:
        rows = json.loads(_refs_path(client, model).read_text(encoding="utf-8")).get("installations") or []
        return {r["iid"] for r in rows if r.get("abandoned_at")}
    except Exception:                                                   # noqa: BLE001
        return set()


# ── Eliminar del Hub (ciclo de vida de la referencia) ──────────────────────────────────────────────────────────────────────────────────────
# Eliminar una instalación es una decisión del Catálogo sobre SU referencia: deja de listarse, de retomarse y de contar como existente. Los objetos
# creados en el destino y la custodia del servicio son ajenos y no se tocan. Se borra lo que el Hub materializó por ella (la referencia de conexión
# de cada usuario), en disco y en el almacén durable. Solo queda la marca mínima —iid, quién y cuándo— para que el listado del servicio no la
# vuelva a traer.

def deleted(client: str, model: str) -> set[str]:
    import json
    try:
        rows = json.loads(_refs_path(client, model).read_text(encoding="utf-8")).get("installations") or []
        return {r["iid"] for r in rows if r.get("iid") and r.get("deleted_at")}
    except Exception:                                                   # noqa: BLE001
        return set()


def _purge_files(iids: list[str]) -> None:
    """Borra las referencias de conexión de estas instalaciones (de TODOS los usuarios). Primero el almacén durable: si falla, el archivo local se
    conserva y la eliminación se rechaza, para que un reinicio no restaure un residuo que se dio por borrado."""
    import config
    from core import remote_store
    base = Path(config.BASE_DIR) / config.CATALOG_INSTALLATION_NAME / "connections"
    for iid in iids:
        for path in base.glob(f"*-{iid}.json"):
            if remote_store.write_enabled() and not remote_store.delete_path(path):
                raise OSError("REMOTE_DELETE_FAILED")
            path.unlink(missing_ok=True)


def delete(client: vh.InstallationClient, client_name: str, model: str, iids: list[str], actor: str | None) -> list[str]:
    """Elimina del Hub instalaciones de ESTE modelo, todas o ninguna. Rechaza las ajenas y cualquiera en ejecución; una que el servicio no
    devuelve se puede eliminar (es el residuo que se quiere depurar). Idempotente: las ya eliminadas se ignoran. Devuelve las eliminadas ahora."""
    import json
    from datetime import datetime, timezone
    from core import remote_store
    iids = list(dict.fromkeys(iids))
    known, gone = set(remembered(client_name, model)), deleted(client_name, model)
    if not iids or any(i not in known and i not in gone for i in iids):
        raise FlowError("INSTALLATION_NOT_FOUND", "La instalación ya no figura en este modelo. Volvé a cargar la página.")
    todo = [i for i in iids if i not in gone]
    for iid in todo:
        v = _soft(client, f"/installations/{iid}")
        if v is not None and stage(v)["id"] == "running":
            raise FlowError("INSTALLATION_RUNNING", "Hay una instalación en ejecución. Detenela o esperá a que termine antes de eliminarla.")
    if not todo:
        return []
    with _REFS_LOCK:
        try:
            path = _refs_path(client_name, model)
            rows = json.loads(path.read_text(encoding="utf-8")).get("installations") or []
            mark = {"deleted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **({"deleted_by": _clean_label(actor)} if _clean_label(actor) else {})}
            kept = [{"iid": r["iid"], **mark} if r.get("iid") in todo and not r.get("deleted_at") else r for r in rows]
            doc = lambda installations: json.dumps({"client": client_name, "model": model, "installations": installations})   # noqa: E731
            _purge_files(todo)
            if remote_store.write_through(path, doc(kept)) != "remote" and remote_store.write_enabled():
                remote_store.write_through(path, doc(rows))             # sin confirmación del almacén, un reinicio la haría reaparecer: se deshace
                raise OSError("REMOTE_WRITE_FAILED")
        except (OSError, ValueError) as exc:
            raise FlowError("DELETE_NOT_SAVED", "No se pudo completar la eliminación: la instalación sigue en el Catálogo. Volvé a intentarlo.") from exc
    return todo
