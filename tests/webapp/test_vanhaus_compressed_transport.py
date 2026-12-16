"""Modalidad GOBERNADA — transporte del cliente compartido de VanHaus (Catalog, AD_HOC, GOVERNED) con la credencial ÚNICA ``VANHAUS_API_KEY``.
Transporte SIMULADO (``transport_for`` emula ``governed-execution/v1``) y evidencia SINTÉTICA.

* sin consulta de capacidades (no admite la API Key): gzip fijo del contrato gobernado, ``Content-Digest`` sobre los bytes EFECTIVAMENTE
  enviados, ``Idempotency-Key`` registrada antes de enviar; el JSON decodificado (``request_digest`` y firmas) es el mismo que en LOCAL;
* límites NO determinables por el consumidor: no inventa techos (ni 16, ni 44, ni 64 MiB); el servicio rechaza un exceso (413) ANTES de
  autorizar, sin reserva ni consumo; las validaciones locales siguen vigentes para un plan con límites explícitos;
* una operación ⇒ una autorización y, si tuvo éxito, un consumo; sin reintentos, sin downgrade, sin LOCAL.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os

import httpx
import pytest

import config
from tests.webapp.test_datasphere_assessment import SECRET  # noqa: F401
from tests.webapp.vanhaus_fixtures import VH_SECRET, _vals, fake_export, remote_env, transport_for  # noqa: F401
from tests.webapp.test_vanhaus_catalog_remote import CLIENT as CAT_CLIENT
from tests.webapp.test_vanhaus_catalog_remote import _forbid_local_catalog, _md_tree, _oracle, remote  # noqa: F401
from tests.webapp.test_vanhaus_governed_remote import _forbid_local_engine, _local_reference, _remote_cfg
from tests.webapp.vanhaus_governed_fixtures import V7, _envelope_core, _ok, _records, _remote_operation, _ruleset, env  # noqa: F401
from tests.webapp.test_vanhaus_remote_operational import _adhoc_operation, _forbid_local, _remote_adhoc_cfg, _remote_records
from webapp.services import assessment_remote as RM
from webapp.services import assessment_service as asvc
from webapp.services import catalog_remote as CR
from webapp.services import catalog_request_adapter as A
from webapp.services import datasphere_assessment_service as dsvc
from webapp.services import vanhaus_client as vh
from webapp.services import vanhaus_request as VR
from webapp.services import vanhaus_telemetry as TL

import test_catalog_projection as TP

_REAL = vh.VanHausClient
MIB = 1024 * 1024


class Server:
    """VanHaus SIMULADO en modalidad gobernada: guarda cada envío TAL COMO VIAJA (encoding, digest declarado, clave, bytes) y delega el JSON
    DECODIFICADO a ``operate``."""

    def __init__(self, operate):
        self.operate, self.wire = operate, []
        self.mock, self.seen = transport_for(lambda r: self.operate(r.url.path, r.content), governed=self._record)

    def _record(self, kind, request):
        if kind == "post":
            self.wire.append({"encoding": request.headers.get("content-encoding"), "digest": request.headers.get("content-digest"),
                              "key": request.headers.get("idempotency-key"), "auth": request.headers.get("authorization"),
                              "bytes": request.content})
        return None

    def install(self, monkeypatch):
        monkeypatch.setattr(vh, "_sleep", lambda s: None)
        monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: _REAL(s, transport=self.mock))
        return self

    @property
    def posts(self):
        """Operaciones DECODIFICADAS que llegaron al motor: (path, cuerpo)."""
        return [(r.url.path, r.content) for r in self.seen]


def _settings():
    return vh.Settings(base_url="https://engine.vanhaus.co", api_key=VH_SECRET)


def _digest_of(raw: bytes) -> str:
    import base64
    return f"sha-256=:{base64.b64encode(hashlib.sha256(raw).digest()).decode()}:"


# ═══════════════════════════ cliente: plan, digest, determinismo, límites ═══════════════════════════
def test_there_is_no_consumer_encoding_setting_and_the_plan_is_the_governed_one_without_traffic(monkeypatch):
    for k, v in {"VANHAUS_API_BASE_URL": "https://engine.vanhaus.co", "VANHAUS_API_KEY": VH_SECRET}.items():
        monkeypatch.setattr(config, k, v)
    monkeypatch.setenv("VANHAUS_TRANSPORT_ENCODING", "br")                              # variable de transición: inerte
    s, why = vh.settings_from_config()
    assert why is None and not hasattr(s, "transport_encoding") and not hasattr(config, "VANHAUS_TRANSPORT_ENCODING")
    srv = Server(lambda *a: pytest.fail("sin operación"))
    plan = _REAL(s, transport=srv.mock).transport_plan()
    assert plan == vh.GOVERNED_PLAN and (plan.encoding, plan.max_wire_bytes, plan.max_decoded_bytes) == ("gzip", None, None)
    assert not srv.seen.caps and srv.wire == [] and not hasattr(vh.VanHausClient, "capabilities")


def test_gzip_body_is_deterministic_the_digest_covers_the_sent_bytes_and_decodes_to_the_same_json(monkeypatch):
    srv = Server(lambda path, body: _ok({"operation_version": "assessment-operation/v1", "execution": {"status": "SUCCEEDED"}})).install(monkeypatch)
    c = _REAL(_settings(), transport=srv.mock)
    body = json.dumps({"contract": "assessment-request/v1", "pool": {"files": [{"path": "x", "content_b64": "QUFB" * 1000}]}}).encode()
    r1, r2 = c.assess(body), c.assess(body)
    w1, w2 = srv.wire
    assert w1["encoding"] == w2["encoding"] == "gzip" and w1["bytes"] == w2["bytes"] and gzip.decompress(w1["bytes"]) == body
    assert w1["digest"] == _digest_of(w1["bytes"]) != _digest_of(body)                   # digest de los bytes ENVIADOS (gzip), no del JSON
    assert w1["auth"] == f"Bearer {VH_SECRET}" and w1["key"] != w2["key"]                 # dos operaciones pedidas ⇒ dos identidades (no es reintento)
    assert [p[1] for p in srv.posts] == [body, body]
    assert r1.transport["wire_bytes"] == len(w1["bytes"]) < len(body) == r1.transport["decoded_bytes"] and r1.transport["compress_s"] is not None
    assert r1.transport["mode"] == "GOVERNED" and r1.transport["capability"] == vh.CAP_GOVERNED and r1.transport["replay"] is False
    assert [e[0] for e in srv.seen.governed] == ["authorized", "consumed", "status", "result"] * 2


def test_explicit_plan_limits_still_reject_before_any_connection(monkeypatch):
    srv = Server(lambda *a: pytest.fail("no debe enviarse")).install(monkeypatch)
    c = _REAL(_settings(), transport=srv.mock)
    plan = vh.TransportPlan("gzip", 1 * MIB, 2 * MIB, "TEST")
    with pytest.raises(vh.VanHausError) as e:
        c.assess(b"x" * (2 * MIB + 1), plan=plan)
    assert (e.value.code, e.value.reason) == ("LIMIT_EXCEEDED", "DECODED_BODY_TOO_LARGE") and c.last_transport["rejected"] == "DECODED_BODY_TOO_LARGE"
    with pytest.raises(vh.VanHausError) as e:
        c.assess(os.urandom(int(1.5 * MIB)), plan=plan)                       # incompresible: wire > 1 MiB
    assert (e.value.code, e.value.reason) == ("LIMIT_EXCEEDED", "BODY_TOO_LARGE") and c.last_transport["wire_bytes"] > MIB
    assert srv.wire == [] and vh.GovernedLedger.for_config().pending() == []


def test_telemetry_keeps_transport_metadata_and_nothing_else():
    rec = TL.sanitize({"transport": {"encoding": "gzip", "wire_bytes": 1, "decoded_bytes": 2, "compress_s": 0.1, "secret": "x", "body": "y"}},
                      version=TL.RECORD_V2)
    assert rec["transport"] == {"encoding": "gzip", "wire_bytes": 1, "decoded_bytes": 2, "compress_s": 0.1}
    assert "transport" not in TL.sanitize({"transport": "texto"}, version=TL.RECORD_V2)
    assert "transport" not in TL.sanitize({"transport": {"encoding": "gzip"}}, version=TL.RECORD_V1)     # v1 congelado


# ═══════════════════════════ A/B: equivalencia con la referencia por camino ═══════════════════════════
def test_adhoc_governed_transport_preserves_the_decoded_evidence(monkeypatch, remote_env):
    _remote_adhoc_cfg(monkeypatch)
    srv = Server(lambda path, body: _ok(_adhoc_operation(body))).install(monkeypatch)
    calls = _forbid_local(monkeypatch)
    out = dsvc.run(_vals(), SECRET)
    rec = dsvc.load_result(out.result_id)
    assert out.state == "SUCCESS" and calls == [] and len(srv.wire) == 1 and srv.wire[0]["encoding"] == "gzip"
    sent = gzip.decompress(srv.wire[0]["bytes"])
    assert sent == srv.posts[0][1]
    prov = rec["execution_provenance"]
    assert prov["executor"] == "VANHAUS_REMOTE" and prov["request_digest"] == hashlib.sha256(sent).hexdigest()   # digest del JSON, no de gzip
    last = _remote_records()[-1]
    assert last["transport"]["encoding"] == "gzip" and last["transport"]["capability"] == vh.CAP_GOVERNED
    assert last["transport"]["decoded_bytes"] == len(sent) and last["transport"]["wire_bytes"] == len(srv.wire[0]["bytes"])


def test_governed_assessment_equals_local(env, monkeypatch):
    _ruleset(monkeypatch, V7)
    e, ref = _local_reference(monkeypatch)
    ref_core = _envelope_core(ref)
    _remote_cfg(monkeypatch)
    srv = Server(lambda path, body: _ok(_remote_operation(body))).install(monkeypatch)
    local = _forbid_local_engine(monkeypatch)
    st = asvc.generate(e, force=True)
    env_doc = asvc._load_envelope("Acme", st.terminal_am)
    assert st.state == asvc.CURRENT and local == [] and len(srv.posts) == 1 and _envelope_core(st) == ref_core
    assert env_doc["execution_provenance"]["request_digest"] == hashlib.sha256(srv.posts[0][1]).hexdigest()
    assert srv.seen.events("consumed") and len(srv.seen.events("consumed")) == 1
    rec = _records()[-1]
    assert rec["transport"]["encoding"] == "gzip" and rec["executor"] == "VANHAUS_REMOTE"


def test_catalog_governed_equals_the_generator(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)
    response = TP._response(oracle, CAT_CLIENT)

    def operate(path, body):
        assert path == "/api/v1/catalog" and json.loads(body)["contract"] == "catalog-request/v1"
        return httpx.Response(200, json={**response, "execution_id": "exec-cat"})
    srv = Server(operate).install(monkeypatch)
    calls = _forbid_local_catalog(monkeypatch)
    out = tmp_path / "catalog"
    CR.regenerate(pool, out)
    assert calls == [] and len(srv.posts) == 1 and srv.wire[0]["encoding"] == "gzip" and _md_tree(out) == _md_tree(oracle)
    assert len(srv.seen.events("consumed")) == 1
    recs = [json.loads(l) for l in (remote / "vanhaus_shadow" / "catalog.jsonl").read_text(encoding="utf-8").splitlines()]
    assert recs[-1]["transport"]["encoding"] == "gzip" and recs[-1]["executor"] == "VANHAUS_REMOTE"


# ═══════════════════════════ pre-chequeos: límite decodificado vs límite de transporte ══════════════════════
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
    with pytest.raises(VR.RequestLimit):                                                # límite ANUNCIADO menor: rechazo local
        VR.build_request_governed(pool, "Grande", "General", terminal_am="X", ruleset=V7, ratified=[], governed_names=None, max_body_bytes=16 * MIB)
    body, sizes, _f = VR.build_request_governed(pool, "Grande", "General", terminal_am="X", ruleset=V7, ratified=[], governed_names=None)
    assert sizes["body_bytes"] == len(body) > 16 * MIB                                  # sin límite anunciado, el consumidor no inventa uno


def test_catalog_over_16_mib_is_sent_once_with_gzip_and_the_service_decides(remote, monkeypatch, tmp_path):
    # Sin techo inventado por el consumidor: >16 MiB decodificado viaja UNA vez comprimido; el servicio (aquí: ocupación antes de autorizar)
    # decide, sin reserva ni consumo, y no hay reintento ni downgrade.
    pool = _big_pool(tmp_path / "pool", "Grande")
    srv = Server(lambda path, body: httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "ENGINE_BUSY"}})).install(monkeypatch)
    _forbid_local_catalog(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR._remote_client(pool, tmp_path / "out", "Grande", None)
    assert e.value.code == "ENGINE_BUSY:503" and len(srv.wire) == 1 and srv.wire[0]["encoding"] == "gzip"
    assert len(srv.posts[0][1]) > 16 * MIB > len(srv.wire[0]["bytes"]) and srv.seen.events("consumed") == []
    recs = [json.loads(l) for l in (remote / "vanhaus_shadow" / "catalog.jsonl").read_text(encoding="utf-8").splitlines()]
    assert recs[-1]["transport"]["wire_bytes"] < 16 * MIB < recs[-1]["transport"]["decoded_bytes"]
