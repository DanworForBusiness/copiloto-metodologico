"""API-3.1 — VanHaus Assessment SHADOW (AD_HOC): homologación focalizada con transporte SIMULADO (``httpx.MockTransport``) y evidencia sintética.

Sin red, sin engine.vanhaus.co, sin SAP, sin credenciales reales. El "remoto" simulado ejecuta el MISMO motor institucional sobre los archivos que viajan
en el cuerpo (así se verifica de punta a punta que la petición preserva bytes, rutas y contexto) y devuelve la forma ``assessment-operation/v1``
contrastada con VanHaus @ 2e9dca28. La extracción real se sustituye con el fixture ``fake_export`` existente (evidencia sintética).
"""
from __future__ import annotations

import base64
import copy
import json
import logging
import tempfile
from pathlib import Path

import httpx
import pytest

import config
from tests.webapp.test_datasphere_assessment import SECRET, VALID, fake_export  # noqa: F401  (fixture reutilizado)
from tools.catalog.methodological_judgment import evaluate_judgment
from tools.catalog.modeling_assessment import connection_catalog as CC
from tools.catalog.modeling_assessment import shadow as ma_shadow
from webapp.services import assessment_service as asvc
from webapp.services import assessment_shadow as SH
from webapp.services import datasphere_assessment_service as svc
from webapp.services import vanhaus_client as vh

VH_SECRET = "vh-SYNTHETIC-secret-000"
CONN_EXTRA = {"host": "SYNTH-HOST-SHOULD-NOT-TRAVEL.invalid", "technicalUser": "SYNTH_TECH_USER", "description": "ficha sintética"}


def _vals():
    return svc.FormValues(host=VALID["host"], token_url=VALID["token_url"], client_id=VALID["datasphere_client_id"], space=VALID["space"],
                          root_object=VALID["datasphere_root_object"], client=VALID["client"])


@pytest.fixture()
def shadow_env(monkeypatch, fake_export):  # noqa: F811
    """SHADOW habilitado para el cliente sintético + fichas de conexión sintéticas COMPLETAS materializadas en el workspace (como lo hace el Hub en vivo)."""
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_MODE", "SHADOW")
    monkeypatch.setattr(config, "VANHAUS_SHADOW_CLIENTS", "Acme")
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", "https://engine.vanhaus.co")
    monkeypatch.setattr(config, "VANHAUS_CLIENT_ID", "danwor-hub-test")
    monkeypatch.setattr(config, "VANHAUS_CLIENT_SECRET", VH_SECRET)

    def materialize(pool_dir, values, client_secret):
        d = Path(pool_dir) / "Conexiones"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"conn_space_{values.space}.json").write_text(json.dumps([{"name": "S4PREM", "typeId": "SAPS4HANAOP", **CONN_EXTRA}, 7]), encoding="utf-8")
        (d / f"conn_space_{values.space}_S4PREM.json").write_text(json.dumps({"name": "S4PREM", "typeId": "SAPS4HANAOP", **CONN_EXTRA}), encoding="utf-8")
        return 2
    monkeypatch.setattr(svc, "_materialize_live_connections", materialize)
    return fake_export


def _remote_operation(body: bytes) -> dict:
    """Remoto SIMULADO: reconstruye el pool desde el cuerpo y aplica el MISMO motor (paridad esperada). Forma de VanHaus ``assessment-operation/v1``."""
    req = json.loads(body)
    pool = req["pool"]
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for f in pool["files"]:
            p = root / f["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(base64.b64decode(f["content_b64"]))
        ext: dict = {}
        prof, code = asvc.assess_evidence_root(root, pool["client"], pool["root_object"], pool["domain"], evidence_scope=pool.get("evidence_scope"),
                                               root_type=pool.get("root_type"), extensions_out=ext)
        _k, group = ma_shadow.select_pool(root, pool["client"], pool["domain"])
        sig = ma_shadow.pool_signature(root, [*group["jsons"], *group["txts"]])
    assert code is None
    j = evaluate_judgment(copy.deepcopy(prof), ruleset=req["ruleset"])
    return {"operation_version": "assessment-operation/v1", "mode": "BASELINE_PARITY", "path": "AD_HOC",
            "execution": {"status": "SUCCEEDED", "stage": "JUDGMENT", "error_code": None, "error_detail": None},
            "assessment": {"execution": {"status": "SUCCEEDED"}, "assessment": prof, "meta": {"pool_signature": sig, "evidence_extensions": ext}},
            "judgment_invoked": True, "judgment": {"execution": {"status": "SUCCEEDED"}, "judgment": j}}


def _ok(op: dict, *, status=200) -> httpx.Response:
    return httpx.Response(status, json={"contract": "assessment-response/v1", "execution_id": "exec-synth-1", "operation": op},
                          headers={"X-VanHaus-Execution-Id": "exec-synth-1"})


def _transport(monkeypatch, handler):
    seen: list[httpx.Request] = []

    def h(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: _REAL_CLIENT(s, transport=httpx.MockTransport(h)))
    return seen


_REAL_CLIENT = vh.VanHausClient


def _records() -> list[dict]:
    p = SH.record_path()
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p and p.exists() else []


def _persisted(out) -> dict:
    return svc.load_result(out.result_id)


# ─────────────────────────── LOCAL por defecto ───────────────────────────
@pytest.mark.parametrize("mode", ["", "LOCAL", "REMOTE", "SHADOWX", "local"])
def test_local_by_default_no_call_no_payload_no_record(monkeypatch, fake_export, mode):  # noqa: F811
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_MODE", mode.strip().upper())
    monkeypatch.setattr(config, "VANHAUS_SHADOW_CLIENTS", "Acme")
    monkeypatch.setattr(SH, "build_request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("LOCAL no serializa")))
    monkeypatch.setattr(SH, "after_adhoc", lambda **k: (_ for _ in ()).throw(AssertionError("LOCAL no invoca Shadow")))
    seen = _transport(monkeypatch, lambda r: (_ for _ in ()).throw(AssertionError("LOCAL no abre conexiones")))
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and seen == [] and _records() == []
    assert fake_export["exports"] == 1


def test_allowlist_empty_or_not_matching_is_a_technical_selection_without_transfer(monkeypatch, shadow_env):
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    for allow in ("", " , ; ", "OtroCliente"):
        monkeypatch.setattr(config, "VANHAUS_SHADOW_CLIENTS", allow)
        assert svc.run(_vals(), SECRET).state == "SUCCESS"
    assert seen == [] and _records() == []


@pytest.mark.parametrize("url,secret", [("http://engine.vanhaus.co", VH_SECRET), ("https://evil.example.com", VH_SECRET), ("https://engine.vanhaus.co:8443", VH_SECRET),
                                        ("https://engine.vanhaus.co/x", VH_SECRET), ("https://u:p@engine.vanhaus.co", VH_SECRET), ("https://engine.vanhaus.co", "")])
def test_invalid_config_never_transmits_and_never_compromises_local(monkeypatch, shadow_env, url, secret):
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", url)
    monkeypatch.setattr(config, "VANHAUS_CLIENT_SECRET", secret)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and seen == []
    (rec,) = _records()
    assert rec["comparison"] == SH.INTEGRATION_FAILURE and rec["error_code"].startswith(SH.CONFIG_INVALID)


# ─────────────────────────── SHADOW: comparación ───────────────────────────
def test_shadow_match_preserves_local_bytes_context_and_workspace(monkeypatch, shadow_env):
    captured = {}

    def handler(request):
        captured["body"] = request.content
        captured["auth"] = request.headers.get("authorization")
        captured["url"] = str(request.url)
        # el pool del workspace sigue vivo durante la llamada: bytes EXACTOS en el cuerpo
        req = json.loads(request.content)
        work = next(svc._dirs()[0].iterdir())
        for f in req["pool"]["files"]:
            raw = base64.b64decode(f["content_b64"])
            if "/Conexiones/" in f["path"]:
                assert raw == SH.project_connection_file((work / "pool" / f["path"]).read_bytes())
                assert b"SYNTH-HOST" not in raw and b"technicalUser" not in raw
            else:
                assert raw == (work / "pool" / f["path"]).read_bytes()
        return _ok(_remote_operation(request.content))
    seen = _transport(monkeypatch, handler)
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and len(seen) == 1 and shadow_env["exports"] == 1          # sin segunda extracción
    assert captured["url"] == "https://engine.vanhaus.co/api/v1/assessment" and captured["auth"].startswith("Basic ")
    req = json.loads(captured["body"])
    assert (req["contract"], req["mode"], req["path"]) == ("assessment-request/v1", "BASELINE_PARITY", "AD_HOC")
    assert req["ruleset"] == asvc.active_ruleset() and "ratified_contracts" not in req
    pool = req["pool"]
    assert (pool["client"], pool["domain"], pool["root_object"], pool["generic_root"], pool["root_type"]) == ("Acme", "General", "4AM_ACME", True, "analytic-model")
    assert "governed_names" not in pool and "connection_spaces" not in pool and set(pool["evidence_scope"]) == {"requested_features", "effective_features"}
    assert all(not f["path"].startswith("/") and ".." not in f["path"] for f in pool["files"])
    (rec,) = _records()
    assert rec["comparison"] == SH.MATCH and rec["diff_paths"] == [] and rec["execution_id"] == "exec-synth-1"
    s = rec["signatures"]
    assert s["pool_signature"]["local"] == s["pool_signature"]["remote"] and s["artifact_signature"]["local"] == s["artifact_signature"]["remote"]
    assert s["output_signature"]["local"] == s["output_signature"]["remote"] is not None
    assert list(svc._dirs()[0].iterdir()) == []                                               # limpieza del workspace intacta


def test_shadow_does_not_change_the_local_result_nor_the_provisional_judgment(monkeypatch, shadow_env):
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_MODE", "")
    local = svc.run(_vals(), SECRET)
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_MODE", "SHADOW")
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    shadow = svc.run(_vals(), SECRET)
    a, b = _persisted(local), _persisted(shadow)
    assert set(a) == set(b) and "judgment" not in b
    strip = lambda d: {k: v for k, v in d.items() if k not in ("result_id", "created_at", "expires_at", "id", "created", "operation_id")}
    assert asvc._artifact_signature(a["profile"]) == asvc._artifact_signature(b["profile"])
    assert json.dumps(strip(a), sort_keys=True, default=str).replace(local.result_id, "") == json.dumps(strip(b), sort_keys=True, default=str).replace(shadow.result_id, "")
    pj = asvc.provisional_judgment(b["profile"])                                                # el Hub sigue calculándolo al ABRIR el informe
    assert pj["output_signature"] == _records()[-1]["signatures"]["output_signature"]["local"]


def test_mismatch_and_additive_difference(monkeypatch, shadow_env):
    def mismatch(r):
        op = _remote_operation(r.content)
        op["judgment"]["judgment"]["level"] = "PLENA_SINTETICA"
        return _ok(op)

    def additive(r):
        op = _remote_operation(r.content)
        op["assessment"]["assessment"]["vanhaus_only_field"] = {"x": 1}
        return _ok(op)
    _transport(monkeypatch, mismatch)
    svc.run(_vals(), SECRET)
    _transport(monkeypatch, additive)
    svc.run(_vals(), SECRET)
    m, a = _records()
    assert m["comparison"] == SH.MISMATCH and "judgment/level:changed" in m["diff_paths"]
    assert a["comparison"] == SH.ADDITIVE_DIFFERENCE and a["diff_paths"] == ["profile/vanhaus_only_field:added"], a["diff_paths"]
    assert all("PLENA_SINTETICA" not in json.dumps(r) for r in (m, a))                       # rutas sin valores


@pytest.mark.parametrize("handler,code", [
    (lambda r: httpx.Response(401, json={"contract": "service-error/v1", "error": {"code": "UNAUTHORIZED", "reason": None}}), "UNAUTHORIZED:401"),
    (lambda r: httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "ENGINE_BUSY", "reason": None}}), "ENGINE_BUSY:503"),
    (lambda r: httpx.Response(500, json={"contract": "service-error/v1", "error": {"code": "SERVICE_ERROR", "reason": None}}), "HTTP_ERROR:500"),
    (lambda r: httpx.Response(302, headers={"Location": "https://evil.example.com/"}), "REDIRECT_REFUSED:302"),
    (lambda r: httpx.Response(200, json={"contract": "otro"}), "RESPONSE_INVALID:200"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t", request=r)), "TIMEOUT"),
    (lambda r: (_ for _ in ()).throw(httpx.ConnectError("x", request=r)), "TRANSPORT_ERROR"),
])
def test_technical_failures_are_integration_failures_and_local_is_intact(monkeypatch, shadow_env, handler, code):
    seen = _transport(monkeypatch, handler)
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and len(seen) == 1                                          # una sola solicitud: sin reintentos ni redirecciones
    (rec,) = _records()
    assert rec["comparison"] == SH.INTEGRATION_FAILURE and rec["error_code"] == code
    assert rec["comparison"] != SH.MATCH and "judgment" not in json.dumps(rec["diff_paths"])


def test_remote_operation_not_succeeded_is_not_evaluable_never_nd(monkeypatch, shadow_env):
    def failed(r):
        op = _remote_operation(r.content)
        op["execution"] = {"status": "FAILED", "stage": "ASSESSMENT", "error_code": "ASSESSMENT_ERROR"}
        return _ok(op)
    _transport(monkeypatch, failed)
    assert svc.run(_vals(), SECRET).state == "SUCCESS"
    (rec,) = _records()
    assert rec["comparison"] == SH.NOT_EVALUABLE and rec["error_code"].startswith("REMOTE_FAILED")


@pytest.mark.parametrize("attr,value,reason", [("MAX_FILES", 1, "TOO_MANY_FILES"), ("MAX_FILE_BYTES", 10, "FILE_TOO_LARGE"),
                                               ("MAX_BODY_BYTES", 100, "BODY_TOO_LARGE_ESTIMATED")])
def test_payload_limits_are_not_evaluable_without_reading_or_sending(monkeypatch, shadow_env, attr, value, reason):
    monkeypatch.setattr(SH, attr, value)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    assert svc.run(_vals(), SECRET).state == "SUCCESS" and seen == []
    (rec,) = _records()
    assert (rec["comparison"], rec["error_code"]) == (SH.NOT_EVALUABLE, f"{SH.LIMIT_EXCEEDED}:{reason}")


def test_serialized_body_limit_is_checked_after_building(monkeypatch, shadow_env, tmp_path):
    work = tmp_path / "p"
    for rel, data in {"Acme/views/1VR.json": b"{}", "Acme/analytic-models/4AM.json": b"{}"}.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_bytes(data)
    monkeypatch.setattr(SH, "pool_files", lambda pool, c: ([work / "Acme/views/1VR.json", work / "Acme/analytic-models/4AM.json"], []))
    monkeypatch.setattr(SH, "MAX_BODY_BYTES", 200)
    with pytest.raises(SH._Limit) as e:
        SH.build_request(work, "Acme", root_object="4AM", root_type=None, evidence_scope={"requested_features": ["x" * 300]}, ruleset="judgment-rules/v4")
    assert e.value.reason == "BODY_TOO_LARGE"


def test_record_failure_has_no_local_impact(monkeypatch, shadow_env, caplog):
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    monkeypatch.setattr(SH, "record_path", lambda: (_ for _ in ()).throw(PermissionError("disco")))
    caplog.set_level(logging.WARNING)
    assert svc.run(_vals(), SECRET).state == "SUCCESS"
    assert "vanhaus_shadow registro omitido: PermissionError" in caplog.text


def test_shadow_internal_error_is_isolated(monkeypatch, shadow_env):
    monkeypatch.setattr(SH, "pool_files", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS"
    (rec,) = _records()
    assert rec["comparison"] == SH.NOT_EVALUABLE and rec["error_code"] == "POOL_UNAVAILABLE:RuntimeError"


def test_no_secrets_bodies_or_profiles_in_logs_records_or_results(monkeypatch, shadow_env, caplog):
    caplog.set_level(logging.DEBUG)
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    out = svc.run(_vals(), SECRET)
    text = caplog.text + SH.record_path().read_text(encoding="utf-8") + json.dumps(_persisted(out), default=str) + " ".join(out.trace)
    basic = base64.b64encode(f"danwor-hub-test:{VH_SECRET}".encode()).decode()
    for forbidden in (SECRET, VH_SECRET, basic, "content_b64", "SYNTH-HOST", "authorization"):
        assert forbidden not in text, forbidden
    rec = _records()[-1]
    assert set(rec) == {"contract", "ts", "case", "path", "ruleset", "execution_id", "comparison", "error_code", "signatures", "diff_paths", "durations_s", "sizes"}
    assert "Settings(" not in repr(vh.settings_from_config()[0]) or "<redacted>" in repr(vh.settings_from_config()[0])


# ─────────────────────────── cliente HTTP ───────────────────────────
def test_client_settings_and_transport_hardening(monkeypatch):
    for url in ("https://engine.vanhaus.co", "https://engine.vanhaus.co/"):
        monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", url)
        monkeypatch.setattr(config, "VANHAUS_CLIENT_ID", "id")
        monkeypatch.setattr(config, "VANHAUS_CLIENT_SECRET", VH_SECRET)
        s, why = vh.settings_from_config()
        assert why is None and s.base_url == "https://engine.vanhaus.co" and VH_SECRET not in repr(s)
    monkeypatch.setattr(config, "VANHAUS_CLIENT_ID", "a:b")
    assert vh.settings_from_config() == (None, "CREDENTIALS_NOT_REPRESENTABLE")
    kwargs = {}
    real = httpx.Client

    def spy(**kw):
        kwargs.update(kw)
        return real(**kw)
    monkeypatch.setattr(vh.httpx, "Client", spy)
    bad = lambda r: httpx.Response(200, json={"contract": "assessment-response/v1", "operation": None})
    c = vh.VanHausClient(vh.Settings("https://engine.vanhaus.co", "id", VH_SECRET), transport=httpx.MockTransport(bad))
    with pytest.raises(vh.VanHausError) as e:
        c.assess(b"{}")                                                                       # operation ausente: respuesta inválida
    assert e.value.code == vh.RESPONSE_INVALID
    assert kwargs["verify"] is True and kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
    t = kwargs["timeout"]
    assert (t.connect, t.read, t.write) == (5.0, 120.0, 30.0)


# ─────────────────────────── API-D07 ───────────────────────────
def test_connection_projection_preserves_the_only_assessment_consumer(tmp_path):
    full, proj = tmp_path / "full", tmp_path / "proj"
    for base in (full, proj):
        (base / "C" / "Conexiones").mkdir(parents=True)
    files = {
        "conn_space_SP.json": json.dumps([{"name": "A", "typeId": "SAPSF", **CONN_EXTRA}, {"name": "B", "typeId": "ODATA", "x": [1]}, 3, None]).encode(),
        "conn_space_SP_A.json": json.dumps({"name": "A", "typeId": "SAPSF", **CONN_EXTRA}).encode(),
        "conn_space_SP_DUP.json": json.dumps({"name": "B", "typeId": "OTRO"}).encode(),
        "conn_space_SP_BROKEN.json": b"{no json", "conn_space_SP_SCALAR.json": b'"x"', "conn_space_OTRO.json": json.dumps([{"name": "Z", "typeId": "T"}]).encode(),
    }
    for n, raw in files.items():
        (full / "C" / "Conexiones" / n).write_bytes(raw)
        (proj / "C" / "Conexiones" / n).write_bytes(SH.project_connection_file(raw))
    for spaces in (None, ["SP"], ["OTRO"], ["NADA"]):
        assert CC.connection_types(full, "C", spaces) == CC.connection_types(proj, "C", spaces)
    assert CC.spaces_of(full, "C") == CC.spaces_of(proj, "C") == ["OTRO", "SP"]
    assert CC.connection_types(full, "C") == {"A": "SAPSF", "Z": "T"}                           # B divergente: abstención en ambos
    for n in files:
        assert b"SYNTH-HOST" not in (proj / "C" / "Conexiones" / n).read_bytes()
