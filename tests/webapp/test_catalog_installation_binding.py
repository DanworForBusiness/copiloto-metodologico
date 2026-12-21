"""Installation desde el Catálogo — incremento 1: vínculo `INSTALLATION_BINDING` + disponibilidad (SOLO lectura hacia VanHaus).

Focalizado en lo que el incremento puede romper: forma del kind y su aislamiento del Juicio/inventario, cadena lineal del vínculo, cliente Bearer
(destino cerrado, clave fuera de repr/respuestas), las tres dimensiones independientes (derechos nunca inferidos de listar) y la autorización del
router (lectura con `client_authorized`, escritura solo APP_OWNER + mismo origen). Almacén LOCAL en tmp_path y VanHaus simulado: sin red ni Spaces."""
from __future__ import annotations

import json
import os
import re
from types import SimpleNamespace

import httpx
import pytest
from pathlib import Path
from fastapi.testclient import TestClient

import config
from webapp import access
from webapp.services import auth_service
from webapp.services import governed_decisions as gd
from webapp.services import governed_decisions_inventory as inv
from webapp.services import installation_availability as ia
from webapp.services import installation_binding as ib
from webapp.services import installation_groupings as groupings
from webapp.services import vanhaus_client as vh

KEY = "vhk_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
SUP_A, SUP_B = "sup_0123456789abcdef", "sup_fedcba9876543210"
ORIGIN = {"origin": "http://testserver"}


@pytest.fixture()
def local_store(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "governed_decisions_local_enabled", lambda: True)
    monkeypatch.setattr(config, "governed_decisions_dir", lambda: tmp_path / "gd")
    return tmp_path / "gd"


def _transport(status=200, body=None, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=body if body is not None else {
            "supplies": [{"supply": SUP_A, "label": "Ventas", "root": "AM_X", "space": "QAS", "distribution": "PRIVATE", "nota": "n"},
                         {"supply": SUP_B, "label": "Otro", "root": "AM_Y", "space": "DEV", "distribution": "PRIVATE", "nota": "n"}]})
    return httpx.MockTransport(handler)


def _vh(transport):
    return vh.InstallationClient(vh.InstallationSettings("https://engine.vanhaus.co", KEY), transport=transport)


# ─────────────────────────── kind ───────────────────────────

def test_binding_event_shape_and_rejections():
    ev = gd.build_installation_binding(event_id="e1", client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A, "label": "Ventas"},
                                       rationale="r", actor="owner@danwor.com", decided_at="2026-12-14T10:00:00+00:00")
    assert json.loads(ev["subject"]["technical_id"]) == {"klass": "INSTALLATION_BINDING", "model": "AM_X"}
    with pytest.raises(gd.ValidationError):                                    # nunca un hash ni texto libre como identidad
        gd.build_installation_binding(event_id="e2", client="Kensing", model="AM_X", package_ref={"supply_id": "sup_XYZ"},
                                      rationale="r", actor="a", decided_at="2026-12-14T10:00:00+00:00")
    with pytest.raises(gd.ValidationError):
        gd.validate_event({**ev, "evidence_ref": {"algo": "sha256"}})


def test_inventory_and_judgment_snapshot_ignore_bindings(monkeypatch, local_store):
    ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="r", actor="o", base_event_id=None)
    monkeypatch.setattr(inv.store.remote_store, "read_enabled", lambda: True)
    assert inv._load_all_client_events("Kensing") == {}


# ─────────────────────────── cadena del vínculo ───────────────────────────

def test_bind_rebind_unbind_chain(local_store):
    s1 = ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="alta", actor="o", base_event_id=None)
    assert s1["state"] == ib.BOUND and s1["binding"]["package_ref"]["supply_id"] == SUP_A
    with pytest.raises(ib.BindingError) as e:                                  # cabeza desfasada: nada se escribe
        ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_B}, rationale="x", actor="o", base_event_id=None)
    assert e.value.code == "BINDING_CHANGED"
    with pytest.raises(ib.BindingError) as e:
        ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="x", actor="o", base_event_id=s1["head"])
    assert e.value.code == "ALREADY_BOUND"
    s2 = ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_B}, rationale="cambio", actor="o", base_event_id=s1["head"])
    assert s2["binding"]["package_ref"]["supply_id"] == SUP_B and len(s2["history"]) == 2   # cambio de paquete = ratificación nueva
    s3 = ib.unbind(client="Kensing", model="AM_X", rationale="baja", actor="o", base_event_id=s2["head"])
    assert s3["state"] == ib.NONE and len(s3["history"]) == 3
    assert ib.read("Kensing", "AM_Y")["state"] == ib.NONE                       # otro producto, otro sujeto


def test_forked_history_is_contested():
    a = gd.build_installation_binding(event_id="a", client="K", model="M", package_ref={"supply_id": SUP_A}, rationale="r", actor="o",
                                      decided_at="2026-12-14T10:00:00+00:00")
    b = gd.build_installation_binding(event_id="b", client="K", model="M", package_ref={"supply_id": SUP_B}, rationale="r", actor="o",
                                      decided_at="2026-12-14T10:00:01+00:00")                # sin base: carrera entre escritores
    assert ib.derive([a, b])["state"] == ib.CONTESTED


# ─────────────────────────── cliente Bearer ───────────────────────────

def test_client_bearer_closed_endpoint_and_redacted(monkeypatch):
    seen: list = []
    out = _vh(_transport(seen=seen)).supplies()
    assert [s["supply_id"] for s in out] == [SUP_A, SUP_B]
    req = seen[0]
    assert req.url.path == "/api/v1/governed/installation/supplies" and req.method == "GET"
    assert req.headers["authorization"] == f"Bearer {KEY}" and "basic" not in req.headers["authorization"].lower()
    assert KEY not in repr(vh.InstallationSettings("https://engine.vanhaus.co", KEY))
    with pytest.raises(vh.VanHausError):
        _vh(_transport())._get("/api/v1/governed/installation/installations")   # ninguna otra ruta (mucho menos mutativa)
    monkeypatch.setattr(config, "VANHAUS_API_KEY", KEY)                        # la MISMA credencial que Assessment y Catalog
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", "https://evil.example")
    assert vh.installation_settings_from_config() == (None, "DESTINATION_NOT_AUTHORIZED")
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", "https://engine.vanhaus.co")
    s, why = vh.installation_settings_from_config()
    assert why is None and s.api_key == KEY and not hasattr(config, "VANHAUS_INSTALLATION_API_KEY")
    monkeypatch.setattr(config, "VANHAUS_API_KEY", "")
    assert vh.installation_settings_from_config() == (None, "NOT_CONFIGURED")


def test_malformed_listing_fails_closed():
    with pytest.raises(vh.VanHausError) as e:
        _vh(_transport(body={"supplies": [{"supply": "x"}]})).supplies()
    assert e.value.code == vh.RESPONSE_INVALID


# ─────────────────────────── tres dimensiones ───────────────────────────

def _boom():
    return httpx.MockTransport(lambda r: (_ for _ in ()).throw(AssertionError("no debía consultar VanHaus")))


def test_no_binding_does_not_call_vanhaus(local_store):
    s = ia.resolve("Kensing", "AM_X", vh_client=_vh(_boom()))
    assert (s["binding"]["state"], s["package"]["state"], s["rights"]["state"]) == ("NONE", "NOT_EVALUATED", "NOT_DETERMINED")


@pytest.mark.parametrize("supply,status,body,pkg,rights", [
    (SUP_A, 200, None, "ACCESSIBLE", "NOT_DETERMINED"),                          # accesible NO acredita derechos
    ("sup_1111111111111111", 200, None, "NOT_ACCESSIBLE", "NOT_DETERMINED"),
    (SUP_A, 403, {"contract": "service-error/v1", "error": {"code": "SCOPE_NOT_GRANTED"}}, "ACCESS_REFUSED", "NOT_GRANTED"),
    (SUP_A, 401, {"contract": "service-error/v1", "error": {"code": "CREDENTIAL_INVALID"}}, "ACCESS_REFUSED", "NOT_DETERMINED"),
    (SUP_A, 503, {"contract": "service-error/v1", "error": {"code": "CONTROL_PLANE_UNAVAILABLE"}}, "SERVICE_UNAVAILABLE", "NOT_DETERMINED"),
])
def test_dimensions_are_independent(local_store, supply, status, body, pkg, rights):
    ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": supply}, rationale="r", actor="o", base_event_id=None)
    s = ia.resolve("Kensing", "AM_X", vh_client=_vh(_transport(status=status, body=body)))
    assert (s["binding"]["state"], s["package"]["state"], s["rights"]["state"]) == ("BOUND", pkg, rights)


# ─────────────────────────── router ───────────────────────────

FLOWS = {k: SimpleNamespace(entry_id=k, cliente="Kensing", dominio=d) for k, d in (("f1", "Ventas"), ("f2", "Ventas"), ("f3", "Stock"))}
FLOWS["z9"] = SimpleNamespace(entry_id="z9", cliente="OtroCliente", dominio="Ventas")       # otro cliente: nunca se ofrece ni se acepta


@pytest.fixture()
def wired(monkeypatch, local_store):
    from webapp.main import app
    from webapp.routers import catalog_installation as ci
    monkeypatch.setattr(access, "APP_OWNER", "owner@danwor.com")
    monkeypatch.setattr(ci, "_entry_or_404", lambda flow: FLOWS[flow])
    monkeypatch.setattr(ci.groupings, "client_flows", lambda client: [FLOWS[k] for k in ("f1", "f2", "f3")] if client == "Kensing" else [])
    monkeypatch.setattr(ci.svc, "status_for_entry", lambda entry: SimpleNamespace(client="Kensing", terminal_am="AM_X"))
    monkeypatch.setattr(ci.ia, "configured", lambda: (vh.InstallationSettings("https://engine.vanhaus.co", KEY), None))
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: _vh(_transport()))
    monkeypatch.delenv("DANWOR_PUBLICATION_CONSULTANT_CLIENTS", raising=False)
    return app


def _as(app, email):
    c = TestClient(app)
    c.cookies.set(auth_service.COOKIE_NAME, auth_service.create_session({"email": email, "name": email, "first_name": "T", "family_name": "U"}))
    return c


def test_router_read_scoped_by_client_and_key_never_rendered(wired, monkeypatch):
    owner = _as(wired, "owner@danwor.com")
    r = owner.get("/catalog/flow/installation?flow=f1&n=7")
    assert r.status_code == 200 and "Sin alcance" in r.text and SUP_A in r.text and KEY not in r.text   # dueño: ve opciones para vincular
    consultant = _as(wired, "consultor@danwor.com")
    r = consultant.get("/catalog/flow/installation?flow=f1")
    assert r.status_code == 403 and SUP_A not in r.text and "Vincular paquete" not in r.text            # no dueño: sección exclusiva de APP_OWNER
    from webapp.routers import catalog_installation as ci
    monkeypatch.setattr(ci.pub, "client_authorized", lambda request, client: False)
    assert owner.get("/catalog/flow/installation?flow=f1").status_code == 403                             # APP_OWNER no sustituye client_authorized


def test_router_write_requires_owner_same_origin_and_listed_supply(wired):
    form = {"flow": "f1", "source": "supply", "supply_id": SUP_A, "rationale": "producto homologado", "base_event_id": ""}
    assert _as(wired, "consultor@danwor.com").post("/catalog/flow/installation/bind", data=form, headers=ORIGIN).status_code == 403
    owner = _as(wired, "owner@danwor.com")
    assert owner.post("/catalog/flow/installation/bind", data=form, headers={"origin": "http://evil.example"}).status_code == 403
    r = owner.post("/catalog/flow/installation/bind", data={**form, "supply_id": "sup_2222222222222222"}, headers=ORIGIN)
    assert "no figura" in r.text and ib.read("Kensing", "AM_X")["state"] == ib.NONE                          # no listado hoy ⇒ nada se escribe
    r = owner.post("/catalog/flow/installation/bind", data=form, headers=ORIGIN)
    st = ib.read("Kensing", "AM_X")
    assert "Alcance aprobado" in r.text and st["state"] == ib.BOUND and st["binding"]["actor"] == "owner@danwor.com"
    assert st["binding"]["package_ref"] == {"supply_id": SUP_A, "label": "Ventas", "root": "AM_X", "space": "QAS"}
    r = owner.post("/catalog/flow/installation/unbind", data={"flow": "f1", "rationale": "baja", "base_event_id": st["head"]}, headers=ORIGIN)
    assert "Alcance revocado" in r.text and ib.read("Kensing", "AM_X")["state"] == ib.NONE


def _heading_supports(html: str) -> str:
    start = html.index('<header class="content-heading')
    return html[start:html.index("</header>", start)]


def test_actions_live_in_heading_supports_and_install_is_public_once_bound(wired):
    owner, consultant = _as(wired, "owner@danwor.com"), _as(wired, "consultor@danwor.com")
    head = _heading_supports(owner.get("/catalog/flow/installation?flow=f1&n=6").text)
    assert "Vincular paquete" in head and "Instalar" not in head                                       # sin vínculo: solo el dueño vincula
    assert consultant.get("/catalog/flow/installation?flow=f1").status_code == 403
    ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="r", actor="owner@danwor.com", base_event_id=None)
    head = _heading_supports(owner.get("/catalog/flow/installation?flow=f1").text)
    assert "Instalar" in head and "Cambiar paquete" in head and "Desvincular" in head
    assert consultant.get("/catalog/flow/installation?flow=f1").status_code == 403                    # ni siquiera «Instalar»: sección solo APP_OWNER
    assert "VanHaus" not in owner.get("/catalog/flow/installation?flow=f1").text   # la UI no nombra el motor



# ─────────────────────────── agrupaciones del Hub ───────────────────────────

def test_grouping_ref_identity_is_bound_to_client_and_members():
    ref = {"grouping_id": gd.hub_grouping_id("Kensing", ["f1", "f2"]), "label": "Sel", "members": ["f1", "f2"], "origin": "SELECTION",
           "snapshot": [{"entry_id": "f1", "name": "A", "lob": "SALES"}, {"entry_id": "f2", "name": "B", "lob": "SALES"}]}
    assert gd.hub_grouping_id("Otro", ["f1", "f2"]) != ref["grouping_id"]
    ok = dict(event_id="ib_1", client="Kensing", model="AM_X", rationale="r", actor="a@danwor.com", decided_at="2026-12-14T10:00:00+00:00")
    gd.build_installation_binding(package_ref=ref, **ok)
    gd.build_installation_binding(package_ref={**{k: v for k, v in ref.items() if k != "snapshot"}, "origin": "DOMAIN"}, **ok)    # decisiones anteriores siguen válidas
    for bad in ({**ref, "grouping_id": gd.hub_grouping_id("Kensing", ["f1"])}, {**ref, "members": ["f2", "f1"]}, {**ref, "origin": "X"},
                {**ref, "snapshot": ref["snapshot"][:1]}, {**ref, "supply_id": SUP_A}):
        with pytest.raises(gd.ValidationError):
            gd.build_installation_binding(package_ref=bad, **ok)


def test_panel_offered_without_service_configuration(wired, monkeypatch):
    from webapp.routers import catalog_installation as ci
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: None)
    monkeypatch.setattr(vh, "installation_settings_from_config", lambda: (None, "NOT_CONFIGURED"))
    req = SimpleNamespace()
    monkeypatch.setattr(ci, "_can_view", lambda request, client: True)
    assert ci.panel_url(req, FLOWS["f1"], "datasphere_core")                                                # sin API Key: el panel sigue (agrupaciones)
    html = _as(wired, "owner@danwor.com").get("/catalog/flow/installation?flow=f1").text
    assert "Agrupación del Hub" in html and "no configurado" in html and 'value="z9"' not in html


def test_this_model_is_default_and_selection_keeps_snapshot(wired, monkeypatch):
    from webapp.routers import catalog_installation as ci
    lobs = {"f1": "SALES", "f2": "SALES", "f3": "FINANCE"}
    monkeypatch.setattr(ci.groupings, "describe", lambda flows: [
        {"entry_id": e.entry_id, "name": f"Modelo {e.entry_id}", "model": f"AM_{e.entry_id.upper()}", "lob": lobs.get(e.entry_id, "UNCLASSIFIED"),
         "lob_label": lobs.get(e.entry_id, "Sin clasificar"), "flow_sha256": "a" * 64, "assessment_at": "2026-12-01T00:00:00+00:00"} for e in flows])
    owner = _as(wired, "owner@danwor.com")
    html = owner.get("/catalog/flow/installation?flow=f1").text
    sel = html[html.index('id="installation-grouping"'):html.index("</select>", html.index('id="installation-grouping"'))]
    assert 'value="flow"' in sel and "Este modelo — Modelo f1 (AM_F1)" in sel and "Dominio" not in html          # nombre propio, sin dominio legacy
    assert "Línea Ventas — 2 modelos" in sel and "Línea Finanzas — 2 modelos" in sel and "Todos los modelos de Kensing — 3 modelos" in sel
    assert 'name="members"' not in html and "Incluye únicamente Modelo f1 del cliente Kensing" in html
    base = {"flow": "f1", "source": "hub", "rationale": "r", "base_event_id": ""}
    r = owner.post("/catalog/flow/installation/bind", data={**base, "grouping": "lob:NOPE"}, headers=ORIGIN)
    assert "ya no está disponible" in r.text and ib.read("Kensing", "AM_X")["state"] == ib.NONE
    r = owner.post("/catalog/flow/installation/bind", data={**base, "grouping": "lob:SALES"}, headers=ORIGIN)
    ref = ib.read("Kensing", "AM_X")["binding"]["package_ref"]
    assert ref["members"] == ["f1", "f2"] and ref["origin"] == "SELECTION" and ref["lob_filter"] == "SALES" and ref["label"] == "Línea Ventas de Kensing"
    assert [x["lob"] for x in ref["snapshot"]] == ["SALES", "SALES"] and ref["snapshot"][0]["flow_sha256"] == "a" * 64
    assert "Presentes" in r.text and "Sin transferir" in r.text                                                 # ratificar no transfiere
    lobs["f2"] = "FINANCE"                                                                                        # reclasificación posterior
    assert ib.read("Kensing", "AM_X")["binding"]["package_ref"]["snapshot"][1]["lob"] == "SALES"                  # lo ratificado no cambia


def test_scopes_with_identical_members_are_not_repeated(wired, monkeypatch):
    from webapp.routers import catalog_installation as ci
    monkeypatch.setattr(ci.groupings, "describe", lambda flows: [
        {"entry_id": e.entry_id, "name": e.entry_id, "model": "", "lob": "SALES", "lob_label": "Ventas", "flow_sha256": None, "assessment_at": None} for e in flows])
    sel = _as(wired, "owner@danwor.com").get("/catalog/flow/installation?flow=f1").text
    assert "Línea Ventas — 3 modelos" in sel and "Todos los modelos de Kensing" not in sel                       # misma composición ⇒ una sola opción


def test_grouping_becomes_incomplete_when_a_member_leaves_the_catalog(wired, monkeypatch):
    from webapp.routers import catalog_installation as ci
    ref = {"grouping_id": gd.hub_grouping_id("Kensing", ["f1", "f3"]), "label": "Ventas y stock", "members": ["f1", "f3"], "origin": "CUSTOM"}
    ib.bind(client="Kensing", model="AM_X", package_ref=ref, rationale="r", actor="owner@danwor.com", base_event_id=None)
    monkeypatch.setattr(ci.groupings, "client_flows", lambda client: [FLOWS["f1"]])                             # f3 retirado del Catálogo
    html = _as(wired, "owner@danwor.com").get("/catalog/flow/installation?flow=f1").text
    assert "Incompletos" in html and "no está en el Catálogo" in html and ib.read("Kensing", "AM_X")["state"] == ib.BOUND


def test_package_source_options_have_the_shared_tooltip(wired):
    import re
    html = _as(wired, "owner@danwor.com").get("/catalog/flow/installation?flow=f1").text
    dialog = html[html.index('id="installation-bind-dialog"'):html.index("</dialog>")]
    options = re.findall(r'<label><input type="radio" name="(source)"[^>]*>(.*?)</label>', dialog, re.S)
    assert len(options) == 2                                         # origen del paquete: agrupación del Hub · paquete del servicio
    for _name, body in options:
        assert 'class="chart-tooltip-anchor"' in body and 'class="activity-kpi__info"' in body and 'class="chart-tooltip"' in body
        assert "no transfiere" in body or "no inicia ninguna operación" in body   # elegir solo prepara: nunca transfiere ni instala


# ─────────────────────────── transferencia (recepción de paquetes) ───────────────────────────
from webapp.services import installation_package as ipk  # noqa: E402

GROUP = {"grouping_id": gd.hub_grouping_id("Kensing", ["f1", "f2"]), "label": "Línea Ventas de Kensing", "members": ["f1", "f2"], "origin": "SELECTION"}


def _doc(entry_id: str, actor: str) -> dict:
    return {"contract": "installation-supply/v1", "label": f"Modelo {entry_id}", "space": "QAS", "root": f"AM_{entry_id.upper()}",
            "flow": f"Kensing/{entry_id}", "nota": "n", "files": {f"Kensing/analytic-models/AM_{entry_id.upper()}.json": "{}"},
            "source_alternatives": {}, "transfer": {"authorized_by": actor}}


def _builder(client, entry_id, actor):
    d = _doc(entry_id, actor)
    return {"entry_id": entry_id, "state": ipk.BUILT, "document": d, "supply_id": vh.supply_id_of(d), "files": 1, "root": d["root"], "label": d["label"]}


def _engine(seen, *, listed=True, wrong_id=False, fail=False):
    """Recepción simulada con la forma del contrato: POST /supplies devuelve la huella del documento recibido; GET lista lo recibido."""
    stored = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["authorization"] == f"Bearer {KEY}"
        if request.method == "POST":
            if fail:
                return httpx.Response(422, json={"contract": "service-error/v1", "error": {"code": "SUPPLY_INVALID"}})
            doc = json.loads(request.content)
            sid = "sup_" + ("0" * 16 if wrong_id else vh.supply_id_of(doc)[4:])
            state = "ALREADY_STORED" if sid in stored else "STORED"
            stored[sid] = doc
            return httpx.Response(201, json={"supply": sid, "state": state, "transfer": {"authorized_by": doc["transfer"]["authorized_by"],
                                                                                        "attestation": "DECLARED_BY_CONSUMER"}})
        return httpx.Response(200, json={"supplies": [{"supply": k, "label": d["label"], "root": d["root"], "space": d["space"],
                                                       "distribution": "PRIVATE", "nota": "n"} for k, d in stored.items()] if listed else []})
    return _vh(httpx.MockTransport(handler))


def _bound(local_store):
    return ib.bind(client="Kensing", model="AM_X", package_ref=GROUP, rationale="r", actor="owner@danwor.com", base_event_id=None)["binding"]


def test_supply_id_matches_vanhaus_canonical_form():
    d = _doc("f1", "owner@danwor.com")
    raw = json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    import hashlib
    assert vh.supply_id_of(d) == "sup_" + hashlib.sha256(raw).hexdigest()[:16] and vh.supply_canonical(d) == raw


def test_authorization_is_recorded_before_delivery_and_ids_are_verified(local_store):
    binding, seen = _bound(local_store), []
    out = ipk.authorize_and_deliver(client="Kensing", model="AM_X", binding=binding, rationale="ok cliente", actor="owner@danwor.com",
                                    vh_client=_engine(seen), builder=_builder)
    tr = ipk.latest_transfer("Kensing", "AM_X")
    assert tr["binding_event_id"] == binding["event_id"] and [p["supply_id"] for p in tr["packages"]] == [d["supply_id"] for d in out["delivered"]]
    assert [d["state"] for d in out["delivered"]] == ["STORED", "STORED"] and [r.method for r in seen] == ["POST", "POST"]
    sent = json.loads(seen[0].content)
    assert sent["transfer"] == {"authorized_by": "owner@danwor.com"} and "org" not in sent and KEY not in seen[0].content.decode()
    out2 = ipk.authorize_and_deliver(client="Kensing", model="AM_X", binding=binding, rationale="reenvío", actor="owner@danwor.com",
                                     vh_client=_engine(seen), builder=_builder)
    assert [d["supply_id"] for d in out2["delivered"]] == [d["supply_id"] for d in out["delivered"]]          # mismo paquete ⇒ mismo supply_id


def test_mismatched_supply_id_or_refusal_is_failed_not_success(local_store):
    binding = _bound(local_store)
    for kw in ({"wrong_id": True}, {"fail": True}):
        out = ipk.authorize_and_deliver(client="Kensing", model="AM_X", binding=binding, rationale="r", actor="owner@danwor.com",
                                        vh_client=_engine([], **kw), builder=_builder)
        assert {d["state"] for d in out["delivered"]} == {"FAILED"}


def test_unbuildable_member_blocks_everything(local_store):
    binding, seen = _bound(local_store), []
    blocked = lambda c, e, a: _builder(c, e, a) if e == "f1" else {"entry_id": e, "state": ipk.NOT_BUILDABLE, "reason": "sin Space"}  # noqa: E731
    with pytest.raises(ipk.TransferError):
        ipk.authorize_and_deliver(client="Kensing", model="AM_X", binding=binding, rationale="r", actor="owner@danwor.com",
                                  vh_client=_engine(seen), builder=blocked)
    assert seen == [] and ipk.latest_transfer("Kensing", "AM_X") is None                                         # nada registrado ni enviado


def test_availability_reflects_transfer_state(local_store, monkeypatch):
    monkeypatch.setattr(groupings, "client_flows", lambda client: [FLOWS["f1"], FLOWS["f2"]])
    binding, seen = _bound(local_store), []
    engine = _engine(seen)
    assert ia.resolve("Kensing", "AM_X", vh_client=engine)["package"]["state"] == ia.PKG_NOT_TRANSFERRED and seen == []   # ratificar no transfiere
    ipk.authorize_and_deliver(client="Kensing", model="AM_X", binding=binding, rationale="r", actor="owner@danwor.com", vh_client=engine, builder=_builder)
    assert ia.resolve("Kensing", "AM_X", vh_client=engine)["package"]["state"] == ia.PKG_ACCESSIBLE
    assert ia.resolve("Kensing", "AM_X", vh_client=_engine([], listed=False))["package"]["state"] == ia.PKG_NOT_ACCESSIBLE


def test_transfer_route_owner_only_and_never_creates_installations(wired, monkeypatch):
    from webapp.routers import catalog_installation as ci
    seen = []
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: _engine(seen))
    monkeypatch.setattr(ci.ipk, "build_member", _builder)
    binding = ib.bind(client="Kensing", model="AM_X", package_ref=GROUP, rationale="r", actor="owner@danwor.com", base_event_id=None)
    form = {"flow": "f1", "rationale": "autorizado", "binding_event_id": binding["head"]}
    assert _as(wired, "consultor@danwor.com").post("/catalog/flow/installation/transfer", data=form, headers=ORIGIN).status_code == 403
    owner = _as(wired, "owner@danwor.com")
    assert owner.post("/catalog/flow/installation/transfer", data=form, headers={"origin": "http://evil.example"}).status_code == 403
    assert "Transferir paquete" in owner.get("/catalog/flow/installation?flow=f1").text
    r = owner.post("/catalog/flow/installation/transfer", data=form, headers=ORIGIN)
    assert "Paquetes transferidos" in r.text and KEY not in r.text
    # Transferir nunca crea ni opera instalaciones: el panel solo LEE su estado (GET) para la acción del catálogo.
    assert vh.INSTALLATION_SUPPLIES_ENDPOINT in {req.url.path for req in seen}
    assert all(req.method == "GET" for req in seen if req.url.path.startswith(vh.INSTALLATION_SUPPLIES_ENDPOINT.rsplit("/", 1)[0] + "/installations"))
    r = owner.post("/catalog/flow/installation/transfer", data={**form, "binding_event_id": "otro"}, headers=ORIGIN)
    assert "cambió" in r.text


# ─────────────────────────── Space de origen ───────────────────────────

def test_source_space_provenance_order_and_owner_confirmation(local_store, monkeypatch, tmp_path):
    from webapp.services import assessment_service as svc
    monkeypatch.setattr(svc, "catalog_dir", lambda: tmp_path / "cat")
    monkeypatch.setattr(svc, "published_space", lambda client_dir, am: "PUB" if am == "AM_P" else None)
    (tmp_path / "cat/.lineage_runs/Kensing/LIN/analytic-model/AM_L").mkdir(parents=True)
    (tmp_path / "cat/.lineage_runs/Kensing/LIN/analytic-model/AM_L/lineage-manifest.json").write_text("{}")
    (tmp_path / "cat/.lineage_runs/Kensing/DOS/analytic-model/AM_X").mkdir(parents=True)                       # carpeta sin manifiesto: no cuenta
    assert ipk.source_space("Kensing", "Kensing", "AM_P") == ("PUB", "PUBLICATION_LEDGER")
    assert ipk.source_space("Kensing", "Kensing", "AM_L") == ("LIN", "LINEAGE_CAPTURE")
    assert ipk.source_space("Kensing", "Kensing", "AM_X") == (None, None)                                       # nunca se infiere
    monkeypatch.setattr(ipk, "member_source", lambda client, e, store=None: {"entry_id": e, "root": "AM_X", "label": "X", "space": None, "basis": None})
    ref = {**GROUP}
    with pytest.raises(ipk.TransferError):
        ipk.record_source_spaces(client="Kensing", ref=ref, confirmations={"f1": "QAS-1"}, rationale="r", actor="owner@danwor.com")
    with pytest.raises(ipk.TransferError):
        ipk.record_source_spaces(client="Kensing", ref=ref, confirmations={"zz": "QAS"}, rationale="r", actor="owner@danwor.com")
    assert ipk.record_source_spaces(client="Kensing", ref=ref, confirmations={"f1": "", "f2": "QAS"}, rationale="r", actor="owner@danwor.com") == 1
    assert ipk.source_space("Kensing", "Kensing", "AM_X") == ("QAS", "OWNER_CONFIRMED")
    ev = ipk.confirmed_source_space("Kensing", "AM_X")
    assert ev["actor"] == "owner@danwor.com" and ev["kind"] == gd.KIND_INSTALLATION_SOURCE_SPACE


def test_transfer_dialog_asks_origin_space_only_where_missing(wired, monkeypatch):
    from webapp.routers import catalog_installation as ci
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: _engine([]))
    monkeypatch.setattr(ci.ipk, "member_source", lambda client, e, store=None: {"entry_id": e, "root": f"AM_{e.upper()}", "label": e,
                                                                               "space": "PUB" if e == "f1" else None, "basis": None})
    ib.bind(client="Kensing", model="AM_X", package_ref=GROUP, rationale="r", actor="owner@danwor.com", base_event_id=None)
    html = _as(wired, "owner@danwor.com").get("/catalog/flow/installation?flow=f1").text
    assert "Space de origen" in html and html.count('name="source_entry"') == 1 and 'value="f2"' in html and "No es el Space donde se instalará" in html


def test_section_06_is_app_owner_only_on_every_route(wired, monkeypatch):
    """Sección 06 exclusiva de APP_OWNER: el slot no se ofrece y TODAS las rutas rechazan por URL directa a un no owner (403), además de
    conservar sesión, mismo origen y autorización por cliente."""
    from webapp.routers import catalog_installation as ci
    from webapp.services import auth_service
    ib.bind(client="Kensing", model="AM_X", package_ref=GROUP, rationale="r", actor="owner@danwor.com", base_event_id=None)
    head = ib.read("Kensing", "AM_X")["head"]
    consultant = _as(wired, "consultor@danwor.com")
    for path, data in (("/catalog/flow/installation/bind", {"flow": "f1", "source": "hub", "grouping": "flow", "rationale": "r", "base_event_id": head}),
                       ("/catalog/flow/installation/unbind", {"flow": "f1", "rationale": "r", "base_event_id": head}),
                       ("/catalog/flow/installation/transfer", {"flow": "f1", "rationale": "r", "binding_event_id": head})):
        assert consultant.post(path, data=data, headers=ORIGIN).status_code == 403
    assert consultant.get("/catalog/flow/installation?flow=f1").status_code == 403
    assert ib.read("Kensing", "AM_X")["head"] == head and ipk.latest_transfer("Kensing", "AM_X") is None       # nada se escribió
    entry = FLOWS["f1"]
    for who, expected in (("consultor@danwor.com", False), ("owner@danwor.com", True)):
        monkeypatch.setattr(auth_service, "session_user", lambda request, who=who: {"email": who, "sub": who})
        assert (ci.panel_url(SimpleNamespace(session={}, headers={}, cookies={}), entry, "default") is not None) is expected


# ─────────────────────────── derechos comerciales (campo explícito ``rights``) ───────────────────────────

@pytest.mark.parametrize("raw,state,code", [
    (None, ia.RIGHTS_NOT_DETERMINED, "RIGHTS_NOT_EXPOSED"),
    ({"active": True, "rights": True, "available_units": 7, "consumed": 3, "committed": 1}, ia.RIGHTS_AVAILABLE, None),
    ({"active": True, "rights": True, "available_units": 0, "consumed": 10, "committed": 0}, ia.RIGHTS_EXHAUSTED, None),
    ({"active": True, "rights": False, "available_units": 0}, ia.RIGHTS_NOT_GRANTED, None),
    ({"active": False, "rights": True, "available_units": 5}, ia.RIGHTS_INACTIVE, None),
    ({"rights": "sí", "available_units": -1}, ia.RIGHTS_NOT_DETERMINED, "RIGHTS_INVALID"),
])
def test_rights_come_only_from_the_explicit_field(local_store, raw, state, code):
    body = {"supplies": [{"supply": SUP_A, "label": "Ventas", "root": "AM_X", "space": "QAS", "distribution": "PRIVATE", "nota": "n"}],
            **({"rights": raw} if raw is not None else {})}
    ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="r", actor="owner@danwor.com", base_event_id=None)
    out = ia.resolve("Kensing", "AM_X", vh_client=_vh(_transport(body=body)))
    assert out["package"]["state"] == ia.PKG_ACCESSIBLE                      # el paquete listado NO acredita derechos por sí solo
    assert (out["rights"]["state"], out["rights"]["code"]) == (state, code)
    if state == ia.RIGHTS_AVAILABLE:
        assert out["rights"]["available_units"] == 7



def test_section_06_wording_install_note_and_simulated_notice(wired, monkeypatch):
    """Textos de homologación: filas y estados nuevos; la aprobación no afirma aptitud técnica; «Instalar» se explica junto a la acción; el aviso
    de entorno simulado depende SOLO del destino local (nunca con el destino productivo)."""
    from webapp.routers import catalog_installation as ci
    owner = _as(wired, "owner@danwor.com")
    html = owner.get("/catalog/flow/installation?flow=f1").text
    assert "Preparación del modelo para su instalación: alcance aprobado, paquete recibido y unidades disponibles." in html
    assert "es apto para su instalación" not in html and "no acredita aptitud técnica" in html
    ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="r", actor="owner@danwor.com", base_event_id=None)
    html = owner.get("/catalog/flow/installation?flow=f1").text
    for label in ("Alcance aprobado", "Paquete de instalación", "Unidades disponibles", "Recibido", "Todavía no acredita un plan válido"):
        assert label in html
    assert "Vínculo ratificado" not in html and "Disponible para instalar" not in html and "Derechos para ejecutar" not in html
    assert "data-installation-install-note" not in html and "/catalog/flow/installation/page?flow=f1" in html           # «Instalar» abre la página propia
    assert "data-installation-simulated" not in html                                                   # destino productivo de la prueba
    monkeypatch.setattr(ci.ia, "simulated", lambda: True)
    assert "Entorno simulado. La transferencia, SAP y el saldo son de prueba" in owner.get("/catalog/flow/installation?flow=f1").text


def test_simulated_only_with_a_loopback_destination(monkeypatch):
    monkeypatch.setattr(ia, "configured", lambda: (vh.InstallationSettings("https://engine.vanhaus.co", KEY), None))
    assert ia.simulated() is False
    monkeypatch.setattr(ia, "configured", lambda: (vh.InstallationSettings("http://127.0.0.1:8211", KEY), None))
    assert ia.simulated() is True
    monkeypatch.setattr(ia, "configured", lambda: (None, "NOT_CONFIGURED"))
    assert ia.simulated() is False


# ───────────────────────── Recorrido guiado (Engine real e7f66cb del arnés, SAP y CP simulados) ─────────────────────────
def test_flow_routes_are_closed():
    c = vh.InstallationClient(vh.InstallationSettings("https://engine.vanhaus.co", KEY), transport=_transport())
    for method, path in (("POST", "/installations/ins_abc/execute?interrupt=1"), ("POST", "/platform/storage/refresh"),
                         ("DELETE", "/installations/ins_abc"), ("POST", "/installations/../platform")):
        with pytest.raises(vh.VanHausError):
            c.flow(method, path, {})


def test_guided_flow_end_to_end_against_local_engine(wired, monkeypatch, tmp_path):
    import subprocess
    import time
    from pathlib import Path
    from webapp.routers import catalog_installation as ci
    h = Path(__file__).resolve().parents[2] / "_handoffs" / "installation_binding_harness"
    py = Path(r"C:\Users\Joe\VanHaus\methodological-engine\.venv\Scripts\python.exe")
    src = Path(r"C:\Users\Joe\AppData\Local\Temp\claude\s\152867643768\scratchpad\engine_e7f66cb")
    if not (h / "engine_8211.py").exists() or not py.exists() or not src.exists():
        pytest.skip("arnés local de Installation no disponible")
    hkey = "vhk_HomologacionLocalSoloStub0001"
    # ``VANHAUS_INSTALLATION_API_KEY`` es aquí la variable del Engine SIMULADO del arnés (credencial que el stub ESPERA, lado servidor), no del
    # Hub: el Hub usa la credencial única ``VANHAUS_API_KEY`` (el cliente se construye abajo con ``InstallationSettings`` explícitos).
    proc = subprocess.Popen([str(py), str(h / "engine_8211.py"), str(src), str(tmp_path / "engine"), "8213"],
                            env={**os.environ, "VANHAUS_INSTALLATION_API_KEY": hkey, "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        eng = vh.InstallationClient(vh.InstallationSettings("http://127.0.0.1:8213", hkey))
        for _ in range(100):
            try:
                eng.listing()
                break
            except vh.VanHausError:
                time.sleep(0.2)
        syn = json.loads((h / "synthetic_pool.json").read_text(encoding="utf-8"))

        def build(client, entry_id, actor):
            d = {"contract": vh.SUPPLY_CONTRACT, "label": f"Sintético {entry_id}", "space": "QAS_SINTETICO", "root": "4AM_SINT_VTA", "flow": syn["flow"],
                 "nota": "n", "files": syn["files"], "source_alternatives": {}, "transfer": {"authorized_by": actor}}
            return {"entry_id": entry_id, "state": ipk.BUILT, "document": d, "supply_id": vh.supply_id_of(d), "files": len(d["files"]),
                    "root": d["root"], "label": d["label"]}
        monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: eng)
        monkeypatch.setattr(ci.ipk, "build_member", build)
        binding = ib.bind(client="Kensing", model="AM_X", package_ref=GROUP, rationale="r", actor="owner@danwor.com", base_event_id=None)
        owner, other = _as(wired, "owner@danwor.com"), _as(wired, "consultor@danwor.com")
        owner.post("/catalog/flow/installation/transfer", data={"flow": "f1", "rationale": "ok", "binding_event_id": binding["head"]}, headers=ORIGIN)
        assert other.get("/catalog/flow/installation/run?flow=f1").status_code == 403
        assert other.post("/catalog/flow/installation/run", data={"flow": "f1", "action": "create"}, headers=ORIGIN).status_code == 403
        html = owner.get("/catalog/flow/installation/run?flow=f1").text
        sid = re.search(r'<code>(sup_[0-9a-f]{16})</code>', html).group(1)                                # paso 1: el paquete aprobado es contexto
        conn = {"host": "https://sim.invalid", "token_url": "https://sim.invalid/t", "client_id": "cid", "client_secret": "SECRETO-NO-RENDER"}
        base = {"flow": "f1"}

        def post(action, **kw):
            r = owner.post("/catalog/flow/installation/run", data={**base, "action": action, **kw}, headers=ORIGIN)
            assert r.status_code == 200 and "SECRETO-NO-RENDER" not in r.text and hkey not in r.text
            return r.text
        assert "Falta la conexión" in post("create", supply_id=sid, space="SP_DESTINO")
        # Entrada = conexión: perfil del cliente (APP_OWNER) con «Conexión manual»; el secreto lo resuelve el SERVIDOR y no se vuelve a pedir.
        monkeypatch.setattr(ci.profiles, "selector_url", lambda stem, can: "/modules/x/datasphere-profiles" if can else "")
        resolved, manual = [], dict(conn)
        monkeypatch.setattr(ci.profiles, "resolve", lambda pid, tok: resolved.append(pid) or SimpleNamespace(
            host=manual["host"], token_url=manual["token_url"], client_id=manual["client_id"], secret=manual["client_secret"]))
        entry = owner.get("/catalog/flow/installation/page?flow=f1").text
        assert "Conectar y leer espacios" in entry and ">Conexión manual<" in entry and "data-dw-owner-profile" in entry
        assert entry.count('data-step="') == 7 and "Tras elegir el espacio" in entry                    # 7 pasos fijos; los del destino esperan
        conn = {"profile_id": "kensing"}
        listed = post("spaces", **conn)                                                                     # conectar: crea la instalación SIN espacio y lee los del tenant
        iid = eng.flow("GET", "/installations")["installations"][0]["installation_id"]
        assert 'value="SP_DESTINO"' in listed and "Otro espacio" in listed and "data-scope-presets" in listed   # el alcance ya se puede elegir
        assert eng.flow("GET", f"/installations/{iid}")["inventory"]["state"] == "AWAITING_SPACE"
        (h / "engine_spaces.txt").write_text("refused", encoding="utf-8")
        again = post("spaces", iid=iid, **conn)                                                             # misma sesión y conexión: lectura recordada
        assert 'value="SP_DESTINO"' in again                                                                # sin repetir la lectura SAP
        from webapp.services import installation_flow as _fs
        _fs._SPACES.clear()                                                                                 # otra sesión/conexión: se vuelve a leer
        refused = post("spaces", iid=iid, **conn)                                                           # listado rechazado: entrada manual intacta
        assert "No pudimos consultar la lista completa de espacios" in refused and 'name="space_other"' in refused
        _fs._SPACES.clear()
        (h / "engine_spaces.txt").unlink()
        assert len(eng.flow("GET", "/installations")["installations"]) == 1                                 # volver a conectar no crea otra
        r = owner.post("/catalog/flow/installation/run", data={**base, "iid": iid, "action": "space", "space_pick": "SP_DESTINO", **conn}, headers=ORIGIN)
        assert resolved and set(resolved) == {"kensing"}                                                    # el secreto lo resolvió el servidor
        assert r.headers["HX-Push-Url"].endswith(f"iid={iid}")                                              # la URL conserva la identidad
        page = owner.get(f"/catalog/flow/installation/page?flow=f1&iid={iid}").text                     # recargar: MISMA instalación
        assert iid in page and 'class="catalog-back"' in page and "/catalog/flow?flow=f1" in page and "no-copilot" in page
        assert other.get(f"/catalog/flow/installation/page?flow=f1&iid={iid}").status_code == 403
        assert f'name="iid" value="{iid}"' in owner.get("/catalog/flow/installation/page?flow=f1").text          # sin iid: se retoma la existente
        assert "INSTALLATION_EXISTS" not in post("create", supply_id=sid, space="SP_DESTINO", **conn)   # reenviar ABRE la existente, no crea otra
        assert len(eng.flow("GET", "/installations")["installations"]) == 1
        base["iid"] = iid

        def settle():
            for _ in range(300):
                v = eng.flow("GET", f"/installations/{iid}")
                if not v.get("operation") and (v.get("inventory") or {}).get("state") not in ("PENDING", "RUNNING"):
                    return v
                time.sleep(0.2)
            raise AssertionError("operación sin terminar")
        v = settle()
        # Paso 1 «Qué vas a instalar»: lo que el servicio admite dentro del paquete; el Hub envía la elección y representa la respuesta.
        full_n = len(v["scope"]["artifacts"])
        avail = [p["id"] for p in v["scope"]["presets"] if p["available"]]
        assert "FULL" in avail and all(f'value="{p}"' in post("scope", preset="FULL") for p in avail)
        html = post("scope", preset="SEMANTIC_ONLY")
        v = settle()
        assert v["scope"]["preset"] == "SEMANTIC_ONLY" and "Solo modelo semántico ·" in html and 'data-step="scope" data-step-state="DONE" open' in html
        assert "Elegí al menos un objeto" in post("scope")                                                  # selección vacía: no llega al servicio
        pick = next(a["artefacto"] for a in v["scope"]["artifacts"] if not a["companion"] and not a["orquestacion"])
        post("scope", items=[pick])
        v = settle()
        assert v["scope"]["preset"] == "CUSTOM" and next(a for a in v["scope"]["artifacts"] if a["artefacto"] == pick)["seleccionado"]
        assert all(a["en_plan"] for a in v["scope"]["artifacts"] if a["incorporado_por_cierre"])         # el cierre lo agrega el servicio
        post("scope", preset="FULL")
        v = settle()
        assert v["scope"]["preset"] == "FULL" and len([a for a in v["scope"]["artifacts"] if a["seleccionado"]]) == full_n
        while v["guide"].get("next"):
            item = next(i for i in v["decisions"] if i["id"] == v["guide"]["next"])
            idx = next(n for n, o in enumerate(x for x in item["options"] if x) if o.get("selectable", True))
            post("decide", key=item["id"], choice=str(idx))
            v = settle()
        plan_view = owner.get(f"/catalog/flow/installation/run?flow=f1&iid={iid}").text
        assert v["guide"]["phase"] == "READY_FOR_APPROVAL" and "Todo resuelto" in plan_view and plan_view.count('data-step-state="LATER"') == 0
        assert "data-installation-review" not in plan_view and "review=1" in plan_view                     # «Iniciar instalación» lleva a la revisión
        review = owner.get(f"/catalog/flow/installation/run?flow=f1&iid={iid}&review=1").text
        assert "data-installation-review" in review and "Aprobar e iniciar instalación" in review and "data-installation-steps" not in review
        assert review.count("<button type=\"submit\" class=\"btn-primary\" data-installation-approve") == 1                                              # UN solo botón de aprobación
        post("approve", plan_sha256=v["plan"]["integrity"]["plan_sha256"])
        naming = settle()["destination"]["naming"]
        other_naming = "SUFFIX" if naming == "ORIGINAL" else "ORIGINAL"
        assert "La aprobación anterior quedó sin efecto" in post("naming", naming=other_naming)          # cambio material: la aprobación cae
        post("naming", naming=naming)
        v = settle()
        while v["guide"].get("next"):
            item = next(i for i in v["decisions"] if i["id"] == v["guide"]["next"])
            post("decide", key=item["id"], choice=str(next(n for n, o in enumerate(x for x in item["options"] if x) if o.get("selectable", True))))
            v = settle()
        assert "Aprobar e iniciar instalación" in owner.get(f"/catalog/flow/installation/run?flow=f1&iid={iid}&review=1").text
        (h / "engine_fault.txt").write_text("crash", encoding="utf-8")
        ready = owner.get(f"/catalog/flow/installation/run?flow=f1&iid={iid}&review=1").text
        assert 'name="profile_id" value="kensing"' in ready and "Client Secret" not in ready                # no se vuelve a pedir la conexión
        post("approve_run", plan_sha256=v["plan"]["integrity"]["plan_sha256"])                          # conexión recuperada de la sesión
        v = settle()
        paused = owner.get(f"/catalog/flow/installation/run?flow=f1&iid={iid}").text
        assert v["executions"][-1]["outcome"] == "INTERRUPTED" and "data-installation-resume" in paused       # «Reanudar»: ícono de la barra de contexto
        assert 'form="installation-resume-form"' in paused and 'id="installation-resume-form"' in paused     # envía el formulario con la conexión
        post("resume", eid=v["executions"][-1]["execution_id"], **conn)
        v = settle()
        assert v["executions"][-1]["outcome"] == "COMPLETED" and v["rights"]["consumed"] == 1 and v["rights"]["committed"] == 0
        html = post("execute", **conn)
        assert "Bloqueo del servicio de instalación" in html and "ALREADY_EXECUTED" in html               # el bloqueo se muestra, no se sortea
    finally:
        (h / "engine_fault.txt").unlink(missing_ok=True)
        (h / "engine_spaces.txt").unlink(missing_ok=True)
        proc.terminate()


def test_transfer_offered_until_received_then_retry_only_pending(wired, monkeypatch):
    from webapp.routers import catalog_installation as ci
    seen, engine = [], {"listed": False}
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: _engine(seen, listed=engine["listed"]) if not engine.get("c") else engine["c"])
    monkeypatch.setattr(ci.ipk, "build_member", _builder)
    binding = ib.bind(client="Kensing", model="AM_X", package_ref=GROUP, rationale="r", actor="owner@danwor.com", base_event_id=None)
    owner = _as(wired, "owner@danwor.com")
    head = lambda: _heading_supports(owner.get("/catalog/flow/installation?flow=f1").text)  # noqa: E731
    assert "Transferir paquete" in head() and "Reintentar transferencia" not in head()
    form = {"flow": "f1", "rationale": "ok", "binding_event_id": binding["head"]}
    owner.post("/catalog/flow/installation/transfer", data=form, headers=ORIGIN)                       # entregado pero no recibido
    h = head()
    assert "Transferir paquete" not in h and "Reintentar transferencia" in h
    assert "ya tiene una transferencia" in owner.post("/catalog/flow/installation/transfer", data=form, headers=ORIGIN).text
    events = len(ipk.store_mod.load_events("Kensing", gd.installation_transfer_technical_id("AM_X")))
    engine["c"] = _engine(seen := [], listed=True)
    r = owner.post("/catalog/flow/installation/transfer", data={**form, "mode": "retry"}, headers=ORIGIN)
    assert "Paquetes transferidos" in r.text and len([q for q in seen if q.method == "POST"]) == 2
    assert len(ipk.store_mod.load_events("Kensing", gd.installation_transfer_technical_id("AM_X"))) == events   # sin autorización nueva
    h = head()
    assert "Transferir paquete" not in h and "Reintentar transferencia" not in h and "Recibido" in owner.get("/catalog/flow/installation?flow=f1").text
    other = {**GROUP, "members": ["f1"], "grouping_id": gd.hub_grouping_id("Kensing", ["f1"])}
    ib.bind(client="Kensing", model="AM_X", package_ref=other, rationale="r", actor="owner@danwor.com", base_event_id=ib.read("Kensing", "AM_X")["head"])
    assert "Transferir paquete" in head()                                                             # otro alcance: la entrega anterior no cuenta


def test_read_only_homologation_blocks_target_writes_and_spaces_route_absence_keeps_manual(monkeypatch):
    """Homologación con destino REAL: el Hub rechaza aprobar/ejecutar/reanudar/detener ANTES de llamar al servicio; si el servicio no publica la
    lectura de Spaces (404), no se infiere nada y queda la entrada manual."""
    from webapp.services import installation_flow as fs
    calls = []

    class C:
        def flow(self, method, path, body=None):
            calls.append((method, path))
            raise vh.VanHausError(vh.HTTP_ERROR, http_status=404)
    monkeypatch.setenv("INSTALLATION_HOMOLOGATION_READ_ONLY", "1")
    for action in ("approve", "execute", "resume", "stop"):
        with pytest.raises(fs.FlowError) as e:
            fs.act(C(), {}, action, {"iid": "ins_x"})
        assert e.value.code == "HOMOLOGATION_READ_ONLY"
    with pytest.raises(fs.FlowError):
        fs.approve_and_run(C(), {}, {"iid": "ins_x"})
    assert calls == []
    out = fs.list_spaces(C(), {"host": "h", "token_url": "t", "client_id": "c", "client_secret": "s"})
    assert out == {"state": "REFUSED", "spaces": []}


def test_quick_install_button_only_for_owner_with_current_binding(wired):
    """Acceso directo «Instalar» del encabezado: misma condición que la sección 06 (APP_OWNER + cliente + vínculo vigente)."""
    from starlette.requests import Request
    from webapp.routers import catalog_installation as ci

    def req(email):
        cookie = f"{auth_service.COOKIE_NAME}=" + auth_service.create_session({"email": email, "name": email, "first_name": "T", "family_name": "U"})
        return Request({"type": "http", "method": "GET", "path": "/catalog/flow", "query_string": b"", "server": ("testserver", 80),
                        "scheme": "http", "headers": [(b"cookie", cookie.encode()), (b"hx-current-url", b"http://testserver/modules/04_x?pack=p")]})
    assert ci.install_url(req("owner@danwor.com"), FLOWS["f1"], "p") is None                          # sin vínculo: no se ofrece
    ib.bind(client="Kensing", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="r", actor="o", base_event_id=None)
    url = ci.install_url(req("owner@danwor.com"), FLOWS["f1"], "p")
    assert url and url.startswith("/catalog/flow/installation/page?flow=f1&pack=p&back=")
    assert ci.install_url(req("consultor@danwor.com"), FLOWS["f1"], "p") is None                      # no APP_OWNER


def test_source_substitute_sends_target_with_authorization_and_declaration():
    """«Usar otra fuente…»: como el Workspace, el nombre lo indica el dueño y al confirmar autoriza la sustitución y declara la estructura."""
    from webapp.services import installation_flow as fs
    sent = []
    item = {"id": "source|SRC_A", "kind": "source", "options": [{"action": "DECLARE_AVAILABLE"}, {"action": "SUBSTITUTE"}, {"action": "REJECT"}]}

    class C:
        def flow(self, method, path, body=None):
            if method == "GET":
                return {"installation_id": "ins_x", "supply": {"supply": "sup_a"}, "decisions": [item]}
            sent.append(body)
            return {"installation_id": "ins_x"}
    with pytest.raises(fs.FlowError) as e:
        fs.act(C(), {"sup_a": {}}, "decide", {"iid": "ins_x", "key": "source|SRC_A", "choice": "1", "target": ""})
    assert e.value.code == "SOURCE_TARGET_INVALID" and sent == []
    fs.act(C(), {"sup_a": {}}, "decide", {"iid": "ins_x", "key": "source|SRC_A", "choice": "1", "target": "SRC_B", "rationale": "misma tabla"})
    assert sent[-1] == {"key": "source|SRC_A", "choice": {"action": "SUBSTITUTE", "target": "SRC_B", "authorized": True,
                                                         "structure_declared": True, "rationale": "misma tabla"}}
    fs.act(C(), {"sup_a": {}}, "decide", {"iid": "ins_x", "key": "source|SRC_A", "choice": "0"})
    assert sent[-1] == {"key": "source|SRC_A", "choice": {"action": "DECLARE_AVAILABLE"}}


def test_uncoded_failure_names_status_and_route_without_data(caplog):
    """Un HTTP sin código del servicio (ruta inexistente, borde) no se presenta como rechazo: estado + ruta saneada; el log no lleva datos."""
    from webapp.services import installation_flow as fs

    class C:
        def __init__(self, err):
            self.err = err

        def flow(self, method, path, body=None):
            raise self.err
    conn = {"host": "h", "token_url": "t", "client_id": "c", "client_secret": "SECRETO-NO"}
    with caplog.at_level("WARNING"), pytest.raises(fs.FlowError) as e:
        fs._call(C(vh.VanHausError(vh.HTTP_ERROR, http_status=504, body_shape="text")), "POST", "/installations", {"connection": conn})
    assert e.value.code == "HTTP_ERROR" and e.value.status == 504 and "HTTP 504" in str(e.value) and "POST /installations" in str(e.value)
    assert "SECRETO-NO" not in caplog.text and "http=504" in caplog.text
    with pytest.raises(fs.FlowError) as e:
        fs._call(C(vh.VanHausError(vh.TIMEOUT_ERROR)), "GET", "/installations/ins_ab12")
    assert e.value.code == "TIMEOUT" and "no respondió a tiempo" in str(e.value) and "{iid}" in str(e.value)
    with pytest.raises(fs.FlowError) as e:
        fs._call(C(vh.VanHausError(vh.HTTP_ERROR, http_status=404, service_code="INSTALLATION_NOT_FOUND")), "GET", "/installations/ins_ab12")
    assert e.value.code == "INSTALLATION_NOT_FOUND" and e.value.blocked


def test_listing_once_per_request_and_uncertain_recovery_never_creates():
    """504 en GET /installations: una sola lectura en la solicitud (sin reintentos) y sin crear. Vista candidata fallida ⇒ incierto ⇒ no crear."""
    from webapp.services import installation_flow as fs
    calls = []
    allowed = {"sup_a": {"supply_id": "sup_a", "label": "Sales Document Item"}}

    class C:
        def __init__(self, listing, views):
            self.listing, self.views = listing, views

        def flow(self, method, path, body=None):
            calls.append((method, path))
            if path == "/installations" and method == "GET":
                if isinstance(self.listing, Exception):
                    raise self.listing
                return {"installations": self.listing}
            if method == "GET":
                v = self.views[path.rsplit("/", 1)[1]]
                if isinstance(v, Exception):
                    raise v
                return v
            return {"installation_id": "ins_new"}
    memo = {}
    c = C(vh.VanHausError(vh.HTTP_ERROR, http_status=504, body_shape="text"), {})
    for _ in range(2):
        with pytest.raises(fs.FlowError):
            fs.installations(c, allowed, memo=memo)
    with pytest.raises(fs.FlowError):
        fs.act(c, allowed, "create", {"supply_id": "sup_a", "host": "h", "token_url": "t", "datasphere_client_id": "c",
                                      "datasphere_client_secret": "s"}, memo=memo)
    assert calls == [("GET", "/installations")]                                          # una sola lectura, ningún POST
    calls.clear()
    rows = [{"installation_id": "ins_b", "supply": "Otro modelo"}, {"installation_id": "ins_a", "supply": "Sales Document Item"}]
    other = {"installation_id": "ins_b", "supply": {"supply": "sup_otro"}, "guide": {}}
    c = C(rows, {"ins_a": vh.VanHausError(vh.HTTP_ERROR, http_status=504), "ins_b": other})
    with pytest.raises(fs.FlowError) as e:
        fs.installations(c, allowed)
    # La identidad es el supply_id de la VISTA, no el rótulo: el rótulo solo ordena (la candidata por rótulo se lee primero).
    assert e.value.code == "INSTALLATIONS_UNCERTAIN" and calls.index(("GET", "/installations/ins_a")) < calls.index(("GET", "/installations/ins_b"))
    c = C(rows, {"ins_a": {"installation_id": "ins_a", "supply": {"supply": "sup_a"}, "guide": {}}, "ins_b": other})
    assert [r["installation_id"] for r in fs.installations(c, allowed)] == ["ins_a"]
    renamed = [{"installation_id": "ins_a", "supply": "Rótulo distinto del Hub"}]                     # rótulo distinto: igual se reconoce
    c = C(renamed, {"ins_a": {"installation_id": "ins_a", "supply": {"supply": "sup_a"}, "guide": {}}})
    assert [r["installation_id"] for r in fs.installations(c, allowed)] == ["ins_a"]


def test_view_unavailable_holds_iid_stops_polling_and_never_lists_or_creates(wired, monkeypatch):
    """504 en GET /installations/{iid}: una sola lectura, iid conservado, sin listar ni ofrecer crear, sin polling; reintento manual."""
    from webapp.routers import catalog_installation as ci
    from webapp.services import installation_flow as fs
    calls = []

    class C:
        def flow(self, method, path, body=None):
            calls.append((method, path))
            raise vh.VanHausError(vh.HTTP_ERROR, http_status=504, body_shape="text")
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: C())
    monkeypatch.setattr(fs, "allowed_supplies", lambda client, model: {"sup_a": {"supply_id": "sup_a", "label": "X", "entry_id": "f1"}})
    owner = _as(wired, "owner@danwor.com")
    r = owner.get("/catalog/flow/installation/run?flow=f1&iid=ins_abc123")
    assert r.status_code == 200 and 'data-installation-unavailable="HTTP_ERROR"' in r.text and "ins_abc123" in r.text
    assert "data-installation-retry" in r.text and "iid=ins_abc123" in r.text.split("data-installation-retry")[0].rsplit("hx-get=", 1)[1]                       # reintento manual con el mismo iid
    assert 'hx-trigger="every' not in r.text and "data-installation-steps" not in r.text               # sin polling ni acciones
    assert calls == [("GET", "/installations/ins_abc123")]                                             # una sola lectura; ni listado ni POST
    assert fs.unavailable(fs.FlowError("INSTALLATION_NOT_FOUND", "x", blocked=True, status=404)) is False   # ausencia real ≠ indisponibilidad


def test_create_requires_package_received_and_never_posts_otherwise(monkeypatch):
    """Paquete autorizado pero ausente de GET /supplies (o lectura incierta): no se crea, sin POST; recibido: se crea con ESE supply_id."""
    from webapp.services import installation_flow as fs
    allowed = {"sup_429e290e123215e3": {"supply_id": "sup_429e290e123215e3", "label": "Sales Document Item", "entry_id": "f1"}}

    def client(listed, fail=False):
        calls = []

        class C:
            def supplies(self):
                calls.append(("GET", "/supplies"))
                if fail:
                    raise vh.VanHausError(vh.TIMEOUT_ERROR)
                return [{"supply_id": s} for s in listed]

            def flow(self, method, path, body=None):
                calls.append((method, path, (body or {}).get("supply")))
                if method == "GET":
                    return {"installations": []}
                return {"installation_id": "ins_new"}
        return C(), calls
    form = {"supply_id": "sup_429e290e123215e3", "host": "https://t.eu10.hcs.cloud.sap", "token_url": "https://t.authentication.eu10.hana.ondemand.com/oauth/token",
            "datasphere_client_id": "cid", "datasphere_client_secret": "test-secret"}
    for listed, fail, code in ((["sup_otro"], False, "SUPPLY_NOT_RECEIVED"), ([], True, "SUPPLIES_UNCERTAIN")):
        c, calls = client(listed, fail)
        with pytest.raises(fs.FlowError) as e:
            fs.act(c, allowed, "create", form, memo={})
        assert e.value.code == code and not any(x[0] == "POST" for x in calls)
    c, calls = client(["sup_429e290e123215e3"])
    assert fs.act(c, allowed, "create", form, memo={})["installation_id"] == "ins_new"
    assert ("POST", "/installations", "sup_429e290e123215e3") in calls


def test_spaces_route_404_json_other_falls_back_to_manual_fdsdev_on_same_iid():
    """Real: POST /spaces → 404 sin código (``json_other``). Fallback manual, sin bloqueo; «Otro espacio» FDSDEV va a ESA instalación."""
    from webapp.services import installation_flow as fs
    calls = []
    allowed = {"sup_429e290e123215e3": {"supply_id": "sup_429e290e123215e3", "label": "Sales Document Item"}}
    view = {"installation_id": "ins_abc123", "supply": {"supply": "sup_429e290e123215e3"}, "destination": {"space": None}}

    class C:
        def flow(self, method, path, body=None):
            calls.append((method, path, (body or {}).get("space")))
            if path == "/spaces" or path.startswith("/spaces/"):
                raise vh.VanHausError(vh.HTTP_ERROR, http_status=404, body_shape="json_other")
            if method == "GET" and path == "/installations/ins_abc123":
                return view
            if path == "/installations/ins_abc123/space":
                return {**view, "destination": {"space": body["space"]}}
            raise AssertionError(path)
    conn = {"host": "https://t.eu10.hcs.cloud.sap", "token_url": "https://t.authentication.eu10.hana.ondemand.com/oauth/token",
            "datasphere_client_id": "cid", "datasphere_client_secret": "test-secret"}
    c = fs.connection_from(conn)
    assert fs.list_spaces(C(), c) == {"state": "REFUSED", "spaces": []}                         # sin espacio elegido: solo entrada manual
    out = fs.list_spaces(C(), c, chosen="FDSDEV")                                                # elegido: se ofrece, sin verificación inferida
    assert out == {"state": "REFUSED", "spaces": [{"space": "FDSDEV", "business_name": None, "access": "NOT_VERIFIED"}]}
    calls.clear()
    v = fs.act(C(), allowed, "space", {**conn, "iid": "ins_abc123", "space_pick": "__OTHER__", "space_other": "fdsdev"}, memo={})
    assert v["destination"]["space"] == "FDSDEV" and v["installation_id"] == "ins_abc123"
    assert [x for x in calls if x[0] == "POST"] == [("POST", "/installations/ins_abc123/space", "FDSDEV")]   # nada de crear ni transferir


def test_published_spaces_contract_forbidden_listing_keeps_fdsdev_verified():
    """Engine publicado (``installation-spaces/v1``): listado rechazado por SAP = 422 ``SOURCE_AUTHORIZATION_FAILED``; el Space elegido se
    verifica con ``POST /spaces/{space}`` (``accessible``) y sigue seleccionable."""
    from webapp.services import installation_flow as fs
    calls = []

    class C:
        def flow(self, method, path, body=None):
            calls.append(path)
            if path == "/spaces":
                raise vh.VanHausError(vh.HTTP_ERROR, http_status=422, service_code="SOURCE_AUTHORIZATION_FAILED", body_shape="service_error")
            if path == "/spaces/FDSDEV":
                return {"contract": "installation-spaces/v1", "space": "FDSDEV", "accessible": True, "complete": True, "objects": []}
            raise AssertionError(path)
    c = fs.connection_from({"host": "https://t.eu10.hcs.cloud.sap", "token_url": "https://t.authentication.eu10.hana.ondemand.com/oauth/token",
                            "datasphere_client_id": "cid", "datasphere_client_secret": "test-secret"})
    assert fs.list_spaces(C(), c, chosen="FDSDEV") == {"state": "REFUSED", "spaces": [{"space": "FDSDEV", "business_name": None, "access": "VERIFIED"}]}
    assert calls == ["/spaces", "/spaces/FDSDEV"]
    assert vh._service_code({"contract": "installation-spaces/v1", "error": {"code": "SOURCE_AUTHORIZATION_FAILED"}}) == "SOURCE_AUTHORIZATION_FAILED"


def test_supply_flow_is_the_path_the_catalog_composes_over_the_package_pool():
    """``flow`` = ruta del flujo que el Catálogo compone con los archivos DEL PAQUETE (no la carpeta del Catálogo completo, que puede llevar
    desambiguación por colisión). Un pool que compone más de un flujo no se resuelve por inferencia."""
    import json as _json
    from webapp.services import installation_package as ipk

    def tbl():
        return {"kind": "entity", "@ObjectModel.modelingPattern": {"#": "DATA_STRUCTURE"}, "elements": {"id": {"type": "cds.String", "key": True}}}

    def cube(src, label):
        return {"kind": "entity", "elements": {"id": {"type": "cds.String"}}, "@EndUserText.label": label, "@Analytics.dataCategory": {"#": "CUBE"},
                "query": {"SELECT": {"from": {"ref": [src]}, "columns": [{"ref": ["id"]}]}}}

    def files(defs):
        return {f"Cli/{'analytic-models' if 'CUBE' in _json.dumps(d) else 'local-tables'}/{n}.json": _json.dumps({"definitions": {n: d}})
                for n, d in defs.items()}
    one = files({"1TR_A": tbl(), "AM_Y": cube("1TR_A", "Modelo - Exportaciones")})
    flow, n = ipk.pool_flow(one)
    assert n == 1 and flow.startswith("Cli/") and not flow.endswith("_AM_Y")
    two = files({"1TR_A": tbl(), "AM_X": cube("1TR_A", "Modelo - Exportaciones"), "AM_Y": cube("1TR_A", "Modelo - Exportaciones")})
    assert ipk.pool_flow(two) == (None, 2)                                       # dos flujos: no se elige uno


def test_view_body_too_large_keeps_code_and_iid_without_creating(wired, monkeypatch):
    """413 BODY_TOO_LARGE (service-error) en GET /installations/{iid}: código conservado, iid retenido, una lectura, sin crear ni listar."""
    from webapp.routers import catalog_installation as ci
    from webapp.services import installation_flow as fs
    calls = []

    class C:
        def flow(self, method, path, body=None):
            calls.append((method, path))
            raise vh.VanHausError(vh.HTTP_ERROR, http_status=413, service_code="BODY_TOO_LARGE", body_shape="service_error")
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: C())
    monkeypatch.setattr(fs, "allowed_supplies", lambda client, model: {"sup_a": {"supply_id": "sup_a", "label": "X", "entry_id": "f1"}})
    r = _as(wired, "owner@danwor.com").get("/catalog/flow/installation/run?flow=f1&iid=ins_abc123")
    assert 'data-installation-unavailable="BODY_TOO_LARGE"' in r.text and "HTTP 413" in r.text and "ins_abc123" in r.text
    assert "puede haber quedado guardado" in r.text and "HTTP_ERROR" not in r.text and "data-installation-retry" in r.text
    assert calls == [("GET", "/installations/ins_abc123")]


def test_execution_refused_before_start_is_shown_with_its_code_and_never_returns_to_start():
    """APPROVED → EXECUTION_FAILED_TO_COMPLETE (sin execution_id): etapa «refused» con el código; un evento posterior la cierra."""
    from webapp.services import installation_flow as fs
    base = {"installation_id": "ins_x", "approval": {"state": "VALID"}, "executions": [], "guide": {"phase": "READY_FOR_APPROVAL"}}
    hist = [{"kind": "APPROVED", "at": "2026-12-15T02:34:27+00:00"},
            {"kind": "EXECUTION_FAILED_TO_COMPLETE", "code": "TARGET_CHANGED", "at": "2026-12-15T02:34:28+00:00"}]
    st = fs.stage({**base, "history": hist})
    assert st["id"] == "refused" and st["code"] == "TARGET_CHANGED" and "conexión" in st["text"] and st["last"] is None
    assert fs.stage({**base, "history": hist + [{"kind": "INVENTORY", "at": "2026-12-15T02:40:00+00:00"}]})["id"] == "ready"
    assert fs.stage({**base, "history": hist, "operation": {"kind": "EXECUTE", "progress": {}}})["id"] == "running"   # en curso: progreso


def test_session_expired_during_polling_or_action_keeps_iid_and_never_acts(wired, monkeypatch):
    """Sesión vencida: el polling se reemplaza por el aviso (sin más polling), la acción no llega al servicio y la página propia pide
    ingresar con regreso a la MISMA instalación."""
    from urllib.parse import parse_qs, unquote, urlsplit
    from webapp.services import installation_flow as fs
    calls = []
    monkeypatch.setattr(fs, "approve_and_run", lambda *a, **k: calls.append("run"))
    monkeypatch.setattr(fs, "act", lambda *a, **k: calls.append("act"))
    anon = TestClient(wired)
    hx = {"HX-Request": "true", "HX-Current-URL": "http://testserver/catalog/flow?flow=f1"}
    r = anon.get("/catalog/flow/installation/run?flow=f1&iid=ins_abc123", headers=hx)
    assert r.status_code == 200 and "data-installation-session-expired" in r.text and "ins_abc123" in r.text
    assert "hx-trigger" not in r.text and "every 2s" not in r.text                                       # el polling termina
    href = re.search(r'href="([^"]+)" data-installation-relogin', r.text).group(1).replace("&amp;", "&")
    nxt = unquote(parse_qs(urlsplit(href).query)["next"][0])
    assert nxt.startswith("/catalog/flow/installation/page?") and "iid=ins_abc123" in nxt and "back=" in nxt
    r = anon.post("/catalog/flow/installation/run", data={"flow": "f1", "iid": "ins_abc123", "action": "approve_run", "plan_sha256": "x"}, headers=hx)
    assert r.status_code == 200 and "data-installation-session-expired" in r.text and calls == []         # no se inicia nada
    r = anon.get("/catalog/flow/installation/page?flow=f1&iid=ins_abc123", follow_redirects=False)
    assert r.status_code == 307 and "iid%3Dins_abc123" in r.headers["location"] and r.headers["location"].endswith("#acceso")


def test_connection_reference_survives_relogin_per_user_and_starting_never_replaces_it(wired, monkeypatch, tmp_path):
    """La conexión que leyó el destino se conserva por usuario e instalación (no por cookie): un nuevo ingreso la recupera, otro usuario no
    la ve, nunca se guarda el secreto y aprobar/iniciar con otra conexión no la reemplaza (el servicio decide TARGET_CHANGED)."""
    from types import SimpleNamespace as NS
    from webapp.services import datasphere_assessment_service as dsa
    from webapp.services import installation_flow as fs
    import config
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)

    def req(email, name="Uno"):
        tok = auth_service.create_session({"email": email, "name": name, "first_name": "T", "family_name": "U"})
        return NS(cookies={auth_service.COOKIE_NAME: tok}, state=NS())
    first, again, other = req("owner@danwor.com"), req("owner@danwor.com", "Dos"), req("otro@danwor.com")
    assert first.cookies != again.cookies                                                     # otra sesión del mismo dueño
    fs.save_connection(first, "ins_abc123", {"host": "https://a.example", "token_url": "https://a.example/t", "client_id": "cid",
                                             "client_secret": "never-stored"})
    assert fs.load_connection(again, "ins_abc123") == {"host": "https://a.example", "token_url": "https://a.example/t", "client_id": "cid"}
    assert fs.load_connection(other, "ins_abc123") == {}
    assert "never-stored" not in "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "catalog-installation" / "connections").glob("*.json"))
    # Router: ninguna operación reemplaza la referencia ACEPTADA por su mero retorno; aprobar, iniciar o reanudar nunca la reemplazan.
    from webapp.routers import catalog_installation as ci
    src = open(ci.__file__, encoding="utf-8").read()
    assert "inst_conn_change" not in src and "save_connection(" not in src
    assert "flow_svc.propose_connection(" in src and "flow_svc.settle_connection(" in src and "conn = stored or conn" in src
    # el secreto ingresado al aprobar/iniciar/reanudar queda solo en memoria de la sesión (no se vuelve a pedir en la ampliación)
    assert '"revision", "approve_run", "execute", "resume") \\' in src


def _conn_req(tmp_path, monkeypatch, email="owner@danwor.com"):
    from types import SimpleNamespace as NS
    import config
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    tok = auth_service.create_session({"email": email, "name": "Uno", "first_name": "T", "family_name": "U"})
    return NS(cookies={auth_service.COOKIE_NAME: tok}, state=NS())


A_CONN = {"host": "https://sim.invalid", "token_url": "https://sim.invalid/oauth/token", "client_id": "cid-sim"}


def test_reader_fingerprint_is_the_service_contract_and_ignores_the_secret():
    """Misma huella que el servicio (``installation-reader/v1``, vector compartido con el Engine): host + token URL + client id; el
    secreto no participa (renovarlo no es cambiar de identidad) y el client id sí (otra identidad técnica)."""
    from webapp.services import installation_flow as fs
    assert fs.reader_ref(A_CONN) == "3664e2666b3913a5"
    assert fs.reader_ref({**A_CONN, "host": "https://Sim.invalid/", "client_secret": "otro"}) == "3664e2666b3913a5"
    assert fs.reader_ref({**A_CONN, "client_id": "cid-otro"}) != "3664e2666b3913a5"
    assert fs.reader_of({"host": A_CONN["host"], "token_url": A_CONN["token_url"], "datasphere_client_id": "cid-sim",
                         "datasphere_client_secret": "s"}) == "3664e2666b3913a5"


def test_a_proposed_connection_is_accepted_only_when_the_service_credits_a_read_with_it(tmp_path, monkeypatch):
    """Conexión PROPUESTA ≠ ACEPTADA: el retorno de una operación asíncrona no la acepta; la acepta la vista del servicio cuando acredita una
    lectura hecha con SU identidad (``read_by``), y una lectura fallida la rechaza conservando la anterior. Renovar solo el secreto no propone."""
    from webapp.services import installation_flow as fs
    req = _conn_req(tmp_path, monkeypatch)
    fs.save_connection(req, "ins_one", A_CONN)
    other = {**A_CONN, "client_id": "cid-otro"}
    fs.propose_connection(req, "ins_one", {**A_CONN, "client_secret": "renovado"}, ident=fs.reader_ref(A_CONN))
    assert fs.connection_record(req, "ins_one")["proposed"] is None                  # misma identidad: solo se renovó el secreto
    fs.propose_connection(req, "ins_one", other, ident=fs.reader_ref(other), inv_at="t0")
    rec = fs.connection_record(req, "ins_one")
    assert rec["accepted"] == A_CONN and rec["proposed"]["conn"] == other and fs.load_connection(req, "ins_one") == other
    base = {"inventory": {"state": "ACQUIRED", "at": "t0"}, "destination": {"read_by": fs.reader_ref(A_CONN)}}
    assert fs.settle_connection(req, "ins_one", {**base, "operation": {"kind": "ACQUIRE_INVENTORY"}})["state"] == "pending"   # en curso
    assert fs.settle_connection(req, "ins_one", base)["state"] == "pending"           # lectura vieja, de la identidad anterior
    assert fs.settle_connection(req, "ins_one", {**base, "inventory": {"state": "FAILED", "at": "t0", "code": "X"}})["state"] == "pending"
    got = fs.settle_connection(req, "ins_one", {"inventory": {"state": "FAILED", "at": "t1", "code": "CREDENTIALS_REJECTED"},
                                                "destination": {"read_by": fs.reader_ref(A_CONN)}})
    assert got == {"state": "rejected", "code": "CREDENTIALS_REJECTED"}
    rec = fs.connection_record(req, "ins_one")
    assert rec == {"accepted": A_CONN, "proposed": None} and fs.load_connection(req, "ins_one") == A_CONN   # rechazada: sigue la anterior
    fs.propose_connection(req, "ins_one", other, ident=fs.reader_ref(other), inv_at="t1")
    got = fs.settle_connection(req, "ins_one", {"inventory": {"state": "ACQUIRED", "at": "t2"}, "destination": {"read_by": fs.reader_ref(other)}})
    assert got["state"] == "accepted" and fs.connection_record(req, "ins_one") == {"accepted": other, "proposed": None}
    raw = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "catalog-installation" / "connections").glob("*.json"))
    assert "renovado" not in raw and "secret" not in raw


def test_another_destination_or_identity_before_approving_requires_reading_and_reviewing_again(monkeypatch):
    """Aprobar envía la conexión de la ejecución (el servicio compara ANTES de aprobar); si otra conexión anuló la lectura, la etapa es
    «releer el destino» (no la revisión ni la aprobación) y la vista lo explica sin secretos."""
    from webapp.services import installation_flow as fs
    from webapp.templating import templates
    sent = []
    v = {"installation_id": "ins_one", "supply": {"supply": "sup_a"}, "guide": {"phase": "READY_FOR_APPROVAL"}, "decisions": [],
         "inventory": {"state": "ACQUIRED"}, "approval": {"state": "NONE"}, "destination": {"space": "S"}}
    monkeypatch.setattr(fs, "view", lambda c, iid, memo=None: v)
    monkeypatch.setattr(fs, "_call", lambda c, m, p, body=None: sent.append((p, body)) or v)
    form = {"iid": "ins_one", "plan_sha256": "x", "host": A_CONN["host"], "token_url": A_CONN["token_url"],
            "datasphere_client_id": "cid-otro", "datasphere_client_secret": "s-nuevo"}
    fs.act(object(), {"sup_a": {"supply_id": "sup_a"}}, "approve", form)
    assert sent[-1][0].endswith("/approve") and sent[-1][1]["connection"]["client_id"] == "cid-otro"
    inval = {**v, "approval": {"state": "INVALIDATED", "reason": "READER_CHANGED"},
             "destination": {"space": "S", "read_invalidated": {"code": "READER_CHANGED", "at": "2026-12-21T20:00:00+00:00"}}}
    st = fs.stage(inval)
    assert st["id"] == "reread" and "identidad técnica" in st["text"]
    for code in ("TARGET_CHANGED", "READER_CHANGED", "DESTINATION_REREAD_REQUIRED"):
        assert "a leer el destino" in fs.BLOCKS[code] and "revis" in fs.BLOCKS[code]
    html = templates.env.get_template("partials/catalog_installation_run.html").render(
        v=inval, stage=st, family_labels=fs.FAMILY_LABEL, secret_held=True, conn_proposed=True, conn={**A_CONN, "client_id": "cid-otro"},
        steps=fs.steps(inval, []), configured=True, url_for=lambda *a, **k: "#", flow="f1", pack="p", n=0, base="/b", past=[],
        profiles_url="", clock=fs.clock, duration=fs.duration, state_labels=fs.STATE_LABEL, op_labels=fs.OP_LABEL,
        plan_counts=fs.plan_counts, attention_states=fs.ATTENTION, summary=fs.summary(inval), catalog_actions=fs.CATALOG_ACTIONS)
    assert 'data-installation-reread-required="READER_CHANGED"' in html and 'name="action" value="inventory"' in html
    assert "data-installation-conn-proposed" in html and "Aprobar e iniciar" not in html and "s-nuevo" not in html


def test_catalog_action_follows_registered_state_keeps_reference_and_new_installation_is_explicit(monkeypatch, tmp_path):
    """La acción del catálogo sale del estado REGISTRADO; con la consulta caída conserva el iid y nunca ofrece crear; un enlace viejo recupera
    la instalación referenciada; «Nueva instalación» crea solo sobre la más reciente que se tenía a la vista (un reenvío no crea otra)."""
    import config
    from webapp.services import installation_flow as fs
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    allowed = {"sup_a": {"supply_id": "sup_a", "label": "A"}}

    def vw(**kw):
        base = {"installation_id": "ins_one", "supply": {"supply": "sup_a"}, "history": [], "executions": [], "guide": {}, "destination": {"space": "FDSDEV"}}
        return {**base, **kw}
    views = {"ins_one": vw()}
    monkeypatch.setattr(fs, "view", lambda c, iid, memo=None: views[iid])
    monkeypatch.setattr(fs, "installations", lambda c, a, memo=None: [{"installation_id": "ins_one", "created_at": "2026-12-14"}])
    monkeypatch.setattr(fs, "_soft", lambda c, p: {"resumable": True})
    st = lambda: fs.catalog_state(object(), "Cli", "AM", allowed)["state"]          # noqa: E731
    assert st() == "preparing" and fs.remembered("Cli", "AM") == ["ins_one"]       # el listado deja la referencia
    views["ins_one"] = vw(operation={"kind": "EXECUTE"}); assert st() == "running"
    views["ins_one"] = vw(executions=[{"execution_id": "e1", "outcome": "COMPLETED"}]); assert st() == "completed"
    views["ins_one"] = vw(executions=[{"execution_id": "e1", "outcome": "STOPPED_ON_REQUEST"}]); assert st() == "paused"
    views["ins_one"] = vw(executions=[{"execution_id": "e1", "outcome": "FAILED"}]); assert st() == "attention"
    assert fs.CATALOG_ACTIONS["completed"] == "Ver instalación"

    def down(c, iid, memo=None):
        raise fs.FlowError("SERVICE_UNAVAILABLE", "x")
    monkeypatch.setattr(fs, "view", down)
    got = fs.catalog_state(object(), "Cli", "AM", allowed)
    assert got["state"] == "unavailable" and got["iid"] == "ins_one" and got["label"] != "Instalar"
    assert fs.catalog_state(None, "Cli", "AM", allowed)["state"] == "none"           # sin servicio configurado no hay instalación que ver

    # «Nueva instalación»: solo crea si la más reciente sigue siendo la que se tenía a la vista.
    calls = []
    monkeypatch.setattr(fs, "received", lambda *a, **k: None)
    monkeypatch.setattr(fs, "_call", lambda c, m, p, body=None: calls.append(p) or {"installation_id": "ins_two"})
    monkeypatch.setattr(fs, "read_only", lambda: False)
    form = {"supply_id": "sup_a", "host": "https://h", "token_url": "https://h/t", "datasphere_client_id": "c", "datasphere_client_secret": "s"}
    monkeypatch.setattr(fs, "view", lambda c, iid, memo=None: calls.append("/installations/" + iid) or {"installation_id": iid})
    fs.act(object(), allowed, "create", dict(form))                                   # existe: se ABRE (lectura), nunca se crea otra
    assert calls == ["/installations/ins_one"]
    calls.clear()
    assert fs.act(object(), allowed, "create", {**form, "new_base": "ins_one"})["installation_id"] == "ins_two" and calls == ["/installations"]
    monkeypatch.setattr(fs, "installations", lambda c, a, memo=None: [{"installation_id": "ins_two"}, {"installation_id": "ins_one"}])
    fs.act(object(), allowed, "create", {**form, "new_base": "ins_one"})            # reenvío del mismo «Nueva instalación»: abre, no crea una tercera
    assert calls == ["/installations", "/installations/ins_two"]

    # «Agregar componentes»: misma instalación, clave idempotente por selección, con la conexión (relee el destino)
    sent = []
    monkeypatch.setattr(fs, "view", lambda c, iid, memo=None: {"installation_id": iid, "supply": {"supply": "sup_a"}, "revision": {"number": 1}})
    monkeypatch.setattr(fs, "_call", lambda c, m, p, body=None: sent.append((p, body)) or {"installation_id": "ins_one"})
    for _ in range(2):
        fs.act(object(), allowed, "revision", {**form, "iid": "ins_one", "items": "RF_A\nTC_A"})
    (p1, b1), (p2, b2) = sent
    assert p1 == p2 == "/installations/ins_one/revisions" and b1 == b2 and b1["items"] == ["RF_A", "TC_A"] and b1["connection"]
    assert b1["idempotency_key"].startswith("hub-ins_one-r2-") and "supply" not in b1
    with pytest.raises(fs.FlowError) as exc:                                         # una versión fuera del alcance aprobado no amplía
        fs.act(object(), allowed, "revision", {**form, "iid": "ins_one", "items": "RF_A", "supply_id": "sup_zzzz"})
    assert exc.value.code == "SUPPLY_NOT_IN_SCOPE"


def test_installation_references_are_durable_across_redeploy_without_secrets(monkeypatch, tmp_path):
    """Las referencias (iid por modelo y conexión NO secreta) viven en un directorio de PERSIST_PATHS y se suben por write-through. Tras un
    redeploy (disco vacío + restore del almacén) el catálogo vuelve al MISMO iid sin listar ni crear; si la conexión no vuelve, el iid se
    conserva y la pantalla explica la reconexión."""
    import shutil
    from types import SimpleNamespace as NS
    import config
    from core import remote_store
    from webapp.services import installation_flow as fs
    assert "catalog-installation" in config.PERSIST_PATHS and config.CATALOG_INSTALLATION_NAME == "catalog-installation"
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "PERSIST_ENABLED", True)
    bucket = tmp_path.parent / (tmp_path.name + "-bucket")
    pushed = []

    def push(path):
        rel = Path(path).resolve().relative_to(tmp_path.resolve())
        (bucket / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, bucket / rel)
        pushed.append(rel.as_posix())
        return True
    monkeypatch.setattr(remote_store, "push_path", push)
    tok = auth_service.create_session({"email": "owner@danwor.com", "name": "Uno", "first_name": "T", "family_name": "U"})
    req = NS(cookies={auth_service.COOKIE_NAME: tok}, state=NS())
    fs.remember("Cli", "AM", "ins_one", "2026-12-14T10:00:00+00:00")
    fs.save_connection(req, "ins_one", {"profile_id": "prof_1", "client_secret": "never-stored"})
    assert pushed and all(r.startswith("catalog-installation/") for r in pushed)
    assert "never-stored" not in "".join(p.read_text(encoding="utf-8") for p in bucket.rglob("*.json"))
    shutil.rmtree(tmp_path / "catalog-installation")                                   # redeploy: FS efímero vacío
    assert fs.remembered("Cli", "AM") == [] and fs.load_connection(req, "ins_one") == {}
    shutil.copytree(bucket / "catalog-installation", tmp_path / "catalog-installation")  # restore al arrancar
    assert fs.remembered("Cli", "AM") == ["ins_one"] and fs.load_connection(req, "ins_one") == {"profile_id": "prof_1"}
    monkeypatch.setattr(fs, "view", lambda c, iid, memo=None: {"installation_id": iid, "supply": {"supply": "sup_a"}, "history": [],
                                                              "executions": [{"execution_id": "e1", "outcome": "COMPLETED"}], "guide": {}})
    monkeypatch.setattr(fs, "installations", lambda *a, **k: pytest.fail("con la referencia restaurada no hace falta listar"))
    got = fs.catalog_state(object(), "Cli", "AM", {"sup_a": {"supply_id": "sup_a", "label": "A"}})
    assert got["iid"] == "ins_one" and got["state"] == "completed"
    tpl = (Path(__file__).resolve().parents[2] / "webapp/templates/partials/catalog_installation_run.html").read_text(encoding="utf-8")
    assert "data-installation-reconnect" in tpl and "Seguís en la misma instalación" in tpl


def test_manual_secret_custody_is_in_memory_isolated_and_expires_with_session(monkeypatch, tmp_path):
    """El Client Secret de una conexión manual se conserva SOLO en memoria, por usuario + sesión + instalación + conexión; vence con la sesión
    (sin renovarse), se invalida al reemplazar la conexión o cerrar sesión y nunca toca disco."""
    import time
    from types import SimpleNamespace as NS
    import config
    from webapp.services import auth_service, installation_flow as fs
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    fs._SECRETS.clear()
    user = {"email": "owner@danwor.com", "name": "Owner", "first_name": "Owner"}
    req = lambda tok: NS(cookies={auth_service.COOKIE_NAME: tok})                       # noqa: E731
    a, b = req(auth_service.create_session(user)), req(auth_service.create_session({**user, "email": "otro@danwor.com"}))
    conn = {"host": "https://t.example", "token_url": "https://t.example/oauth", "datasphere_client_id": "cid", "datasphere_client_secret": "s3cr3t"}
    pub = {k: v for k, v in conn.items() if k != "datasphere_client_secret"}
    fs.hold_secret(a, "ins_aaa", conn)
    assert fs.held_secret(a, "ins_aaa", pub) == "s3cr3t"                               # misma sesión, instalación y conexión: sin reingresar
    assert fs.held_secret(b, "ins_aaa", pub) is None                                   # otro usuario
    assert fs.held_secret(a, "ins_bbb", pub) is None                                   # otra instalación
    assert fs.held_secret(a, "ins_aaa", {**pub, "host": "https://otro.example"}) is None   # otra conexión
    time.sleep(1.1)                                                                     # otra sesión del MISMO usuario (otro token)
    assert fs.held_secret(req(auth_service.create_session(user)), "ins_aaa", pub) is None
    assert not any("s3cr3t" in p.read_text(errors="ignore") for p in tmp_path.rglob("*") if p.is_file())
    key = next(iter(fs._SECRETS))                                                       # vencimiento = exp de la sesión (no se renueva)
    fs._SECRETS[key] = (fs._SECRETS[key][0], time.time() - 1, fs._SECRETS[key][2])
    assert fs.held_secret(a, "ins_aaa", pub) is None and not fs._SECRETS
    fs.hold_secret(a, "ins_aaa", conn)
    fs.drop_secret(a, "ins_aaa")                                                        # reemplazar conexión / abandonar
    assert fs.held_secret(a, "ins_aaa", pub) is None
    fs.hold_secret(a, "ins_aaa", conn)
    fs.drop_secret(a)                                                                   # cerrar sesión
    assert not fs._SECRETS


def test_abandoned_installation_stays_in_history_but_is_never_resumed(monkeypatch, tmp_path):
    import config
    from webapp.services import installation_flow as fs
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "PERSIST_ENABLED", False)
    fs.remember("Kensing", "M1", "ins_old", "2026-12-14T10:00:00+00:00")
    fs.abandon("Kensing", "M1", "ins_old")
    assert fs.remembered("Kensing", "M1") == ["ins_old"] and fs.abandoned("Kensing", "M1") == {"ins_old"}
    tpl = (Path(__file__).resolve().parents[2] / "webapp/templates/partials/catalog_installation_run.html").read_text(encoding="utf-8")
    assert "no elimina objetos en SAP ni revierte" in tpl and 'hidden("abandon")' in tpl


def test_closure_prefers_the_design_time_read_with_delta_companion(tmp_path, monkeypatch):
    """Tabla local con captura delta: el pool tiene la lectura por tipo (solo la tabla) y la de diseño con hash (tabla + ``_Delta``). El
    paquete lleva la de diseño; sin el ``_Delta`` el servicio declara la tabla insuficiente (``ARTIFACT_NOT_SUFFICIENT``)."""
    import json
    from types import SimpleNamespace
    from webapp.services import catalog_request_adapter as cra
    from webapp.services import installation_package as ip
    t = {"kind": "entity", "@DataWarehouse.delta": {"type": "UPSERT"}, "elements": {"A": {}}}
    by_type = tmp_path / "local-tables" / "1TR_T.json"
    by_type.parent.mkdir()
    by_type.write_text(json.dumps({"definitions": {"1TR_T": t}}), encoding="utf-8")
    design = tmp_path / "1TR_T_650d2587.json"
    design.write_text(json.dumps({"definitions": {"1TR_T": t, "1TR_T_Delta": {"kind": "entity"}}}), encoding="utf-8")
    view = tmp_path / "views" / "2VD_V.json"
    view.parent.mkdir()
    view.write_text(json.dumps({"definitions": {"2VD_V": {"kind": "entity"}}}), encoding="utf-8")
    sel = [("K/local-tables/1TR_T.json", by_type), ("K/1TR_T_650d2587.json", design), ("K/views/2VD_V.json", view)]
    monkeypatch.setattr(cra, "select_evidence", lambda root, scope: (sel, {}))
    files, missing = ip._closure_files(SimpleNamespace(pool_root=tmp_path, client_dir="K"), {"1TR_T", "2VD_V", "3VF_FALTA"})
    assert sorted(files) == ["K/1TR_T_650d2587.json", "K/views/2VD_V.json"] and missing == ["3VF_FALTA"]


def test_installations_before_the_current_transfer_do_not_exhaust_the_listing_cap():
    """El listado trae solo el rótulo: con más de 12 instalaciones de paquetes ANTERIORES del mismo modelo, el paquete recién transferido no
    debe quedar «incierto» (no disponible); las creadas antes de su transferencia no se leen."""
    from webapp.services import installation_flow as fs
    old = [{"installation_id": f"ins_old{i:02d}", "supply": "Sales Document Item", "created_at": f"2026-12-15T0{i % 9}:00:00Z"} for i in range(20)]
    read = []

    class C:
        def flow(self, method, path, body=None):
            if path == "/installations":
                return {"installations": old}
            read.append(path)
            return {"installation_id": path.rsplit("/", 1)[-1], "supply": {"supply": "sup_old"}}
    allowed = {"sup_new": {"supply_id": "sup_new", "label": "Sales Document Item", "since": "2026-12-15T13:21:00+00:00"}}
    assert fs.installations(C(), allowed) == [] and read == []
    with pytest.raises(fs.FlowError, match="No se pudo confirmar"):                 # sin fecha de transferencia: comportamiento anterior
        fs.installations(C(), {"sup_new": {"supply_id": "sup_new", "label": "Sales Document Item"}})


def test_running_controls_live_in_the_context_bar_and_progress_is_the_punch_callout():
    """«Instalando»: Pausar y Reanudar son íconos (SVG) de la barra de contexto superior; el avance va en el callout punch y
    «Podés salir de esta pantalla» es su pie, sin protagonismo. Reanudar envía el formulario de reanudación, que lleva la conexión."""
    import re as _re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    tpl = (root / "webapp" / "templates" / "partials" / "catalog_installation_run.html").read_text(encoding="utf-8")
    bar = _re.search(r'<div class="catalog-installation__context" data-installation-context>(.*?)\n    </div>', tpl, _re.S).group(1)
    for marker in ("data-installation-pause", "data-installation-resume"):
        btn = _re.search(r"<button[^>]*" + marker + r"[^>]*>(.*?)</button>", bar, _re.S)
        assert btn and "<svg" in btn.group(1) and "catalog-installation__context-action" in btn.group(0)
    assert 'form="installation-resume-form"' in bar and 'form_open(id="installation-resume-form")' in tpl
    assert ">Reanudar</button>" not in tpl and ">Pausar</button>" not in tpl.replace('{{ "Pausar" if running else "Abandonar" }}</button>', "")
    assert 'class="callout callout--punch catalog-installation__running"' in tpl
    assert '<p class="catalog-installation__leave" data-installation-leave>' in tpl
    assert bar.index("data-installation-elapsed") < bar.index("data-installation-pause")            # el tiempo, antes de la pausa
    css = (root / "webapp" / "static" / "tools.css").read_text(encoding="utf-8")
    assert "#catalog-installation .catalog-installation__leave { margin: 10px 0 0; color: var(--soft);" in css


LIVE_IID = "ins_live01"


def _live_service(events, *, op=None, detail=None, executions=None, seen=None):
    """Servicio simulado con una instalación en curso (o terminada), por el cliente HTTP REAL: prueba también la lista cerrada de rutas."""
    base = vh.INSTALLATION_PREFIX + f"/installations/{LIVE_IID}"
    view = {"installation_id": LIVE_IID, "operation": op, "executions": executions or [], "history": [], "destination": {"space": "DEV", "suffix": None},
            "plan": {"artifacts": [{"artefacto": "LT_A", "familia": "LOCAL_TABLE"}, {"artefacto": "V_B", "familia": "VIEW_SQL"}]}}

    def handler(r):
        (seen if seen is not None else []).append(str(r.url.raw_path, "ascii"))
        if r.url.path == base:
            return httpx.Response(200, json=view)
        if r.url.path == base + "/operation/events":
            return httpx.Response(200, json=events) if events is not None else httpx.Response(503, json={})
        if r.url.path.endswith("/supplies"):
            return httpx.Response(200, json={"supplies": [{"supply": SUP_A, "label": "A", "root": "AM_X", "space": "DEV"}]})
        if r.url.path.startswith(base + "/executions/"):
            return httpx.Response(200, json=detail or {})
        return httpx.Response(404, json={})
    return vh.InstallationClient(vh.InstallationSettings("https://service.test", KEY), transport=httpx.MockTransport(handler)), view


def _ev(kind, **data):
    return {"seq": 0, "t_ms": 10, "kind": kind, "phase": "EXECUTING", "data": data}


RUNNING = {"kind": "EXECUTE", "started_at": "2026-12-17T12:00:00.000+00:00", "progress": {"done": 4, "total": 9}}
LIVE_EVENTS = {"source": "LIVE", "events": [
    _ev("EXECUTION_STARTED", operations=9, attempt=1, objects={"LT_A": 3, "V_B": 2, "V_C": 2}),
    _ev("OPERATION", operation="PRECHECK_TARGET", object="*", state="SUCCEEDED", duration_ms=900),
    _ev("OPERATION", operation="CREATE_OBJECT_NO_DEPLOY", object="LT_A", state="SUCCEEDED", duration_ms=1200),
    _ev("OPERATION", operation="DEPLOY_OBJECT", object="LT_A", state="SUCCEEDED"),
    _ev("OPERATION", operation="VERIFY_RUN_TIME", object="LT_A_Delta", state="SUCCEEDED"),
    _ev("OPERATION", operation="CREATE_OBJECT_NO_DEPLOY", object="V_B", state="SUCCEEDED")]}


def test_live_progress_reads_the_operation_events_through_the_closed_routes():
    from webapp.services import installation_flow as fs
    seen: list = []
    client, view = _live_service(LIVE_EVENTS, op=RUNNING, seen=seen)
    r = fs.live(client, view)
    assert seen and seen[-1].endswith(f"/installations/{LIVE_IID}/operation/events?since=0")               # la lectura sale: no la rechaza el propio Hub
    assert [(a["object"], a["family"], a["done"], a["total"], a["state"]) for a in r["page"]["items"]] == [
        ("LT_A", "LOCAL_TABLE", 3, 3, "SUCCEEDED"), ("V_B", "VIEW_SQL", 1, 2, "RUNNING"), ("V_C", None, 0, 2, "PENDING")]   # _Delta cuenta en su tabla
    assert (r["done"], r["total"], r["pct"], r["artifacts"], r["artifacts_done"], r["ops"]) == (4, 9, 44, 3, 1, 5)
    o = fs.live(client, view, view_mode="operations")["page"]["items"]
    assert o[0]["object"] == "V_B" and o[-1] == {"kind": "PRECHECK_TARGET", "object": None, "state": "SUCCEEDED", "duration_ms": 900}
    failed = {"events": [*LIVE_EVENTS["events"], _ev("OPERATION", operation="DEPLOY_OBJECT", object="V_B", state="FAILED", code="X")]}
    assert fs.live(_live_service(failed, op=RUNNING)[0], view)["page"]["items"][1]["state"] == "FAILED"


@pytest.mark.parametrize("events", [None, {"events": [], "next": 0, "source": "UNAVAILABLE"}])
def test_live_detail_unavailable_is_said_and_never_hides_the_progress(events):
    from webapp.services import installation_flow as fs
    client, view = _live_service(events, op=RUNNING)
    r = fs.live(client, view)
    assert r["unavailable"] and not r["detail"] and (r["done"], r["total"]) == (4, 9)


def test_result_reads_the_execution_detail_through_the_closed_routes():
    from webapp.services import installation_flow as fs
    client, view = _live_service(None, detail={"metrics": {"elapsed_ms": 125000}, "space": "DEV"})
    r = fs.result(client, view, {"execution_id": "exe_c4_abc", "outcome": "COMPLETED", "objects": []})
    assert ("Tiempo total", "2 min 5 s") in r["metrics"]


def test_elapsed_comes_from_the_service_mark_in_whole_seconds():
    from datetime import datetime, timedelta, timezone
    from webapp.services import installation_flow as fs
    at = (datetime.now(timezone.utc) - timedelta(seconds=65)).isoformat(timespec="milliseconds")
    assert 65000 <= fs.elapsed_ms({"operation": {"started_at": at}}) < 70000
    assert fs.elapsed_ms({"operation": {"started_at": "x"}}) is None and fs.elapsed_ms(None) is None and fs.elapsed_ms({"operation": None}) is None
    assert [fs.clock(x) for x in (0, 59999, 65000, 3725000)] == ["0 s", "59 s", "1 min 5 s", "1 h 2 min 5 s"]


@pytest.mark.parametrize("stop", [None, {"at": "2026-12-17T12:01:00+00:00"}])
def test_running_screen_shows_time_progress_tabs_and_keeps_the_chosen_view(wired, monkeypatch, tmp_path, stop):
    import config
    from webapp.routers import catalog_installation as ci
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "PERSIST_ENABLED", False)
    monkeypatch.setattr(ci.svc, "status_for_entry", lambda entry: SimpleNamespace(client="Cliente Demo", terminal_am="AM_X"))
    ib.bind(client="Cliente Demo", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="r", actor="o", base_event_id=None)
    client, view = _live_service(LIVE_EVENTS, op=RUNNING)
    view.update(stop_request=stop, supply={"supply": SUP_A, "label": "A"}, guide={}, created_at="2026-12-17T11:00:00+00:00")
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: client)
    owner = _as(wired, "owner@danwor.com")
    url = f"/catalog/flow/installation/run?flow=f1&iid={LIVE_IID}"
    html = owner.get(url).text
    assert re.search(r'Tiempo total <strong data-installation-elapsed="\d+"', html) and "4 de 9 operaciones · 44 %" in html and 'data-artifact="V_C" data-artifact-state="PENDING"' in html
    assert "Pendiente" in html and "No intentado" not in html
    assert ("<strong>Pausando</strong>" in html) is bool(stop) and ("data-installation-pause" in html) is (not stop)
    assert ("la instalación sigue y queda registrada" in html) is (not stop)                                # pausada: el pie no promete que sigue
    ops = owner.get(url + "&view=operations").text
    assert "data-installation-operations" in ops and "Operación global" in ops and "&view=operations&pg=1" in ops   # el sondeo conserva la vista


# ── Eliminar instalaciones del Hub ─────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture()
def fleet(wired, monkeypatch, tmp_path):
    """Servicio con cuatro instalaciones: dos de un destino, una de otro y un residuo que el servicio no puede devolver."""
    import config
    from webapp.services import installation_flow as fs
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "PERSIST_ENABLED", False)
    from webapp.routers import catalog_installation as ci
    monkeypatch.setattr(ci.svc, "status_for_entry", lambda entry: SimpleNamespace(client="Cliente Demo", terminal_am="AM_X"))
    ib.bind(client="Cliente Demo", model="AM_X", package_ref={"supply_id": SUP_A}, rationale="r", actor="o", base_event_id=None)
    done = [{"execution_id": "e1", "outcome": "COMPLETED"}]
    views = {i: {"installation_id": i, "supply": {"supply": SUP_A, "label": "A"}, "history": [], "executions": list(done), "guide": {},
                 "created_at": at, "destination": {"space": "FDSDEV"}}
             for i, at in (("ins_a1", "2026-12-10T10:00:00+00:00"), ("ins_a2", "2026-12-11T10:00:00+00:00"), ("ins_b1", "2026-12-12T10:00:00+00:00"))}
    calls = []

    def call(c, method, path, body=None):
        calls.append((method, path))
        if path == "/installations" and method == "GET":
            return {"installations": [{"installation_id": i, "supply": "A", "created_at": v["created_at"]} for i, v in views.items()]
                    + [{"installation_id": "ins_res", "supply": "A", "created_at": "2026-12-09T10:00:00+00:00"}]}
        if path == "/installations":
            return {"installation_id": "ins_new"}
        iid = path.split("/")[2]
        if iid not in views:
            raise fs.FlowError("RESPONSE_INVALID", "x")
        return views[iid]
    monkeypatch.setattr(fs, "_call", call)
    for i, d in (("ins_a1", "Cliente A"), ("ins_a2", "Cliente A"), ("ins_b1", "Cliente B"), ("ins_res", None)):
        fs.remember("Cliente Demo", "AM_X", i, (views.get(i) or {}).get("created_at") or "2026-12-09T10:00:00+00:00", destination=d)
    return wired, fs, views, calls


def _delete(c, iids, **kw):
    return c.post("/catalog/flow/installation/delete", data={"flow": "f1", "pack": "p", "iids": ",".join(iids), **kw},
                  headers={"origin": "http://testserver", "hx-request": "true"}, follow_redirects=False)


def test_delete_is_app_owner_only_and_same_origin(fleet):
    app, fs, _views, _calls = fleet
    assert _delete(_as(app, "consultor@danwor.com"), ["ins_res"]).status_code == 403
    assert _delete(TestClient(app), ["ins_res"]).status_code == 401
    r = _as(app, "owner@danwor.com").post("/catalog/flow/installation/delete", data={"flow": "f1", "iids": "ins_res"}, headers={"origin": "https://otro.example"})
    assert r.status_code == 403 and not fs.deleted("Cliente Demo", "AM_X")


def test_deleted_installation_never_comes_back_and_the_service_is_not_touched(fleet):
    """El servicio la sigue listando: no reaparece en «Destinos», el historial ni la acción del Catálogo, y no bloquea crear otra."""
    app, fs, _views, calls = fleet
    c = _as(app, "owner@danwor.com")
    page = c.get("/catalog/flow/installation/page?flow=f1&pack=p&destinos=1").text
    assert 'data-installation-delete="ins_a2,ins_a1"' in page and 'data-installation-delete="ins_res"' in page and "Destino sin identificar" in page
    r = _delete(c, ["ins_res"])
    assert r.status_code == 200 and "destinos=1" in r.headers["hx-redirect"]
    assert all(m == "GET" for m, _p in calls)                                          # solo lecturas: nada se elimina en el servicio ni en el destino
    page = c.get("/catalog/flow/installation/page?flow=f1&pack=p&destinos=1").text
    assert "ins_res" not in page and "Destino sin identificar" not in page and "Cliente A" in page and "Cliente B" in page
    assert _delete(c, ["ins_res"]).headers.get("hx-redirect")                          # idempotente
    ref = json.loads(fs._refs_path("Cliente Demo", "AM_X").read_text(encoding="utf-8"))["installations"]
    row = next(x for x in ref if x["iid"] == "ins_res")
    assert row["deleted_at"] and row["deleted_by"] == "owner@danwor.com"
    fs.remember("Cliente Demo", "AM_X", "ins_res", destination="Cliente Z")                 # un polling tardío no la revive
    assert "ins_res" not in fs.remembered("Cliente Demo", "AM_X")

    assert _delete(c, ["ins_a2", "ins_a1"]).headers.get("hx-redirect")                 # queda un solo destino: va directo a su instalación
    r = c.get("/catalog/flow/installation/page?flow=f1&pack=p&destinos=1", follow_redirects=False)
    assert r.status_code == 303 and "iid=ins_b1" in r.headers["location"]
    assert 'data-installation-delete="ins_b1"' in c.get(r.headers["location"]).text    # y también se puede eliminar desde ahí
    r = c.get("/catalog/flow/installation/page?flow=f1&pack=p&iid=ins_a1", follow_redirects=False)
    assert r.status_code == 303 and "destinos=1" in r.headers["location"]              # enlace viejo
    _delete(c, ["ins_b1"])
    r = c.get("/catalog/flow/installation/page?flow=f1&pack=p&destinos=1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/catalog/flow?")  # sin instalaciones: vuelve al Catálogo
    allowed = fs.allowed_supplies("Cliente Demo", "AM_X")
    assert fs.catalog_state(object(), "Cliente Demo", "AM_X", allowed)["state"] == "none"
    assert fs.installations(object(), allowed) == []


def test_creating_again_is_not_blocked_by_deleted_installations(fleet, monkeypatch):
    app, fs, _views, calls = fleet
    monkeypatch.setattr(fs, "received", lambda *a, **k: None)
    monkeypatch.setattr(fs, "read_only", lambda: False)
    form = {"supply_id": SUP_A, "host": "https://h", "token_url": "https://h/t", "datasphere_client_id": "c", "datasphere_client_secret": "s"}
    opened = fs.act(object(), fs.allowed_supplies("Cliente Demo", "AM_X"), "create", dict(form))   # existe: se abre, no se crea otra
    assert opened["installation_id"] != "ins_new" and ("POST", "/installations") not in calls
    _delete(_as(app, "owner@danwor.com"), ["ins_a1", "ins_a2", "ins_b1", "ins_res"])
    assert fs.act(object(), fs.allowed_supplies("Cliente Demo", "AM_X"), "create", dict(form))["installation_id"] == "ins_new"
    assert ("POST", "/installations") in calls


def test_delete_rejects_running_foreign_and_unsaved_without_partial_changes(fleet, monkeypatch):
    app, fs, views, _calls = fleet
    c = _as(app, "owner@danwor.com")
    views["ins_a1"]["operation"] = {"kind": "EXECUTE"}
    r = _delete(c, ["ins_a2", "ins_a1"])                                               # una en ejecución: no se elimina ninguna
    assert "hx-redirect" not in r.headers and r.headers["hx-reswap"] == "none" and "en ejecuci" in json.loads(r.headers["hx-trigger"])["dw-busy-result"]["text"]
    page = c.get("/catalog/flow/installation/page?flow=f1&pack=p&destinos=1").text
    assert re.search(r'data-installation-delete="ins_a2,ins_a1" disabled', page)
    for bad in (["ins_ajena"], ["../x"], []):
        assert "hx-redirect" not in _delete(c, bad).headers
    from core import remote_store

    def fail(*_a, **_k):
        raise OSError("disco")
    monkeypatch.setattr(remote_store, "write_through", fail)
    r = _delete(c, ["ins_res"])
    assert "hx-redirect" not in r.headers and "sigue en el Cat" in json.loads(r.headers["hx-trigger"])["dw-busy-result"]["text"]
    assert fs.deleted("Cliente Demo", "AM_X") == set() and len(fs.remembered("Cliente Demo", "AM_X")) == 4


def test_delete_from_history_keeps_the_open_installation_and_residue_page_offers_it(fleet):
    app, fs, _views, _calls = fleet
    c = _as(app, "owner@danwor.com")
    page = c.get("/catalog/flow/installation/page?flow=f1&pack=p&iid=ins_a2").text
    assert 'data-installation-delete="ins_a1"' in page and 'data-installation-delete="ins_a2"' in page   # historial y barra
    r = _delete(c, ["ins_a1"], current="ins_a2", back="https://otro.example/x")
    assert "iid=ins_a2" in r.headers["hx-redirect"] and "otro.example" not in r.headers["hx-redirect"]
    residue = c.get("/catalog/flow/installation/page?flow=f1&pack=p&iid=ins_res").text
    assert 'data-installation-delete="ins_res"' in residue and "No pudimos leer su estado" in residue


def test_catalog_installation_button_matches_its_neighbours_in_every_state():
    tpl = (Path(__file__).resolve().parents[2] / "webapp/templates/partials/catalog_installation_quick.html").read_text(encoding="utf-8")
    line = next(x for x in tpl.splitlines() if "data-installation-quick" in x)
    assert '<a class="support-link"' in line and "<span>↗</span></a>" in line and "btn-" not in line


def test_delete_purges_materialized_files_on_disk_and_in_the_durable_store(fleet, monkeypatch, tmp_path):
    """Las referencias de conexión de TODOS los usuarios se borran en disco y en el almacén; solo queda la marca mínima. Si el almacén no
    confirma, la instalación sigue (un reinicio no puede restaurar algo que se dio por eliminado)."""
    from types import SimpleNamespace as NS
    from core import remote_store
    app, fs, _views, _calls = fleet
    remote, down = {}, set()
    rel = lambda p: Path(p).resolve().relative_to(tmp_path.resolve()).as_posix()          # noqa: E731

    def push(path):
        if "push" in down:
            return False
        remote[rel(path)] = Path(path).read_text(encoding="utf-8")
        return True

    def drop(path):
        return "delete" not in down and (remote.pop(rel(path), None), True)[1]
    monkeypatch.setattr(remote_store, "write_enabled", lambda: True)
    monkeypatch.setattr(remote_store, "_is_persisted_path", lambda p: True)
    monkeypatch.setattr(remote_store, "push_path", push)
    monkeypatch.setattr(remote_store, "delete_path", drop)
    for who in ("owner@danwor.com", "otro@danwor.com"):
        tok = auth_service.create_session({"email": who, "name": who, "first_name": "T", "family_name": "U"})
        for iid in ("ins_a1", "ins_res"):
            fs.save_connection(NS(cookies={auth_service.COOKIE_NAME: tok}, state=NS()), iid, {"host": "https://tenant.example", "client_id": "c"})
    files = lambda iid: [k for k in remote if iid in k] + list((tmp_path / "catalog-installation").rglob(f"*{iid}*"))   # noqa: E731
    assert len(files("ins_res")) == 4 and len(files("ins_a1")) == 4
    c = _as(app, "owner@danwor.com")
    for failure in ("delete", "push"):
        down.add(failure)
        assert "hx-redirect" not in _delete(c, ["ins_res"]).headers and "ins_res" in fs.remembered("Cliente Demo", "AM_X")
        down.clear()
    assert _delete(c, ["ins_res"]).headers.get("hx-redirect")
    assert files("ins_res") == [] and len(files("ins_a1")) == 4                            # las demás instalaciones no se tocan
    ref = fs._refs_path("Cliente Demo", "AM_X")
    row = next(x for x in json.loads(remote[rel(ref)])["installations"] if x["iid"] == "ins_res")
    assert set(row) == {"iid", "deleted_at", "deleted_by"} and remote[rel(ref)] == ref.read_text(encoding="utf-8")


# ── Evaluación única de la acción: referencias de otra organización, motivo visible y recorrido revocar → revincular → transferir ─────────────

@pytest.fixture()
def service(wired, monkeypatch, tmp_path):
    """Servicio simulado con la forma del contrato y de UNA organización: lo que no es suyo responde 404 ``INSTALLATION_NOT_FOUND``."""
    from webapp.routers import catalog_installation as ci
    from webapp.services import installation_flow as fs
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "PERSIST_ENABLED", False)
    s = SimpleNamespace(supplies={}, installs={}, seen=[], fail={}, units=103, fs=fs, app=wired)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/installation/", 1)[-1] if "/installation/" in request.url.path else request.url.path
        path = "/" + path.rsplit("/v1/", 1)[-1].lstrip("/")
        s.seen.append((request.method, path))
        for prefix, (status, body) in s.fail.items():
            if request.method == "GET" and path.startswith(prefix):
                return httpx.Response(status, json=body) if body is not None else httpx.Response(status, text="x")
        if path == "/supplies" and request.method == "POST":
            doc = json.loads(request.content)
            s.supplies[vh.supply_id_of(doc)] = doc
            return httpx.Response(201, json={"supply": vh.supply_id_of(doc), "state": "STORED"})
        if path == "/supplies":
            return httpx.Response(200, json={"supplies": [{"supply": k, "label": d["label"], "root": d["root"], "space": d["space"], "distribution": "PRIVATE",
                                                           "nota": "n"} for k, d in s.supplies.items()],
                                             "rights": {"active": True, "rights": True, "available_units": s.units, "consumed": 0, "committed": 0}})
        if path == "/installations" and request.method == "GET":
            return httpx.Response(200, json={"installations": [{"installation_id": i, "supply": v["supply"]["label"], "created_at": v["created_at"]}
                                                               for i, v in s.installs.items()]})
        iid = path.split("/")[2] if path.count("/") >= 2 else ""
        if request.method == "GET" and iid in s.installs:
            return httpx.Response(200, json=s.installs[iid])
        return httpx.Response(404, json={"contract": "service-error/v1", "error": {"code": "INSTALLATION_NOT_FOUND"}})
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: _vh(httpx.MockTransport(handler)))
    monkeypatch.setattr(ci.ipk, "build_member", _builder)
    monkeypatch.setattr(ci.svc, "status_for_entry", lambda entry: SimpleNamespace(client="Cliente Demo", terminal_am="AM_X"))
    monkeypatch.setattr(ci.groupings, "client_flows", lambda client: [FLOWS["f1"]] if client == "Cliente Demo" else [])
    s.owner = _as(wired, "owner@danwor.com")
    s.panel = lambda: s.owner.get("/catalog/flow/installation?flow=f1&pack=p").text
    return s


ONE = {"grouping_id": gd.hub_grouping_id("Cliente Demo", ["f1"]), "label": "Modelo f1", "members": ["f1"], "origin": "FLOW"}


def _install(s, iid, sid, at="2026-12-15T10:00:00+00:00", **kw):
    s.installs[iid] = {"installation_id": iid, "supply": {"supply": sid, "label": "Modelo f1"}, "history": [], "executions": [], "guide": {},
                       "created_at": at, "destination": {"space": "DEV"}, **kw}


def _bind_one(s):
    ib.bind(client="Cliente Demo", model="AM_X", package_ref=ONE, rationale="r", actor="owner@danwor.com", base_event_id=ib.read("Cliente Demo", "AM_X")["head"])


def _transfer(s):
    return s.owner.post("/catalog/flow/installation/transfer", headers=ORIGIN,
                        data={"flow": "f1", "rationale": "ok", "binding_event_id": ib.read("Cliente Demo", "AM_X")["head"]})


def _evaluation(html):
    return re.search(r'data-installation-evaluation="([^"]+)"', html).group(1)


def _button(html):
    return re.search(r'data-installation-install="([^"]+)"', _heading_supports(html)).group(1)


def test_revoke_rebind_transfer_is_not_blocked_by_references_of_another_organization(service):
    """Caso real: las instalaciones referenciadas quedaron en la organización de la credencial anterior (404 del servicio). Con alcance,
    paquete y saldo vigentes, la acción prepara una instalación nueva; las referencias ajenas no se tocan."""
    s = service
    for n in range(15):
        s.fs.remember("Cliente Demo", "AM_X", f"ins_old{n}", f"2026-12-{n + 1:02d}T10:00:00+00:00")
    _bind_one(s)
    _transfer(s)
    old_supply = next(iter(s.supplies))
    head = ib.read("Cliente Demo", "AM_X")["head"]
    s.owner.post("/catalog/flow/installation/unbind", data={"flow": "f1", "rationale": "desvincular", "base_event_id": head}, headers=ORIGIN)
    html = s.panel()
    assert "data-installation-evaluation" not in html and "data-installation-install" not in html        # revocado: sin acción
    _bind_one(s)
    html = s.panel()                                                                                    # revinculado, sin transferir: motivo
    assert _evaluation(html) == "NOT_TRANSFERRED" and _button(html) == "blocked" and "Transferir paquete" in html
    _transfer(s)
    s.seen.clear()
    html = s.panel()
    assert set(s.supplies) == {old_supply}                                                              # mismo contenido, mismo paquete
    assert _evaluation(html) == "ready" and _button(html) == "none" and "Lista para preparar" in html and "no disponible" not in html.lower()
    assert s.seen.count(("GET", "/installations")) == 1 and len([p for p in s.seen if p[1].startswith("/installations/")]) == 1   # 15 ajenas: una lectura
    assert s.seen.count(("GET", "/supplies")) == 1                                                        # filas y botón: la misma lectura
    assert "data-installation-past-link" in html
    past = s.owner.get("/catalog/flow/installation/page?flow=f1&pack=p&destinos=1", follow_redirects=False)
    assert past.status_code == 200 and "data-installation-delete" in past.text and "data-installation-new-link" in past.text
    page = s.owner.get("/catalog/flow/installation/page?flow=f1&pack=p").text
    assert "data-installation-block" not in page and "INSTALLATION_NOT_FOUND" not in page and "data-installation-steps" in page
    assert len(s.fs.remembered("Cliente Demo", "AM_X")) == 15 and not s.fs.deleted("Cliente Demo", "AM_X")
    assert all(m == "GET" for m, _p in s.seen)                                                           # evaluar no crea, no transfiere ni consume


def test_own_installation_is_recovered_behind_foreign_references_after_rebinding(service):
    """Detrás de las ajenas hay una propia del mismo paquete, anterior a la transferencia vigente: se retoma, no se ofrece crear otra."""
    s = service
    _bind_one(s)
    _transfer(s)
    _install(s, "ins_own", next(iter(s.supplies)))
    s.fs.remember("Cliente Demo", "AM_X", "ins_own", "2026-12-01T10:00:00+00:00")
    for n in range(5):
        s.fs.remember("Cliente Demo", "AM_X", f"ins_old{n}", f"2026-12-1{n}T10:00:00+00:00")
    html = s.panel()
    assert _button(html) == "preparing" and "iid=ins_own" in _heading_supports(html) and "En preparación" in html


@pytest.mark.parametrize("path,status,body,code", [
    ("/installations/", 504, None, "HTTP_ERROR"),                                                        # falla al leer la referencia
    ("/installations/", 404, {"detail": "Not Found"}, "HTTP_ERROR"),                                       # 404 sin código: no acredita ausencia
    ("/installations", 503, {"contract": "service-error/v1", "error": {"code": "CONTROL_PLANE_UNAVAILABLE"}}, "CONTROL_PLANE_UNAVAILABLE"),
])
def test_uncertain_reads_still_block_and_say_why(service, path, status, body, code):
    s = service
    _bind_one(s)
    _transfer(s)
    s.fs.remember("Cliente Demo", "AM_X", "ins_one")
    s.fail[path] = (status, body)
    html = s.panel()
    assert "Recibido" in html and "Con saldo" in html                                                    # las filas verdes siguen siendo ciertas…
    assert _evaluation(html) == code and _button(html) == "blocked" and "data-installation-recheck" in html   # …y el bloqueo se ve, con su código
    assert "no se ofrece crear otra" in html


def test_listing_failure_after_a_foreign_reference_blocks(service):
    s = service
    _bind_one(s)
    _transfer(s)
    s.fs.remember("Cliente Demo", "AM_X", "ins_old")
    client, allowed = __import__("webapp.routers.catalog_installation", fromlist=["ia"]).ia.client_from_config(), s.fs.allowed_supplies("Cliente Demo", "AM_X")
    inner = client._transport

    def cut(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/installations"):
            raise httpx.ReadTimeout("corte simulado")
        return inner.handle_request(request)
    client._transport = httpx.MockTransport(cut)
    st = s.fs.catalog_state(client, "Cliente Demo", "AM_X", allowed)
    assert st["state"] == "unavailable" and st["iid"] is None and st["code"] == vh.TIMEOUT_ERROR


def test_planning_needs_no_units_but_the_screen_says_it_cannot_execute(service):
    s = service
    _bind_one(s)
    _transfer(s)
    s.units = 0
    html = s.panel()
    assert _button(html) == "none" and "Solo preparación" in html and "Lista para preparar" not in html and "Saldo agotado" in html
    s.supplies.clear()                                                                                   # autorizado pero no recibido
    html = s.panel()
    assert _evaluation(html) == "SUPPLY_NOT_RECEIVED" and _button(html) == "blocked" and "Reintentar transferencia" in html


def test_flow_header_is_renewed_with_the_section_evaluation(service):
    """El encabezado del flujo muestra la MISMA evaluación que la sección, también después de revincular o transferir sin recargar la página."""
    s = service
    quick = lambda html: re.search(r'<span id="catalog-installation-quick"[^>]*hx-swap-oob="true">(.*?)</span>\s*$', html, re.S).group(1)   # noqa: E731
    assert "<a" not in quick(s.panel())                                                                  # sin alcance: sin acción
    _bind_one(s)
    assert 'data-installation-blocked="NOT_TRANSFERRED"' in quick(s.panel()) and 'href="#catalog-installation"' in quick(s.panel())
    assert 'data-installation-quick="none"' in quick(_transfer(s).text)


def test_add_components_form_delivers_the_selection_to_the_revision_action(wired, monkeypatch):
    """«Agregar componentes»: el formulario del resultado entrega a la acción ``revision`` la MISMA instalación, solo las casillas marcadas
    (lo instalado va fijo y deshabilitado: no viaja) y la conexión; la vista estática solo acredita presentación."""
    from webapp.routers import catalog_installation as ci
    from webapp.templating import templates
    from webapp.services import installation_flow as fs
    got = []

    def act(client, allowed, action, data, *a, **k):
        got.append((action, dict(data), k.get("known")))
        raise fs.FlowError("NOTHING_TO_ADD", "x")
    monkeypatch.setattr(ci.ia, "client_from_config", lambda transport=None: object())
    monkeypatch.setattr(ci.flow_svc, "act", act)
    monkeypatch.setattr(ci.flow_svc, "load_connection", lambda req, iid: {"profile_id": "prof_1"})
    monkeypatch.setattr(ci.flow_svc, "view", lambda *a, **k: None)                            # solo interesa lo que llega a la acción
    owner = _as(wired, "owner@danwor.com")
    owner.post("/catalog/flow/installation/run", data={"flow": "f1", "iid": "ins_one", "action": "revision",
                                                       "items": ["RF_SINT_VTA", "TC_SINT_MD"]}, headers=ORIGIN)
    (action, data, _known), = got
    assert action == "revision" and data["iid"] == "ins_one" and data["items"].split("\n") == ["RF_SINT_VTA", "TC_SINT_MD"]
    assert data["profile_id"] == "prof_1"                                                       # la conexión de ESA instalación
    v = {"installation_id": "ins_one", "destination": {"space": "S", "suffix": "VHQA41083"}, "executions": [{"execution_id": "e1", "outcome": "COMPLETED"}],
         "scope": {"artifacts": [{"artefacto": "1TR_A", "familia": "LOCAL_TABLE"}, {"artefacto": "RF_SINT_VTA", "familia": "REPLICATION_FLOW"}]},
         "revision": {"number": 1, "can_add_components": True, "installed_now": [{"artifact": "1TR_A", "destination": "1TR_A_VHQA41083"}]}}
    src = templates.env.get_template("partials/catalog_installation_run.html")
    html = src.render(v=v, stage={"id": "result", "last": {"outcome": "COMPLETED"}}, family_labels=fs.FAMILY_LABEL, conn={},
                                               steps=fs.steps(v, []), run=fs.result(SimpleNamespace(flow=lambda *a, **k: {"execution_id": "e1", "outcome": "COMPLETED", "objects": []}), v,
                                                                         {"execution_id": "e1", "outcome": "COMPLETED"}, view_mode="artifacts", page=1, size=None, base_url="#", params={}),
                                               configured=True, url_for=lambda *a, **k: "#", flow="f1", pack="p", n=0, base="/b", past=[],
                                               clock=fs.clock, duration=fs.duration, state_labels=fs.STATE_LABEL, op_labels=fs.OP_LABEL,
                                               attention_states=fs.ATTENTION, summary=fs.summary(v), catalog_actions=fs.CATALOG_ACTIONS, add_mode=True)
    assert "data-installation-technical" not in html and "Nueva instalación" not in html  # la preparación oculta el resultado anterior
    form = html[html.index('id="installation-add-form"'):html.index("</form>", html.index('id="installation-add-form"'))]
    assert 'name="action" value="revision"' in form and 'name="iid" value="ins_one"' in form
    assert re.search(r'name="items" value="1TR_A" aria-label="Incluir 1TR_A" checked disabled', form) and re.search(r'name="items" value="RF_SINT_VTA" aria-label', form)


def test_cancel_expansion_closes_only_the_revision_and_never_abandons_the_installation(monkeypatch, tmp_path):
    from webapp.services import installation_flow as fs
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    sent = []
    monkeypatch.setattr(fs, "view", lambda c, iid, memo=None: {"installation_id": iid, "supply": {"supply": "sup_a"}, "revision": {"number": 2, "cancellable": True}})
    monkeypatch.setattr(fs, "_call", lambda c, m, p, body=None: sent.append((m, p, body)) or {"installation_id": "ins_one"})
    fs.act(object(), {"sup_a": {"supply_id": "sup_a"}}, "cancel_revision", {"iid": "ins_one"})
    assert sent == [("POST", "/installations/ins_one/revision/cancel", {})] and not fs.abandoned("Cli", "AM")
    assert any(m == "POST" and re.fullmatch(rx, "/installations/ins_one/revision/cancel") for m, rx in vh.FLOW_ROUTES)


def _suggested_view(confirmed=False):
    cur = {"action": "MAP", "target": "S4H_DESTINO"} if confirmed else {"action": "MAP", "target": "S4H_DESTINO", "origin": "ENGINE_SUGGESTED"}
    return {"installation_id": "ins_one", "supply": {"supply": "sup_a"}, "destination": {"space": "S"},
            "guide": {"phase": "READY_FOR_APPROVAL"}, "inventory": {"status": "READ"},
            "decisions": [{"id": "connection|CONN_S4", "kind": "connection", "subject": "CONN_S4", "blocking": True, "resolved": True,
                           "suggested": not confirmed, "current": cur, "options": [{"action": "MAP", "target": "S4H_DESTINO"}]}]}


def test_engine_suggestion_is_not_a_registered_decision(monkeypatch):
    """Fuentes coherentes: una sugerencia del servicio (``origin: ENGINE_SUGGESTED``) no es una decisión confirmada. El paso la muestra
    pendiente, el recorrido no queda listo, la etapa vuelve a esa decisión y la aprobación se rechaza en el Hub."""
    from webapp.services import installation_flow as fs
    v = _suggested_view()
    assert fs.pending_suggestions(v) and not fs.registered(v["decisions"][0])
    assert fs.stage(v)["id"] == "decide" and fs.stage(v)["item"]["subject"] == "CONN_S4"
    assert "sugerida, sin confirmar" in fs._chosen(v["decisions"][0]) and not fs.steps(v, None)["ready"]
    monkeypatch.setattr(fs, "view", lambda c, iid, memo=None: v)
    monkeypatch.setattr(fs, "_call", lambda *a, **k: pytest.fail("no debe llegar al servicio"))
    with pytest.raises(fs.FlowError) as e:
        fs.act(object(), {"sup_a": {"supply_id": "sup_a"}}, "approve", {"iid": "ins_one", "plan_sha256": "x", "profile_id": "p"},
               resolve_profile=lambda *a, **k: {"host": "h"})
    assert e.value.code == "SUGGESTION_NOT_CONFIRMED"
    ok = _suggested_view(confirmed=True)
    assert not fs.pending_suggestions(ok) and fs.registered(ok["decisions"][0]) and "sin confirmar" not in fs._chosen(ok["decisions"][0])


def test_plan_counts_split_target_changes_from_read_only_checks_and_companions():
    """Contador del plan: las tablas delta técnicas (declaradas por el servicio con ``companion``) van aparte de los objetos lógicos, y las
    verificaciones (``PRECHECK_*``/``VERIFY_*``) nunca se cuentan como operaciones que modifican el destino."""
    from webapp.services import installation_flow as fs
    v = {"scope": {"artifacts": [{"artefacto": "1TR_A"}, {"artefacto": "1TR_A_Delta", "companion": True, "companion_of": "1TR_A"}]},
         "plan": {"artifacts": [{"artefacto": "1TR_A", "instalacion": "CREATE"}, {"artefacto": "1TR_A_Delta", "instalacion": "CREATE"},
                                {"artefacto": "2VD_B", "instalacion": "REUSE"}]},
         "operations": {"mutative": 4, "by_kind": {"PRECHECK_TARGET": 1, "CREATE_OBJECT_NO_DEPLOY": 2, "VERIFY_DESIGN_TIME": 2,
                                                    "DEPLOY_OBJECT": 2, "VERIFY_RUN_TIME": 2, "VERIFY_FINAL_STATE": 1}}}
    pc = fs.plan_counts(v)
    assert (pc["new"], pc["reuse"], pc["technical"], pc["modify"], pc["checks"]) == (1, 1, 1, 4, 6)
    assert dict(pc["modify_kinds"]) == {"Crear": 2, "Desplegar": 2}
    assert all(k.startswith("Verific") for k, _ in pc["check_kinds"])
    assert fs.companions(v) == {"1TR_A_Delta": "1TR_A"}


def test_connection_summary_never_renders_a_secret_and_modify_is_isolated(wired):
    """Conexión elegida: resumen sin secretos (ni valor de Client Secret en el HTML) y «Modificar conexión» con sus campos en un fieldset
    DESHABILITADO hasta abrirlo (la conexión nueva viaja con ``conn_change``; la actual deja de enviarse)."""
    from webapp.templating import templates
    from webapp.services import installation_flow as fs
    v = {"installation_id": "ins_one", "destination": {"space": "S"}, "executions": [{"execution_id": "e1", "outcome": "COMPLETED"}],
         "scope": {"artifacts": [{"artefacto": "1TR_A", "familia": "LOCAL_TABLE"},
                                 {"artefacto": "1TR_A_Delta", "familia": "LOCAL_TABLE", "companion": True, "companion_of": "1TR_A"}]},
         "revision": {"number": 1, "can_add_components": True, "installed_now": [{"artifact": "1TR_A", "destination": "1TR_A"}]}}
    src = templates.env.get_template("partials/catalog_installation_run.html")
    html = src.render(v=v, stage={"id": "result", "last": {"outcome": "COMPLETED"}}, family_labels=fs.FAMILY_LABEL, secret_held=True,
                      conn={"host": "https://sim.invalid", "token_url": "https://sim.invalid/oauth/token", "client_id": "cid"},
                      steps=fs.steps(v, []), run=fs.result(SimpleNamespace(flow=lambda *a, **k: {"execution_id": "e1", "outcome": "COMPLETED", "objects": []}), v,
                                                            {"execution_id": "e1", "outcome": "COMPLETED"}, view_mode="artifacts", page=1, size=None, base_url="#", params={}),
                      configured=True, url_for=lambda *a, **k: "#", flow="f1", pack="p", n=0, base="/b", past=[], profiles_url="",
                      clock=fs.clock, duration=fs.duration, state_labels=fs.STATE_LABEL, op_labels=fs.OP_LABEL, plan_counts=fs.plan_counts,
                      attention_states=fs.ATTENTION, summary=fs.summary(v), catalog_actions=fs.CATALOG_ACTIONS, add_mode=True)
    form = html[html.index('id="installation-add-form"'):]
    assert "data-installation-secret-held" in form and "data-conn-current" in form
    alt = form[form.index("data-conn-alt") - 30:form.index("</fieldset>", form.index("data-conn-alt"))]
    assert alt.startswith("<fieldset disabled") or "<fieldset disabled data-conn-alt" in form
    assert 'name="conn_change" value="1"' in alt and 'name="datasphere_client_secret"' in alt
    assert not re.search(r'name="datasphere_client_secret"[^>]*value="[^"]+', html)
    assert "Tabla delta técnica: acompaña a <code>1TR_A</code>" in form
