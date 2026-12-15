"""
installation_availability.py — Disponibilidad de Installation para un producto del Catálogo (incremento 1). SOLO LECTURA hacia VanHaus.

Tres dimensiones INDEPENDIENTES; ninguna se infiere de otra:
  1. Vínculo ratificado — decisión gobernada `INSTALLATION_BINDING` de `{client, AM}` (almacén del Hub).
  2. Paquete accesible  — el `supply_id` exacto del vínculo figura entre los paquetes que VanHaus lista para la organización de la API Key.
     Si lo vinculado es una AGRUPACIÓN del Hub: «preparada» (miembros vigentes en el Catálogo, ``installation_groupings``) y «disponible para
     instalar» = PENDING_CONTRACT (no existe el contrato de entrega); nunca se consulta ni se simula el servicio.
  3. Derechos para ejecutar — el contrato público NO los expone antes de crear una instalación (la reserva/consumo los decide el Control Plane al
     ejecutar). Por eso son NOT_DETERMINED salvo que VanHaus RECHACE explícitamente el acceso al servicio con un código de acceso (403), que sí
     acredita que hoy no se puede ejecutar (NOT_GRANTED). Listar paquetes nunca acredita derechos.
Los códigos de VanHaus se muestran tal cual; no se reinterpretan como reglas propias.
"""
from __future__ import annotations

from webapp.services import governed_decisions as gd
from webapp.services import installation_binding as ib
from webapp.services import installation_groupings as groupings
from webapp.services import vanhaus_client as vh

# dimensión 1
BINDING_NONE, BINDING_BOUND, BINDING_CONTESTED, BINDING_UNREADABLE = "NONE", "BOUND", "CONTESTED", "UNREADABLE"
# dimensión 2
PKG_NOT_EVALUATED, PKG_NOT_CONFIGURED, PKG_ACCESSIBLE = "NOT_EVALUATED", "NOT_CONFIGURED", "ACCESSIBLE"
PKG_NOT_ACCESSIBLE, PKG_ACCESS_REFUSED, PKG_SERVICE_UNAVAILABLE = "NOT_ACCESSIBLE", "ACCESS_REFUSED", "SERVICE_UNAVAILABLE"
PKG_NOT_TRANSFERRED = "NOT_TRANSFERRED"            # alcance del Hub: el dueño todavía no autorizó transferir sus definiciones (ratificar no lo autoriza)
PKG_PARTIAL = "PARTIAL"                            # alcance del Hub: autorizado, pero no todos sus paquetes figuran hoy en el servicio
# dimensión 3
RIGHTS_NOT_DETERMINED, RIGHTS_NOT_GRANTED = "NOT_DETERMINED", "NOT_GRANTED"
RIGHTS_INACTIVE, RIGHTS_EXHAUSTED, RIGHTS_AVAILABLE = "INACTIVE", "EXHAUSTED", "AVAILABLE"


def rights_state(raw: dict | None) -> dict:
    """Dimensión «Derechos para ejecutar» desde el campo explícito ``rights`` del servicio (nunca desde la lista de paquetes)."""
    if raw is None:
        return {"state": RIGHTS_NOT_DETERMINED, "code": "RIGHTS_NOT_EXPOSED"}
    if raw.get("invalid"):
        return {"state": RIGHTS_NOT_DETERMINED, "code": "RIGHTS_INVALID"}
    detail = {k: raw.get(k) for k in ("available_units", "consumed", "committed") if raw.get(k) is not None}
    if raw.get("active") is False:
        return {"state": RIGHTS_INACTIVE, "code": None, **detail}
    if not raw["rights"]:
        return {"state": RIGHTS_NOT_GRANTED, "code": None, **detail}
    if raw["available_units"] == 0:
        return {"state": RIGHTS_EXHAUSTED, "code": None, **detail}
    return {"state": RIGHTS_AVAILABLE, "code": None, **detail}

# Rechazos de ACCESO comercial del Control Plane (``InstallationMetering.access``): acreditan que la organización hoy no puede usar el servicio.
ACCESS_DENIAL_CODES = frozenset({"SERVICE_NOT_OPERATIONAL", "SCOPE_NOT_GRANTED", "APPLICATION_NOT_ACTIVE", "ORGANIZATION_NOT_ACTIVE"})


def configured() -> tuple[vh.InstallationSettings | None, str | None]:
    return vh.installation_settings_from_config()


def simulated() -> bool:
    """Entorno SIMULADO: el servicio de instalación configurado es un destino local de desarrollo (loopback). Solo es posible con el flag de
    desarrollo y persistencia ``local`` (``vanhaus_client._destination``); con el destino productivo es siempre False. Sin variable propia."""
    settings, _ = configured()
    if settings is None:
        return False
    from urllib.parse import urlsplit
    return (urlsplit(settings.base_url).hostname or "") in vh.LOOPBACK_HOSTS


def client_from_config(transport=None) -> vh.InstallationClient | None:
    settings, _ = configured()
    return vh.InstallationClient(settings, transport=transport) if settings else None


def _error_record(exc: vh.VanHausError) -> dict:
    return {"code": exc.service_code or exc.code, "http_status": exc.http_status}


def list_supplies(client: vh.InstallationClient | None) -> dict:
    """Lectura de paquetes: ``{"state": ACCESSIBLE, "supplies": [...]}`` o el estado de fallo con su código. Nunca lanza por fallos del servicio."""
    if client is None:
        _, reason = configured()
        return {"state": PKG_NOT_CONFIGURED, "code": reason or "NOT_CONFIGURED", "supplies": []}
    try:
        supplies, rights = client.listing()
        return {"state": PKG_ACCESSIBLE, "code": None, "supplies": supplies, "rights": rights}
    except vh.VanHausError as exc:
        rec = _error_record(exc)
        if exc.code == vh.UNAUTHORIZED or (exc.http_status == 403 and exc.service_code in ACCESS_DENIAL_CODES):
            return {"state": PKG_ACCESS_REFUSED, **rec, "supplies": []}
        return {"state": PKG_SERVICE_UNAVAILABLE, **rec, "supplies": []}


def resolve(client_name: str, model: str, *, vh_client: vh.InstallationClient | None, store=None) -> dict:
    """Estado de las tres dimensiones para `{client, AM}`. Sin vínculo vigente NO se consulta a VanHaus."""
    kw = {"store": store} if store is not None else {}
    try:
        b = ib.read(client_name, model, **kw)
    except Exception as exc:  # noqa: BLE001 — un registro ilegible nunca equivale a «sin vínculo»
        return {"binding": {"state": BINDING_UNREADABLE, "code": type(exc).__name__, "head": None, "ref": None, "event": None, "history": []},
                "package": {"state": PKG_NOT_EVALUATED, "code": None}, "rights": {"state": RIGHTS_NOT_DETERMINED, "code": None},
                "supplies": None, "grouping": None, "transfer": None}
    event = b["binding"]
    binding = {"state": b["state"], "code": b.get("reason"), "head": b["head"], "ref": (event or {}).get("package_ref"), "event": event,
               "history": b["history"]}
    out = {"binding": binding, "package": {"state": PKG_NOT_EVALUATED, "code": None}, "rights": {"state": RIGHTS_NOT_DETERMINED, "code": None},
           "supplies": None, "grouping": None, "transfer": None}
    if b["state"] != ib.BOUND:
        return out
    if gd.is_grouping_ref(binding["ref"]):
        # Alcance del Hub: PREPARADO se mide contra el Catálogo; DISPONIBLE = la transferencia autorizada para ESTE vínculo y todos sus paquetes
        # (supply_id exactos) listados hoy por el servicio. Sin autorización vigente no se consulta el servicio.
        out["grouping"] = groupings.preparation(client_name, binding["ref"])
        try:
            from webapp.services import installation_package as ipk
            tr = ipk.latest_transfer(client_name, model, **kw)
        except Exception as exc:  # noqa: BLE001
            out["package"] = {"state": PKG_SERVICE_UNAVAILABLE, "code": type(exc).__name__}
            return out
        if not tr or tr.get("binding_event_id") != event["event_id"] or tr.get("grouping_id") != binding["ref"]["grouping_id"]:
            out["package"] = {"state": PKG_NOT_TRANSFERRED, "code": None}
            return out
        out["transfer"] = tr
        listing = list_supplies(vh_client)
        out["supplies"] = listing
        if listing["state"] != PKG_ACCESSIBLE:
            out["package"] = {"state": listing["state"], "code": listing.get("code"), "http_status": listing.get("http_status")}
            if listing["state"] == PKG_ACCESS_REFUSED and listing.get("http_status") == 403 and listing.get("code") in ACCESS_DENIAL_CODES:
                out["rights"] = {"state": RIGHTS_NOT_GRANTED, "code": listing["code"]}
            return out
        out["rights"] = rights_state(listing.get("rights"))
        listed = {x["supply_id"] for x in listing["supplies"]}
        missing = [x for x in tr["packages"] if x["supply_id"] not in listed]
        out["package"] = ({"state": PKG_ACCESSIBLE, "code": None, "item": None} if not missing else
                          {"state": PKG_PARTIAL if len(missing) < len(tr["packages"]) else PKG_NOT_ACCESSIBLE, "code": "SUPPLY_NOT_LISTED",
                           "missing": [x["entry_id"] for x in missing]})
        return out
    listing = list_supplies(vh_client)
    out["supplies"] = listing
    sid = binding["ref"]["supply_id"]
    if listing["state"] == PKG_ACCESSIBLE:
        out["rights"] = rights_state(listing.get("rights"))
        item = next((s for s in listing["supplies"] if s["supply_id"] == sid), None)
        out["package"] = {"state": PKG_ACCESSIBLE, "code": None, "item": item} if item else {"state": PKG_NOT_ACCESSIBLE, "code": "SUPPLY_NOT_LISTED"}
    else:
        out["package"] = {"state": listing["state"], "code": listing.get("code"), "http_status": listing.get("http_status")}
        if listing["state"] == PKG_ACCESS_REFUSED and listing.get("http_status") == 403 and listing.get("code") in ACCESS_DENIAL_CODES:
            out["rights"] = {"state": RIGHTS_NOT_GRANTED, "code": listing["code"]}
    return out
