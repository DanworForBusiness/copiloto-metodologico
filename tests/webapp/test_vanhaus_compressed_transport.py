"""CAP-01.B — transporte gzip OPCIONAL y acotado en el cliente compartido de VanHaus (Catalog, AD_HOC, GOVERNED). Transporte SIMULADO y evidencia SINTÉTICA.

* identity por defecto: sin consulta de capacidades y bytes idénticos al camino histórico;
* gzip solo si el servidor lo declara (``service-capabilities/v1``); 404 ⇒ identity-only; fallos de la consulta ⇒ ``REMOTE_CAPABILITIES:*`` SIN enviar;
* el JSON decodificado (y por lo tanto ``request_digest`` y las firmas) es el MISMO en ambas representaciones;
* pre-chequeos: límite DECODIFICADO (64 MiB) y límite de transporte (16 MiB) distinguidos; un request > 16 MiB en JSON pero admisible en gzip NO
  se rechaza por el límite histórico; rechazo local por capacidad sin conexión; sin reintentos, downgrade ni doble ejecución; sin LOCAL.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os

import httpx
import pytest

import config
from tests.webapp.test_assessment_service import ACME, entry
from tests.webapp.test_datasphere_assessment import SECRET  # noqa: F401
from tests.webapp.test_vanhaus_assessment_shadow import fake_export, shadow_env  # noqa: F401
from tests.webapp.test_vanhaus_assessment_shadow import _vals
from tests.webapp.test_vanhaus_catalog_remote import CLIENT as CAT_CLIENT
from tests.webapp.test_vanhaus_catalog_remote import _forbid_local_catalog, _md_tree, _oracle, remote  # noqa: F401
from tests.webapp.test_vanhaus_governed_remote import _forbid_local_engine, _local_reference, _remote_cfg
from tests.webapp.test_vanhaus_governed_shadow import V7, _envelope_core, _ok, _records, _remote_operation, _ruleset, env  # noqa: F401
from tests.webapp.test_vanhaus_remote_operational import _adhoc_operation, _forbid_local, _remote_adhoc_cfg, _remote_records
from webapp.services import assessment_remote as RM
from webapp.services import assessment_service as asvc
from webapp.services import assessment_shadow as SH
from webapp.services import catalog_remote as CR
from webapp.services import catalog_request_adapter as A
from webapp.services import datasphere_assessment_service as dsvc
from webapp.services import vanhaus_client as vh
from webapp.services import vanhaus_telemetry as TL

import test_catalog_projection as TP

_REAL = vh.VanHausClient
MIB = 1024 * 1024


def caps(encodings=("identity", "gzip"), *, max_body=16 * MIB, max_decoded=64 * MIB) -> dict:
    return {"contract": "service-capabilities/v1", "service_version": "0.0.1",
            "operations": {"/api/v1/assessment": {"request": "assessment-request/v1", "response": "assessment-response/v1"},
                           "/api/v1/catalog": {"request": "catalog-request/v1", "response": "catalog-response/v1"}},
            "transport": {"request_media_types": ["application/json"], "request_content_encodings": list(encodings), "max_body_bytes": max_body,
                          "max_decoded_body_bytes": max_decoded, "max_files": 5000, "max_file_bytes": 8 * MIB, "response_content_encodings": ["identity"]}}


class Server:
    """VanHaus SIMULADO con frontera de transporte: decodifica gzip como el servidor real y delega el JSON DECODIFICADO al ``operate`` simulado."""

    def __init__(self, operate, *, capabilities=None, caps_status=200):
        self.operate, self.capabilities, self.caps_status = operate, capabilities, caps_status
        self.requests: list[tuple[str, str, str | None, bytes]] = []        # (método, path, content-encoding, cuerpo DECODIFICADO)

    def handler(self, request: httpx.Request) -> httpx.Response:
        enc = request.headers.get("content-encoding")
        body = gzip.decompress(request.content) if enc == "gzip" else request.content
        self.requests.append((request.method, request.url.path, enc, body))
        if request.method == "GET":
            assert request.url.path == "/api/v1/capabilities" and request.headers["authorization"].startswith("Basic ")
            if self.caps_status != 200:
                return httpx.Response(self.caps_status, json={"contract": "service-error/v1", "error": {"code": "X"}})
            return httpx.Response(200, json=self.capabilities)
        return self.operate(request.url.path, body)

    def install(self, monkeypatch):
        monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: _REAL(s, transport=httpx.MockTransport(self.handler)))
        return self

    @property
    def posts(self):
        return [r for r in self.requests if r[0] == "POST"]

    @property
    def gets(self):
        return [r for r in self.requests if r[0] == "GET"]


def _gzip_mode(monkeypatch, value="gzip"):
    monkeypatch.setattr(config, "VANHAUS_TRANSPORT_ENCODING", value)


def _settings(**kw):
    return vh.Settings(base_url="https://engine.vanhaus.co", client_id="danwor-hub-test", client_secret="s" * 40, **kw)


# ═══════════════════════════ cliente: plan, límites, compatibilidad ═══════════════════════════
def test_configuration_is_identity_by_default_and_fails_closed_on_unknown_values(monkeypatch):
    for k, v in {"VANHAUS_API_BASE_URL": "https://engine.vanhaus.co", "VANHAUS_CLIENT_ID": "danwor-hub-test", "VANHAUS_CLIENT_SECRET": "s" * 40}.items():
        monkeypatch.setattr(config, k, v)
    for value, expected in (("", "identity"), ("identity", "identity"), ("GZIP", "gzip"), ("gzip", "gzip")):
        _gzip_mode(monkeypatch, value)
        assert vh.settings_from_config()[0].transport_encoding == expected
    for bad in ("br", "deflate", "gzip,identity", "auto"):
        _gzip_mode(monkeypatch, bad)
        assert vh.settings_from_config() == (None, "TRANSPORT_ENCODING_INVALID")


def test_identity_plan_has_no_capability_request_and_sends_the_historical_bytes():
    seen = []

    def h(r):
        seen.append(r)
        return httpx.Response(200, json={"contract": "assessment-response/v1", "execution_id": "e", "operation": {
            "operation_version": "assessment-operation/v1", "execution": {"status": "SUCCEEDED"}}})
    c = _REAL(_settings(), transport=httpx.MockTransport(h))
    plan = c.transport_plan()
    assert plan == vh.IDENTITY_PLAN and seen == []
    r = c.assess(b'{"a":1}', plan=plan)
    assert [x.method for x in seen] == ["POST"] and seen[0].content == b'{"a":1}' and "content-encoding" not in seen[0].headers
    assert r.transport == {**plan.record(), "decoded_bytes": 7, "wire_bytes": 7, "compress_s": None}
    legacy = _REAL(_settings(), transport=httpx.MockTransport(h)).assess(b'{"a":1}')          # sin plan: camino histórico intacto
    assert legacy.transport is None and seen[-1].content == b'{"a":1}' and "content-encoding" not in seen[-1].headers


@pytest.mark.parametrize("capabilities,status,expected", [
    (caps(), 200, ("gzip", 16 * MIB, 64 * MIB, vh.CAP_GZIP)),
    (caps(max_body=8 * MIB, max_decoded=32 * MIB), 200, ("gzip", 8 * MIB, 32 * MIB, vh.CAP_GZIP)),     # mínimo consumidor/servidor
    (caps(max_body=64 * MIB, max_decoded=64 * MIB), 200, ("gzip", 16 * MIB, 64 * MIB, vh.CAP_GZIP)),   # el consumidor nunca supera sus techos
    (caps(encodings=("identity",)), 200, ("identity", 16 * MIB, 16 * MIB, vh.CAP_NO_GZIP)),
    (None, 404, ("identity", 16 * MIB, 16 * MIB, vh.CAP_ABSENT)),                                       # servidor identity-only (sin endpoint)
])
def test_gzip_is_used_only_when_explicitly_advertised(capabilities, status, expected):
    srv = Server(None, capabilities=capabilities, caps_status=status)
    plan = _REAL(_settings(transport_encoding="gzip"), transport=httpx.MockTransport(srv.handler)).transport_plan()
    assert (plan.encoding, plan.max_wire_bytes, plan.max_decoded_bytes, plan.capability) == expected and len(srv.gets) == 1 and srv.posts == []


@pytest.mark.parametrize("status,capabilities,code", [
    (401, None, "UNAUTHORIZED"), (503, None, "HTTP_ERROR"), (504, None, "HTTP_ERROR"), (200, {"contract": "otro"}, "RESPONSE_INVALID"),
    (200, {**caps(), "transport": {**caps()["transport"], "max_decoded_body_bytes": "64"}}, "RESPONSE_INVALID"),
])
def test_capability_failures_never_send_the_operation(status, capabilities, code):
    srv = Server(None, capabilities=capabilities, caps_status=status)
    with pytest.raises(vh.VanHausError) as e:
        _REAL(_settings(transport_encoding="gzip"), transport=httpx.MockTransport(srv.handler)).transport_plan()
    assert e.value.code == code and srv.posts == []


def test_gzip_body_is_deterministic_and_decodes_to_the_same_json():
    srv = Server(lambda path, body: _ok({"operation_version": "assessment-operation/v1", "execution": {"status": "SUCCEEDED"}}), capabilities=caps())
    c = _REAL(_settings(transport_encoding="gzip"), transport=httpx.MockTransport(srv.handler))
    body = json.dumps({"contract": "assessment-request/v1", "pool": {"files": [{"path": "x", "content_b64": "QUFB" * 1000}]}}).encode()
    plan = c.transport_plan()
    r1, r2 = c.assess(body, plan=plan), c.assess(body, plan=plan)
    (_, _, e1, b1), (_, _, e2, b2) = srv.posts
    assert e1 == e2 == "gzip" and b1 == b2 == body and r1.transport["wire_bytes"] < len(body) and r1.transport["decoded_bytes"] == len(body)
    assert r1.transport["wire_bytes"] == r2.transport["wire_bytes"] and r1.transport["compress_s"] is not None


def test_local_capacity_rejections_happen_before_any_connection():
    srv = Server(lambda *a: pytest.fail("no debe enviarse"), capabilities=caps(max_body=1 * MIB, max_decoded=2 * MIB))
    c = _REAL(_settings(transport_encoding="gzip"), transport=httpx.MockTransport(srv.handler))
    plan = c.transport_plan()
    with pytest.raises(vh.VanHausError) as e:
        c.assess(b"x" * (2 * MIB + 1), plan=plan)
    assert (e.value.code, e.value.reason) == ("LIMIT_EXCEEDED", "DECODED_BODY_TOO_LARGE") and c.last_transport["rejected"] == "DECODED_BODY_TOO_LARGE"
    with pytest.raises(vh.VanHausError) as e:
        c.assess(os.urandom(int(1.5 * MIB)), plan=plan)                       # incompresible: wire > 1 MiB
    assert (e.value.code, e.value.reason) == ("LIMIT_EXCEEDED", "BODY_TOO_LARGE") and c.last_transport["wire_bytes"] > MIB
    assert srv.posts == []


def test_telemetry_keeps_transport_metadata_and_nothing_else():
    rec = TL.sanitize({"transport": {"encoding": "gzip", "wire_bytes": 1, "decoded_bytes": 2, "compress_s": 0.1, "secret": "x", "body": "y"}},
                      version=TL.RECORD_V2)
    assert rec["transport"] == {"encoding": "gzip", "wire_bytes": 1, "decoded_bytes": 2, "compress_s": 0.1}
    assert "transport" not in TL.sanitize({"transport": "texto"}, version=TL.RECORD_V2)
    assert "transport" not in TL.sanitize({"transport": {"encoding": "gzip"}}, version=TL.RECORD_V1)     # v1 congelado


# ═══════════════════════════ A/B: equivalencia identity ≡ gzip por camino ═══════════════════════════
def _adhoc_run(monkeypatch, mode):
    _remote_adhoc_cfg(monkeypatch)
    _gzip_mode(monkeypatch, mode)
    srv = Server(lambda path, body: _ok(_adhoc_operation(body)), capabilities=caps()).install(monkeypatch)
    calls = _forbid_local(monkeypatch)
    out = dsvc.run(_vals(), SECRET)
    rec = dsvc.load_result(out.result_id)
    return out, rec, srv, calls


def test_adhoc_gzip_equals_identity(monkeypatch, shadow_env):
    out_i, rec_i, srv_i, calls_i = _adhoc_run(monkeypatch, "identity")
    out_g, rec_g, srv_g, calls_g = _adhoc_run(monkeypatch, "gzip")
    assert out_i.state == out_g.state == "SUCCESS" and calls_i == calls_g == []
    assert [p[2] for p in srv_i.posts] == [None] and [p[2] for p in srv_g.posts] == ["gzip"] and len(srv_g.gets) == 1 and srv_i.gets == []
    ji, jg = json.loads(srv_i.posts[0][3]), json.loads(srv_g.posts[0][3])
    ji.pop("client_ref"), jg.pop("client_ref")
    assert ji == jg                                                                       # misma evidencia DECODIFICADA
    pi, pg = rec_i["execution_provenance"], rec_g["execution_provenance"]
    assert pg["executor"] == "VANHAUS_REMOTE" and pi["pool_signature"] == pg["pool_signature"]
    assert pg["request_digest"] == hashlib.sha256(srv_g.posts[0][3]).hexdigest()            # digest del JSON, no de los bytes gzip
    assert rec_i["judgment"]["output_signature"] == rec_g["judgment"]["output_signature"] and rec_i["judgment"]["level"] == rec_g["judgment"]["level"]
    last = _remote_records()[-1]
    assert last["transport"]["encoding"] == "gzip" and last["transport"]["capability"] == vh.CAP_GZIP
    assert last["transport"]["decoded_bytes"] == len(srv_g.posts[0][3]) and last["transport"]["wire_bytes"] < last["transport"]["decoded_bytes"]


def test_governed_gzip_equals_identity_and_local(env, monkeypatch):
    _ruleset(monkeypatch, V7)
    e, ref = _local_reference(monkeypatch)
    ref_core = _envelope_core(ref)
    results = {}
    for mode in ("identity", "gzip"):
        _remote_cfg(monkeypatch)
        _gzip_mode(monkeypatch, mode)
        srv = Server(lambda path, body: _ok(_remote_operation(body)), capabilities=caps()).install(monkeypatch)
        local = _forbid_local_engine(monkeypatch)
        st = asvc.generate(e, force=True)
        env_doc = asvc._load_envelope("Acme", st.terminal_am)
        assert st.state == asvc.CURRENT and local == [] and len(srv.posts) == 1
        results[mode] = (st, env_doc["execution_provenance"], srv)
    (st_i, pv_i, srv_i), (st_g, pv_g, srv_g) = results["identity"], results["gzip"]
    assert _envelope_core(st_i) == _envelope_core(st_g) == ref_core
    assert srv_g.posts[0][2] == "gzip" and srv_i.posts[0][2] is None
    assert pv_g["request_digest"] == hashlib.sha256(srv_g.posts[0][3]).hexdigest() and pv_g["pool_signature"] == pv_i["pool_signature"]
    rec = _records()[-1]
    assert rec["transport"]["encoding"] == "gzip" and rec["executor"] == "VANHAUS_REMOTE"


def test_catalog_gzip_equals_identity_and_the_generator(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)
    response = TP._response(oracle, CAT_CLIENT)
    trees = {}
    for mode in ("identity", "gzip"):
        _gzip_mode(monkeypatch, mode)

        def operate(path, body):
            assert path == "/api/v1/catalog" and json.loads(body)["contract"] == "catalog-request/v1"
            return httpx.Response(200, json={**response, "execution_id": "exec-cat"}, headers={"X-VanHaus-Execution-Id": "exec-cat"})
        srv = Server(operate, capabilities=caps()).install(monkeypatch)
        calls = _forbid_local_catalog(monkeypatch)
        out = tmp_path / f"catalog-{mode}"
        CR.regenerate(pool, out)
        assert calls == [] and len(srv.posts) == 1
        trees[mode] = (_md_tree(out), srv.posts[0])
    assert trees["identity"][0] == trees["gzip"][0] == _md_tree(oracle)
    bi, bg = json.loads(trees["identity"][1][3]), json.loads(trees["gzip"][1][3])
    bi.pop("client_ref", None), bg.pop("client_ref", None)
    assert bi == bg and trees["gzip"][1][2] == "gzip"
    recs = [json.loads(l) for l in (remote / "vanhaus_shadow" / "catalog.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "transport" in recs[-1] and recs[-1]["transport"]["encoding"] == "gzip" and recs[-1]["executor"] == "VANHAUS_REMOTE"


# ═══════════════════════════ pre-chequeos: límite decodificado vs límite de transporte ═══════════════════════════
def _big_pool(root, client, n=40, size=600_000):
    """Pool sintético cuyo JSON+base64 SUPERA 16 MiB pero comprime muy por debajo (texto CSN repetitivo, como la evidencia real)."""
    for i in range(n):
        p = root / client / "views" / f"V_{i:03d}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        unit = json.dumps({"definitions": {f"V_{i:03d}": {"kind": "entity", "elements": {f"COL_{k}": {"type": "cds.String", "length": 40}
                                                                                         for k in range(40)}}}}).encode()
        p.write_bytes((unit * (size // len(unit) + 1))[:size])
    return root


def test_builder_prechecks_use_the_decoded_limit_of_the_plan(tmp_path):
    pool = _big_pool(tmp_path / "pool", "Grande")
    with pytest.raises(A.CatalogRequestError) as e:                                     # histórico: rechazo por el límite de 16 MiB (sin leer)
        A.build_catalog_request(pool_root=pool, catalog_root=tmp_path / "cat", only_clients=["Grande"])
    assert e.value.reason == "BODY_TOO_LARGE_ESTIMATED"
    build = A.build_catalog_request(pool_root=pool, catalog_root=tmp_path / "cat", only_clients=["Grande"], max_body_bytes=64 * MIB)
    assert 16 * MIB < len(build.body) <= 64 * MIB and len(gzip.compress(build.body, 6, mtime=0)) < 16 * MIB
    files, conns = SH.pool_files(pool, "Grande", "General")
    with pytest.raises(SH._Limit):
        SH.build_request_governed(pool, "Grande", "General", terminal_am="X", ruleset=V7, ratified=[], governed_names=None)
    body, sizes, _f, _c = SH.build_request_governed(pool, "Grande", "General", terminal_am="X", ruleset=V7, ratified=[], governed_names=None,
                                                    max_body_bytes=64 * MIB)
    assert sizes["body_bytes"] == len(body) > 16 * MIB


def test_catalog_over_16_mib_json_is_admitted_with_gzip_and_rejected_without(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "VANHAUS_REMOTE_CLIENTS", "Grande")
    pool = _big_pool(tmp_path / "pool", "Grande")
    sent = []

    def operate(path, body):
        sent.append(len(body))
        return httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "ENGINE_BUSY"}})
    for mode, expected in (("identity", "REQUEST:LIMIT_EXCEEDED:BODY_TOO_LARGE_ESTIMATED"), ("gzip", "ENGINE_BUSY:503")):
        _gzip_mode(monkeypatch, mode)
        Server(operate, capabilities=caps()).install(monkeypatch)
        _forbid_local_catalog(monkeypatch)
        with pytest.raises(CR.CatalogRemoteError) as e:
            CR._remote_client(pool, tmp_path / "out", "Grande", None)
        assert e.value.code == expected
    assert len(sent) == 1 and sent[0] > 16 * MIB                                       # identity nunca envió; gzip envió UNA vez (sin reintento)
    recs = [json.loads(l) for l in (remote / "vanhaus_shadow" / "catalog.jsonl").read_text(encoding="utf-8").splitlines()]
    assert recs[-1]["transport"]["wire_bytes"] < 16 * MIB < recs[-1]["transport"]["decoded_bytes"]


def test_server_without_gzip_keeps_identity_limits_and_never_downgrades_after_failure(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "VANHAUS_REMOTE_CLIENTS", "Grande")
    pool = _big_pool(tmp_path / "pool", "Grande")
    _gzip_mode(monkeypatch)
    srv = Server(lambda *a: pytest.fail("no debe enviarse"), capabilities=caps(encodings=("identity",))).install(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR._remote_client(pool, tmp_path / "out", "Grande", None)
    assert e.value.code == "REQUEST:LIMIT_EXCEEDED:BODY_TOO_LARGE_ESTIMATED" and srv.posts == [] and len(srv.gets) == 1


def test_remote_capability_failure_is_a_technical_failure_without_operation(env, monkeypatch):
    _remote_cfg(monkeypatch)
    _gzip_mode(monkeypatch)
    srv = Server(lambda *a: pytest.fail("no debe enviarse"), capabilities=None, caps_status=401).install(monkeypatch)
    local = _forbid_local_engine(monkeypatch)
    st = asvc.generate(entry("Acme", ACME))
    assert st.error_code == "REMOTE_CAPABILITIES:UNAUTHORIZED:401" and st.judgment is None and srv.posts == [] and local == []
    assert _records()[-1]["error_code"] == "CAPABILITIES:UNAUTHORIZED:401"
