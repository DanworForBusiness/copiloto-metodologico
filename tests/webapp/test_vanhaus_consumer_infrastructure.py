"""HCA-1 — Infraestructura compartida del consumidor VanHaus: cliente (fachadas Assessment / Catalog), taxonomía API-D09 del consumidor, configuración
por capacidad y telemetría. Solo transporte SIMULADO (``httpx.MockTransport``) y datos sintéticos: sin red, sin engine.vanhaus.co, sin credenciales reales.
Las formas de respuesta replican los contratos efectivos de VanHaus @ 9f77764d (``catalog-response/v1`` → ``catalog-operation/v1`` → ``catalog-build/v2``;
``assessment-response/v1`` → ``assessment-operation/v1``; ``service-error/v1``).
"""
from __future__ import annotations

import base64
import json
import logging
import ssl

import httpx
import pytest

import config
from tests.webapp.test_vanhaus_assessment_shadow import (VH_SECRET, _ok, _records, _remote_operation, _transport, _vals,  # noqa: F401
                                                         fake_export, shadow_env)
from tests.webapp.test_datasphere_assessment import SECRET
from webapp.services import assessment_shadow as SH
from webapp.services import datasphere_assessment_service as svc
from webapp.services import vanhaus_adoption as AD
from webapp.services import vanhaus_client as vh
from webapp.services import vanhaus_telemetry as TL

SETTINGS = vh.Settings("https://engine.vanhaus.co", "danwor-hub-test", VH_SECRET)
EID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _fresh_warnings():
    AD.reset_warnings()
    yield
    AD.reset_warnings()


def _client(handler):
    seen: list[httpx.Request] = []

    def h(request):
        seen.append(request)
        return handler(request)
    return vh.VanHausClient(SETTINGS, transport=httpx.MockTransport(h)), seen


def _catalog_request(**extra) -> bytes:
    doc = {"contract": "catalog-request/v1", "pool": {"files": [{"path": "Cliente_Sint/views/1VR.json", "content_b64": base64.b64encode(b"{}").decode()}]},
           "context": {"governed_names": None, "curation": None, "previous_outputs": [], "retired": None, "reactivate": [], "only_clients": ["Cliente_Sint"]},
           "client_ref": "hca1-synthetic", **extra}
    return json.dumps(doc).encode()


def _catalog_operation(status="SUCCEEDED", admissibility="ADMITTED", catalog_contract="catalog-build/v2", with_catalog=True) -> dict:
    catalog = {"core_version": "catalog-core/v1", "contract": catalog_contract,
               "execution": {"status": status, "stage": "BUILD", "error_code": None, "error_detail": None},
               "groups": [], "obsolete_outputs": [], "diagnostics": {"portability_policy": None, "pending_capabilities": []},
               "signatures": {"evidence": None, "result": None, "context": None, "policy": None, "implementation": {"engine": "e" * 64}},
               "provenance": {"legacy_baseline": "77eab07092656f1270aae540525e11ada4a1f7d2"}}
    return {"operation_version": "catalog-operation/v1", "catalog_contract": catalog_contract,
            "execution": {"status": status, "stage": "BUILD", "error_code": None if status == "SUCCEEDED" else "CONTEXT_INVALID", "error_detail": None},
            "admissibility": {"status": admissibility, "error_code": None if admissibility == "ADMITTED" else "CONTEXT_INVALID"},
            "catalog": catalog if with_catalog else None}


def _catalog_ok(op=None, *, header=EID, body_id=EID, contract="catalog-response/v1"):
    doc = {"contract": contract, "execution_id": body_id, "service_version": "0.0.1", "client_ref": "hca1-synthetic",
           "request": {"files": 1, "file_bytes": 2, "body_bytes": 10}, "timings": {"read_s": 0.0, "decode_s": 0.0, "operate_s": 0.01},
           "operation": op if op is not None else _catalog_operation()}
    return lambda r: httpx.Response(200, json=doc, headers={"X-VanHaus-Execution-Id": header} if header else {})


def _assessment_op(status="SUCCEEDED") -> dict:
    return {"operation_version": "assessment-operation/v1", "mode": "BASELINE_PARITY", "path": "AD_HOC",
            "execution": {"status": status, "stage": "JUDGMENT", "error_code": None if status == "SUCCEEDED" else "INVALID_REQUEST", "error_detail": None},
            "assessment": None, "judgment_invoked": False, "judgment": None}


def _service_error(status, code, **headers):
    return lambda r: httpx.Response(status, json={"contract": "service-error/v1", "execution_id": EID, "error": {"code": code, "reason": None}},
                                    headers={"X-VanHaus-Execution-Id": EID, **headers})


# ─────────────────────────── fachadas y endpoints ───────────────────────────
def test_assessment_facade_is_compatible_and_uses_the_shared_transport():
    c, seen = _client(lambda r: httpx.Response(200, json={"contract": "assessment-response/v1", "execution_id": EID, "operation": _assessment_op()},
                                               headers={"X-VanHaus-Execution-Id": EID}))
    resp = c.assess(b'{"contract":"assessment-request/v1"}')
    assert resp.status == 200 and resp.execution_id == EID and resp.body["operation"]["operation_version"] == "assessment-operation/v1"
    (req,) = seen
    assert str(req.url) == "https://engine.vanhaus.co/api/v1/assessment" and req.method == "POST"
    assert req.headers["authorization"] == "Basic " + base64.b64encode(f"danwor-hub-test:{VH_SECRET}".encode()).decode()
    assert req.headers["content-type"] == "application/json"
    assert vh.ENDPOINT == vh.ASSESSMENT_ENDPOINT                                   # constante API-3.1 preservada


def test_catalog_facade_posts_a_valid_request_and_validates_the_response_contract():
    c, seen = _client(_catalog_ok())
    resp = c.build_catalog(_catalog_request())
    assert str(seen[0].url) == "https://engine.vanhaus.co/api/v1/catalog" and len(seen) == 1
    op = resp.body["operation"]
    assert resp.execution_id == EID and op["catalog"]["contract"] == "catalog-build/v2"
    assert vh.operation_outcome(op) == {"status": "SUCCEEDED", "stage": "BUILD", "error_code": None}


@pytest.mark.parametrize("endpoint,contract", [("/api/v1/other", "catalog-response/v1"), ("/api/v1/catalog", "assessment-response/v1"),
                                               ("https://evil.example.com/api/v1/catalog", "catalog-response/v1"), ("//evil.example.com/x", "catalog-response/v1"),
                                               ("/api/v1/assessment/../catalog", "catalog-response/v1")])
def test_only_admitted_endpoint_contract_pairs_are_reachable(endpoint, contract):
    c, seen = _client(lambda r: pytest.fail("no debe abrir conexión"))
    with pytest.raises(vh.VanHausError) as e:
        c.post(endpoint, b"{}", contract)
    assert (e.value.code, e.value.reason, seen) == (vh.CONFIG_INVALID, vh.ENDPOINT_NOT_ALLOWED, [])


@pytest.mark.parametrize("mutate,reason", [
    (lambda d: d.update(contract="assessment-request/v1"), "CONTRACT_UNSUPPORTED"),
    (lambda d: d.update(extra=1), "REQUEST_SCHEMA"),
    (lambda d: d.pop("pool"), "REQUEST_SCHEMA"),
    (lambda d: d["pool"].update(client="x"), "POOL_SCHEMA"),
    (lambda d: d["pool"]["files"].append({"path": "a"}), "FILE_SCHEMA"),
    (lambda d: d["context"].update(profiles={}), "CONTEXT_SCHEMA"),
    (lambda d: d["context"].update(retired=[]), "CONTEXT_RETIRED_TYPE"),
    (lambda d: d["context"].update(only_clients="Cliente_Sint"), "CONTEXT_ONLY_CLIENTS_TYPE"),
    (lambda d: d.update(client_ref="no válido!"), "CLIENT_REF_FORMAT"),
])
def test_catalog_request_shape_is_checked_before_sending(mutate, reason):
    doc = json.loads(_catalog_request())
    mutate(doc)
    c, seen = _client(lambda r: pytest.fail("no debe enviar"))
    with pytest.raises(vh.VanHausError) as e:
        c.build_catalog(json.dumps(doc).encode())
    assert (e.value.code, e.value.reason, seen) == (vh.REQUEST_INVALID, reason, [])


def test_catalog_request_not_json_is_rejected_before_sending():
    c, seen = _client(lambda r: pytest.fail("no debe enviar"))
    with pytest.raises(vh.VanHausError) as e:
        c.build_catalog(b"no json")
    assert e.value.code == vh.REQUEST_INVALID and seen == []


def test_context_null_and_minimal_request_are_valid():
    for body in (_catalog_request(context=None), json.dumps({"contract": "catalog-request/v1", "pool": {"files": []}}).encode()):
        c, seen = _client(_catalog_ok())
        c.build_catalog(body)
        assert len(seen) == 1


# ─────────────────────────── respuestas inválidas / contratos inesperados ───────────────────────────
@pytest.mark.parametrize("handler,reason", [
    (_catalog_ok(contract="assessment-response/v1"), vh.CONTRACT_MISMATCH),
    (_catalog_ok(op={**_catalog_operation(), "operation_version": "catalog-operation/v0"}), vh.OPERATION_CONTRACT_MISMATCH),
    (_catalog_ok(op=_catalog_operation(catalog_contract="catalog-build/v1")), vh.OPERATION_CONTRACT_MISMATCH),
    (_catalog_ok(op={k: v for k, v in _catalog_operation().items() if k != "admissibility"}), vh.OPERATION_CONTRACT_MISMATCH),
    (_catalog_ok(op={**_catalog_operation(), "execution": {"status": "DONE"}}), vh.EXECUTION_STATUS_INVALID),
    (lambda r: httpx.Response(200, json={"contract": "catalog-response/v1", "operation": None}), vh.OPERATION_MISSING),
    (_catalog_ok(header=EID, body_id="f" * 32), vh.EXECUTION_ID_MISMATCH),
    (lambda r: httpx.Response(200, content=b"<html>ok</html>"), vh.NOT_JSON),
    (lambda r: httpx.Response(200, content=b""), vh.NOT_JSON),
    (lambda r: httpx.Response(200, json=[1, 2]), vh.CONTRACT_MISMATCH),
])
def test_invalid_catalog_responses_are_response_invalid_with_stable_reason(handler, reason):
    c, seen = _client(handler)
    with pytest.raises(vh.VanHausError) as e:
        c.build_catalog(_catalog_request())
    assert (e.value.code, e.value.http_status, e.value.reason, len(seen)) == (vh.RESPONSE_INVALID, 200, reason, 1)


def test_assessment_response_with_foreign_operation_contract_is_invalid():
    op = {**_assessment_op(), "operation_version": "catalog-operation/v1"}
    c, _ = _client(lambda r: httpx.Response(200, json={"contract": "assessment-response/v1", "operation": op}))
    with pytest.raises(vh.VanHausError) as e:
        c.assess(b"{}")
    assert (e.value.code, e.value.reason) == (vh.RESPONSE_INVALID, vh.OPERATION_CONTRACT_MISMATCH)


# ─────────────────────────── resultados estructurados del motor ───────────────────────────
@pytest.mark.parametrize("status,adm,with_catalog", [("REJECTED", "REJECTED", True), ("FAILED", "ADMITTED", False)])
def test_structured_rejected_and_failed_are_results_not_transport_errors(status, adm, with_catalog):
    c, _ = _client(_catalog_ok(op=_catalog_operation(status=status, admissibility=adm, with_catalog=with_catalog)))
    resp = c.build_catalog(_catalog_request())
    assert vh.operation_outcome(resp.body["operation"])["status"] == status
    c, _ = _client(lambda r: httpx.Response(200, json={"contract": "assessment-response/v1", "operation": _assessment_op(status)}))
    assert vh.operation_outcome(c.assess(b"{}").body["operation"])["status"] == status


# ─────────────────────────── taxonomía API-D09 del consumidor ───────────────────────────
@pytest.mark.parametrize("facade", ["assess", "build_catalog"])
def test_valid_503_engine_busy_is_engine_busy(facade):
    c, seen = _client(_service_error(503, "ENGINE_BUSY", **{"Retry-After": "5"}))
    with pytest.raises(vh.VanHausError) as e:
        getattr(c, facade)(_catalog_request())
    err = e.value
    assert (err.code, err.http_status, err.service_code, err.body_shape, err.retry_after_present, len(seen)) == \
           (vh.ENGINE_BUSY, 503, "ENGINE_BUSY", vh.BODY_SERVICE_ERROR, True, 1)
    assert err.execution_id == EID


@pytest.mark.parametrize("handler,shape,service_code", [
    (lambda r: httpx.Response(504, content=b"<html>Gateway Timeout</html>", headers={"Retry-After": "5"}), "non_json", None),
    (lambda r: httpx.Response(504, content=b"", headers={"Retry-After": "5"}), "empty", None),
    (lambda r: httpx.Response(504, json={"message": "upstream"}, headers={"Retry-After": "5"}), "json_other", None),
    # un 504 que trajera un service-error válido conserva su código, pero NO se convierte en ocupación
    (_service_error(504, "ENGINE_BUSY", **{"Retry-After": "5"}), "service_error", "ENGINE_BUSY"),
])
def test_504_with_retry_after_is_never_engine_busy(handler, shape, service_code):
    for facade in ("assess", "build_catalog"):
        c, seen = _client(handler)
        with pytest.raises(vh.VanHausError) as e:
            getattr(c, facade)(_catalog_request())
        err = e.value
        assert (err.code, err.http_status, err.body_shape, err.retry_after_present, err.service_code, len(seen)) == \
               (vh.HTTP_ERROR, 504, shape, True, service_code, 1)


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(503, content=b"Service Unavailable"),
    lambda r: httpx.Response(503, json={"error": {"code": "ENGINE_BUSY"}}),                       # sin contrato service-error/v1
    lambda r: httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "SERVICE_NOT_CONFIGURED"}}),
])
def test_503_without_a_valid_engine_busy_contract_is_http_error(handler):
    c, _ = _client(handler)
    with pytest.raises(vh.VanHausError) as e:
        c.build_catalog(_catalog_request())
    assert (e.value.code, e.value.http_status) == (vh.HTTP_ERROR, 503)


def test_unauthorized_preserves_status_and_service_code():
    c, _ = _client(_service_error(401, "UNAUTHORIZED", **{"WWW-Authenticate": 'Basic realm="vanhaus-engine"'}))
    with pytest.raises(vh.VanHausError) as e:
        c.build_catalog(_catalog_request())
    assert (e.value.code, e.value.http_status, e.value.service_code) == (vh.UNAUTHORIZED, 401, "UNAUTHORIZED")


def _raise(exc_factory):
    def h(r):
        raise exc_factory(r)
    return h


def _tls_error(r):
    try:
        raise ssl.SSLError("certificate verify failed")
    except ssl.SSLError as cause:
        err = httpx.ConnectError("tls", request=r)
        err.__cause__ = cause
        return err


@pytest.mark.parametrize("handler,code", [
    (_raise(lambda r: httpx.ConnectTimeout("t", request=r)), vh.TIMEOUT_ERROR),
    (_raise(lambda r: httpx.ReadTimeout("t", request=r)), vh.TIMEOUT_ERROR),
    (_raise(lambda r: httpx.WriteTimeout("t", request=r)), vh.TIMEOUT_ERROR),
    (_raise(_tls_error), vh.TLS_ERROR),
    (_raise(lambda r: httpx.ConnectError("refused", request=r)), vh.TRANSPORT_ERROR),
    (_raise(lambda r: httpx.RemoteProtocolError("closed", request=r)), vh.TRANSPORT_ERROR),
    (lambda r: httpx.Response(307, headers={"Location": "https://engine.vanhaus.co/other"}), vh.REDIRECT_REFUSED),
])
def test_transport_failures_are_classified_once_without_retries(handler, code):
    for facade in ("assess", "build_catalog"):
        c, seen = _client(handler)
        with pytest.raises(vh.VanHausError) as e:
            getattr(c, facade)(_catalog_request())
        assert e.value.code == code and len(seen) == 1                                      # una sola solicitud: sin reintentos


def test_error_record_metadata_is_non_sensitive():
    c, _ = _client(lambda r: httpx.Response(504, content=b"<html>secret-ish page " + VH_SECRET.encode() + b"</html>", headers={"Retry-After": "5"}))
    with pytest.raises(vh.VanHausError) as e:
        c.build_catalog(_catalog_request())
    rec = e.value.as_record()
    assert set(rec) == TL.ERROR_KEYS and VH_SECRET not in json.dumps(rec) and "html" not in json.dumps(rec)
    assert VH_SECRET not in str(e.value) and VH_SECRET not in repr(SETTINGS)


# ─────────────────────────── configuración por capacidad ───────────────────────────
def _cfg(monkeypatch, *, mode="", paths="", catalog=""):
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_MODE", mode)
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_PATHS", paths)
    monkeypatch.setattr(config, "VANHAUS_CATALOG_MODE", catalog)


def test_local_is_the_default_for_every_capability(monkeypatch):
    _cfg(monkeypatch)
    d = AD.describe()
    assert (d["assessment"]["effective"], d["catalog"]["effective"]) == ("LOCAL", "LOCAL")
    assert d["assessment"]["paths"] == ["AD_HOC"] and d["hooks"] == {"assessment_ad_hoc": True, "assessment_governed": False, "catalog": False}
    assert not AD.assessment_path_shadow("AD_HOC")


def test_capabilities_are_independent(monkeypatch):
    _cfg(monkeypatch, mode="SHADOW", catalog="")
    assert AD.assessment_mode().effective == "SHADOW" and AD.catalog_mode().effective == "LOCAL"
    _cfg(monkeypatch, mode="", catalog="SHADOW")
    assert AD.assessment_mode().effective == "LOCAL" and AD.catalog_mode().effective == "SHADOW"


@pytest.mark.parametrize("variable,setter", [("VANHAUS_ASSESSMENT_MODE", lambda m: dict(mode=m)), ("VANHAUS_CATALOG_MODE", lambda m: dict(catalog=m))])
@pytest.mark.parametrize("value,problem", [("REMOTE", "REMOTE_NOT_AUTHORIZED"), ("SHADOWX", "MODE_INVALID"), ("ON", "MODE_INVALID")])
def test_remote_or_invalid_mode_is_local_with_a_single_warning(monkeypatch, caplog, variable, setter, value, problem):
    _cfg(monkeypatch, **setter(value))
    caplog.set_level(logging.WARNING, logger="webapp.services.vanhaus_adoption")
    for _ in range(5):
        m = AD.assessment_mode() if variable == "VANHAUS_ASSESSMENT_MODE" else AD.catalog_mode()
        assert (m.effective, m.problem) == ("LOCAL", problem)
    warnings = [r for r in caplog.records if variable in r.getMessage()]
    assert len(warnings) == 1 and value in warnings[0].getMessage()


@pytest.mark.parametrize("paths,ad_hoc,governed", [("", True, False), ("AD_HOC", True, False), ("GOVERNED", False, True), ("ad_hoc; governed", True, True)])
def test_assessment_paths(monkeypatch, paths, ad_hoc, governed):
    _cfg(monkeypatch, mode="SHADOW", paths=paths)
    assert (AD.assessment_path_shadow("AD_HOC"), AD.assessment_path_shadow("GOVERNED")) == (ad_hoc, governed)


def test_invalid_paths_keep_assessment_local_with_a_single_warning(monkeypatch, caplog):
    _cfg(monkeypatch, mode="SHADOW", paths="AD_HOC,EVERYTHING")
    caplog.set_level(logging.WARNING, logger="webapp.services.vanhaus_adoption")
    for _ in range(3):
        m = AD.assessment_mode()
        assert (m.effective, m.problem) == ("LOCAL", "PATHS_INVALID") and not AD.assessment_path_shadow("AD_HOC")
    assert len([r for r in caplog.records if "VANHAUS_ASSESSMENT_PATHS" in r.getMessage()]) == 1


def test_describe_has_no_destination_credentials_or_client_names(monkeypatch):
    _cfg(monkeypatch, mode="SHADOW", catalog="REMOTE")
    monkeypatch.setattr(config, "VANHAUS_SHADOW_CLIENTS", "Acme;ClienteSecreto")
    monkeypatch.setattr(config, "VANHAUS_CLIENT_SECRET", VH_SECRET)
    text = json.dumps(AD.describe())
    for forbidden in (VH_SECRET, "Acme", "ClienteSecreto", "engine.vanhaus.co"):
        assert forbidden not in text
    assert AD.describe()["technical_selection_size"] == 2


# ─────────────────────────── AD_HOC end to end: sin tráfico fuera de SHADOW AD_HOC ───────────────────────────
@pytest.mark.parametrize("mode,paths,catalog", [("SHADOW", "GOVERNED", ""), ("SHADOW", "BOGUS", ""), ("REMOTE", "", ""), ("", "", "SHADOW"),
                                               ("LOCAL", "AD_HOC", "SHADOW")])
def test_no_remote_traffic_unless_ad_hoc_shadow_is_effective(monkeypatch, shadow_env, mode, paths, catalog):
    _cfg(monkeypatch, mode=mode, paths=paths, catalog=catalog)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and seen == [] and _records() == []


def test_ad_hoc_504_with_retry_after_is_an_integration_failure_and_local_is_intact(monkeypatch, shadow_env):
    _cfg(monkeypatch, mode="SHADOW")
    seen = _transport(monkeypatch, lambda r: httpx.Response(504, content=b"<html>Gateway Timeout</html>", headers={"Retry-After": "5"}))
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and len(seen) == 1
    (rec,) = _records()
    assert (rec["comparison"], rec["error_code"]) == (SH.INTEGRATION_FAILURE, "HTTP_ERROR:504")
    assert rec["contract"] == TL.RECORD_V1 and set(rec) == TL.V1_KEYS                      # esquema AD_HOC congelado


def test_ad_hoc_explicit_paths_ad_hoc_matches_like_the_default(monkeypatch, shadow_env):
    _cfg(monkeypatch, mode="SHADOW", paths="AD_HOC,GOVERNED")
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    assert svc.run(_vals(), SECRET).state == "SUCCESS"
    (rec,) = _records()
    assert rec["comparison"] == SH.MATCH and rec["path"] == "AD_HOC"


# ─────────────────────────── telemetría ───────────────────────────
def test_v2_records_are_per_capability_and_sanitized(monkeypatch, tmp_path):
    from webapp.services import assessment_service as asvc
    monkeypatch.setattr(asvc, "cache_dir", lambda: tmp_path)
    err = vh.VanHausError(vh.HTTP_ERROR, http_status=504, reason=None, body_shape="non_json", retry_after_present=True)
    rec = {"ts": "t", "case": {"client_dir": "Cliente_Sint"}, "path": None, "execution_id": EID, "client_ref": "op-1", "comparison": "INTEGRATION_FAILURE",
           "error_code": "HTTP_ERROR:504", "error": {**err.as_record(), "body": "<html>", "authorization": "Basic x"},
           "pool": {"files": [{"content_b64": "AAAA"}]}, "authorization": "Basic x", "curation": {"a": {"notas_senior": "x"}}, "response": {"operation": {}},
           "diff_paths": ["catalog/groups/0/flows:changed", {"value": "x"}]}
    TL.write("catalog", None, rec)
    TL.write("assessment", "GOVERNED", rec)
    for name in ("catalog.jsonl", "governed.jsonl"):
        (line,) = (tmp_path / "vanhaus_shadow" / name).read_text(encoding="utf-8").splitlines()
        doc = json.loads(line)
        assert doc["contract"] == TL.RECORD_V2 and doc["capability"] in ("catalog", "assessment") and doc["client_ref"] == "op-1"
        assert set(doc) <= TL.V2_KEYS and set(doc["error"]) == TL.ERROR_KEYS and doc["diff_paths"] == ["catalog/groups/0/flows:changed"]
        for forbidden in ("content_b64", "authorization", "notas_senior", "<html>", "Basic x"):
            assert forbidden not in line
    assert not (tmp_path / "vanhaus_shadow" / "ad_hoc.jsonl").exists()


def test_telemetry_failures_never_raise(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    TL.write("catalog_unknown", None, {"x": 1})                                                    # capacidad desconocida: se omite
    from webapp.services import assessment_service as asvc
    monkeypatch.setattr(asvc, "cache_dir", lambda: (_ for _ in ()).throw(PermissionError("disco")))
    TL.write("catalog", None, {"x": 1})
    assert caplog.text.count("vanhaus_shadow registro omitido") == 2
