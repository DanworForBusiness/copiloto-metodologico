"""HCA-1 / CIS-01 — Infraestructura compartida del consumidor VanHaus: cliente (fachadas Assessment / Catalog), taxonomía API-D09 del consumidor,
resolución del ejecutor (CIS-01 A/B), validación temprana (CIS-01 D) y telemetría. Solo transporte SIMULADO (``httpx.MockTransport``) y datos sintéticos: sin red, sin engine.vanhaus.co, sin credenciales reales.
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
from tests.webapp.test_datasphere_assessment import SECRET
from tests.webapp.vanhaus_fixtures import (VH_SECRET, VH_URL, _ok, _remote_operation, _transport, _vals, caps_doc, clear_integration,  # noqa: F401
                                           fake_export, remote_env, set_integration, transport_for)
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


# ─────────────────────────── resolución del ejecutor (CIS-01 A/B) ───────────────────────────
INTEGRATION = ("VANHAUS_API_BASE_URL", "VANHAUS_CLIENT_ID", "VANHAUS_CLIENT_SECRET")
TRANSITION = {"VANHAUS_ASSESSMENT_MODE": "SHADOW", "VANHAUS_ASSESSMENT_PATHS": "GOVERNED", "VANHAUS_CATALOG_MODE": "LOCAL",
              "VANHAUS_REMOTE_CLIENTS": "OtroCliente", "VANHAUS_REMOTE_FALLBACK": "LOCAL", "VANHAUS_SHADOW_CLIENTS": "Acme",
              "VANHAUS_TRANSPORT_ENCODING": "br"}


def test_only_the_three_integration_variables_exist_in_configuration():
    assert all(hasattr(config, n) for n in INTEGRATION)
    assert all(not hasattr(config, n) for n in TRANSITION) and set(AD.OBSOLETE_VARIABLES) == set(TRANSITION)


def test_without_integration_every_capability_is_local(monkeypatch):
    clear_integration(monkeypatch)
    ex = AD.resolve()
    assert (ex.kind, ex.problem, ex.error_code) == (AD.LOCAL, None, None) and ex.local and not ex.remote
    assert AD.describe() == {"executor": "LOCAL", "problem": None, "capabilities": [], "obsolete_variables_present": []}


def test_complete_configuration_is_remote_for_every_capability(monkeypatch):
    set_integration(monkeypatch)
    ex = AD.resolve()
    assert ex.remote and ex.error_code is None
    assert AD.describe()["capabilities"] == ["assessment:AD_HOC", "assessment:GOVERNED", "catalog"]


@pytest.mark.parametrize("present", [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0), (1, 0, 1), (0, 1, 1)])
def test_partial_configuration_is_invalid_with_a_single_error_log(monkeypatch, caplog, present):
    url, cid, secret = (v if on else "" for v, on in zip((VH_URL, "danwor-hub-test", VH_SECRET), present))
    set_integration(monkeypatch, url, cid, secret)
    caplog.set_level(logging.INFO, logger="webapp.services.vanhaus_adoption")
    for _ in range(4):
        ex = AD.resolve()
        assert (ex.kind, ex.error_code) == (AD.INVALID, "CONFIG_INVALID:CONFIG_INCOMPLETE")
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and VH_SECRET not in caplog.text


@pytest.mark.parametrize("url,cid,problem", [("https://evil.example.com", "danwor-hub-test", "DESTINATION_NOT_AUTHORIZED"),
                                             ("http://engine.vanhaus.co", "danwor-hub-test", "DESTINATION_NOT_AUTHORIZED"),
                                             (VH_URL, "a:b", "CREDENTIALS_NOT_REPRESENTABLE")])
def test_invalid_configuration_is_an_explicit_error_never_local_or_remote(monkeypatch, url, cid, problem):
    set_integration(monkeypatch, url, cid, VH_SECRET)
    ex = AD.resolve()
    assert (ex.kind, ex.problem, ex.error_code) == (AD.INVALID, problem, f"CONFIG_INVALID:{problem}")
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    with pytest.raises(AD.PreflightError) as e:
        AD.preflight()
    assert e.value.code == f"CONFIG_INVALID:{problem}" and not seen and not seen.caps


@pytest.mark.parametrize("integration", [False, True])
def test_transition_variables_never_condition_resolution_and_are_reported_once(monkeypatch, caplog, integration):
    (set_integration if integration else clear_integration)(monkeypatch)
    expected = AD.resolve().kind
    for name, value in TRANSITION.items():
        monkeypatch.setenv(name, value)
    caplog.set_level(logging.INFO, logger="webapp.services.vanhaus_adoption")
    for _ in range(3):
        assert AD.resolve().kind == expected
    infos = [r for r in caplog.records if "ignoradas" in r.getMessage()]
    assert len(infos) == 1 and infos[0].levelno == logging.INFO and all(n in infos[0].getMessage() for n in TRANSITION)
    assert sorted(AD.describe()["obsolete_variables_present"]) == sorted(TRANSITION)
    assert all(v not in infos[0].getMessage() for v in ("OtroCliente", "Acme"))                 # nombres, nunca valores


def test_operation_scope_pins_the_executor_for_the_whole_operation(monkeypatch):
    set_integration(monkeypatch)
    with AD.operation_scope() as outer:
        clear_integration(monkeypatch)                                                          # cambio de configuración a mitad de camino
        assert AD.resolve().remote
        with AD.operation_scope() as inner:
            assert inner is outer and AD.resolve().remote
    assert AD.resolve().local


def test_describe_has_no_destination_credentials_or_client_names(monkeypatch):
    set_integration(monkeypatch)
    monkeypatch.setenv("VANHAUS_SHADOW_CLIENTS", "Acme;ClienteSecreto")
    text = json.dumps(AD.describe())
    for forbidden in (VH_SECRET, "Acme", "ClienteSecreto", "engine.vanhaus.co", "danwor-hub-test"):
        assert forbidden not in text


# ─────────────────────────── validación temprana y negociación (CIS-01 C/D) ───────────────────────────
def test_preflight_is_a_no_op_for_local(monkeypatch):
    clear_integration(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    assert AD.preflight().local and not seen and not seen.caps


def test_preflight_negotiates_once_and_the_operation_reuses_the_plan(monkeypatch):
    set_integration(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin operación"), caps=caps_doc(max_body=1000, max_decoded=5000))
    with AD.operation_scope():
        assert AD.preflight().remote
        plan = AD.transport_plan()
        assert AD.transport_plan() is plan and len(seen.caps) == 1
        assert (plan.encoding, plan.max_wire_bytes, plan.max_decoded_bytes) == ("gzip", 1000, 5000)       # límites ANUNCIADOS, sin techos propios
    AD.transport_plan()
    assert len(seen.caps) == 2                                                                  # fuera del ámbito no hay plan heredado


@pytest.mark.parametrize("caps,code", [
    (httpx.Response(401, json={"contract": "service-error/v1", "error": {"code": "UNAUTHORIZED"}}), "CAPABILITIES:UNAUTHORIZED:401"),
    (httpx.Response(503, text="down"), "CAPABILITIES:HTTP_ERROR:503"),
    (httpx.Response(200, json={"contract": "otro"}), "CAPABILITIES:RESPONSE_INVALID:200"),
])
def test_preflight_failures_are_explicit_and_stable(monkeypatch, caps, code):
    set_integration(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin operación"), caps=caps)
    with pytest.raises(AD.PreflightError) as e:
        AD.preflight()
    assert e.value.code == code and len(seen.caps) == 1 and VH_SECRET not in json.dumps(e.value.error or {})


def test_absent_capabilities_endpoint_is_identity_without_local_limits(monkeypatch):
    set_integration(monkeypatch)
    _transport(monkeypatch, lambda r: pytest.fail("sin operación"), caps=httpx.Response(404, json={"detail": "Not Found"}))
    assert AD.transport_plan() == vh.ABSENT_PLAN


# ─────────────────────────── AD_HOC end to end: validación ANTES de la extracción SAP ───────────────────────────
def test_adhoc_without_integration_has_no_remote_traffic(monkeypatch, remote_env):
    clear_integration(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and not seen and not seen.caps and remote_env["exports"] == 1


@pytest.mark.parametrize("setup,caps,code", [
    (lambda mp: set_integration(mp, cid=""), None, "REMOTE_CONFIG_INVALID:CONFIG_INCOMPLETE"),
    (lambda mp: set_integration(mp, url="https://evil.example.com"), None, "REMOTE_CONFIG_INVALID:DESTINATION_NOT_AUTHORIZED"),
    (set_integration, httpx.Response(401, json={"contract": "service-error/v1", "error": {"code": "UNAUTHORIZED"}}),
     "REMOTE_CAPABILITIES:UNAUTHORIZED:401"),
    (set_integration, httpx.Response(503, text="down"), "REMOTE_CAPABILITIES:HTTP_ERROR:503"),
])
def test_adhoc_fails_before_the_sap_extraction_when_the_executor_cannot_run(monkeypatch, remote_env, setup, caps, code):
    setup(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin operación"), caps=caps)
    out = svc.run(_vals(), SECRET)
    assert out.state == "FAILED" and out.error_code == code and not out.result_id
    assert remote_env["exports"] == 0 and not seen                                               # ninguna extracción costosa, ninguna operación
    assert VH_SECRET not in " ".join(out.trace)


def test_adhoc_504_during_the_operation_is_a_failure_without_local_fallback(monkeypatch, remote_env):
    set_integration(monkeypatch)
    seen = _transport(monkeypatch, lambda r: httpx.Response(504, content=b"<html>Gateway Timeout</html>", headers={"Retry-After": "5"}))
    out = svc.run(_vals(), SECRET)
    assert out.state == "FAILED" and out.error_code.startswith("REMOTE_") and "504" in out.error_code and len(seen) == 1
    assert remote_env["exports"] == 1 and len(seen.caps) == 1 and not out.result_id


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
