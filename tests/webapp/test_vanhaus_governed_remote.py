"""HCA-4/6 / CIS-01 — REMOTE del Assessment GOVERNED: VanHaus como ejecutor metodológico (configuración completa = REMOTE para todo cliente gobernado). Evidencia SINTÉTICA y transporte SIMULADO (sin red).

El "remoto" simulado es el de HCA-3.1 (``_remote_operation``: misma composición GOVERNED de VanHaus con el mismo motor sobre los archivos del cuerpo).
En el camino REMOTE satisfactorio el motor LOCAL del Hub NO puede ejecutarse: ``_engine_assess``, ``_structural_for`` y ``_derive_judgment`` fallan si se invocan.
"""
from __future__ import annotations

import hashlib
import json
import logging

import httpx
import pytest

import config
from tests.webapp.test_assessment_service import ACME, entry
from tests.webapp.vanhaus_governed_fixtures import (V4, V7, _cfg, _envelope_core, _ok, _records, _remote_operation, _ruleset, _transport,  # noqa: F401
                                                     env)
from tests.webapp.vanhaus_fixtures import caps_doc, set_integration
from webapp.services import assessment_remote as RM
from webapp.services import assessment_service as svc
from webapp.services import judgment_decisions as jd
from webapp.services import vanhaus_adoption as AD
from webapp.services import vanhaus_client as vh


@pytest.fixture(autouse=True)
def _fresh_warnings():
    AD.reset_warnings()
    yield
    AD.reset_warnings()


def _remote_cfg(monkeypatch):
    _cfg(monkeypatch, remote=True)


def _forbid_local_engine(monkeypatch):
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"motor LOCAL invocado en REMOTE: {name}")
        return f
    for name in ("_engine_assess", "_structural_for", "_derive_judgment"):
        monkeypatch.setattr(svc, name, boom(name))
    return calls


def _path(st_or_entry):
    return svc.governed_path("Acme", "4AM_ACME")


def _local_reference(monkeypatch):
    _cfg(monkeypatch, remote=False)
    e = entry("Acme", ACME)
    st = svc.generate(e)
    assert st.state == svc.CURRENT
    return e, st


# ─────────────────────────── habilitación (CIS-01) ───────────────────────────
def test_without_integration_generate_is_local_without_traffic(env, monkeypatch):
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and not seen and not seen.caps and "execution_provenance" not in svc._load_envelope("Acme", st.terminal_am)


def test_remote_applies_to_every_governed_client_and_ignores_transition_variables(env, monkeypatch):
    _remote_cfg(monkeypatch)
    for name, value in (("VANHAUS_ASSESSMENT_MODE", "LOCAL"), ("VANHAUS_ASSESSMENT_PATHS", "AD_HOC"), ("VANHAUS_REMOTE_CLIENTS", "OtroCliente"),
                        ("VANHAUS_SHADOW_CLIENTS", "Acme"), ("VANHAUS_REMOTE_FALLBACK", "LOCAL"), ("VANHAUS_TRANSPORT_ENCODING", "bogus")):
        monkeypatch.setenv(name, value)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    _forbid_local_engine(monkeypatch)
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and len(seen) == 1 and not seen.caps
    assert svc._load_envelope("Acme", st.terminal_am)["execution_provenance"]["executor"] == "VANHAUS_REMOTE"


KEY = "vhk_SYNTHETIC0000000000000000secret"


@pytest.mark.parametrize("url,key,why", [("https://engine.vanhaus.co", "", "CONFIG_INCOMPLETE"), ("", KEY, "CONFIG_INCOMPLETE"),
                                         ("https://evil.example.com", KEY, "DESTINATION_NOT_AUTHORIZED"),
                                         ("https://engine.vanhaus.co", "id:secret", "CREDENTIALS_NOT_REPRESENTABLE"),   # Basic: nunca aceptado
                                         ("https://engine.vanhaus.co", "vhn_" + "x" * 30, "CREDENTIALS_NOT_REPRESENTABLE")])
def test_partial_or_invalid_configuration_is_an_explicit_error_that_keeps_the_current_result(env, monkeypatch, url, key, why):
    e, ref = _local_reference(monkeypatch)
    before = _path(e).read_bytes()
    set_integration(monkeypatch, url, key)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(e, force=True)
    assert st.error_code == f"REMOTE_CONFIG_INVALID:{why}" and not seen and not seen.caps and calls == []      # ni REMOTE ni LOCAL implícito
    assert st.state == ref.state and st.judgment == ref.judgment and _path(e).read_bytes() == before


@pytest.mark.parametrize("refusal,code", [((403, "NO_ENTITLEMENT"), "GOVERNED_REFUSED:NO_ENTITLEMENT"),
                                          ((403, "SCOPE_DENIED"), "GOVERNED_REFUSED:SCOPE_DENIED"),
                                          ((409, "ENTITLEMENT_BUSY"), "GOVERNED_REFUSED:ENTITLEMENT_BUSY"),
                                          ((401, "UNAUTHORIZED"), "UNAUTHORIZED:401")])
def test_a_refused_authorization_is_an_explicit_error_without_execution_or_consumption(env, monkeypatch, refusal, code):
    # Créditos, alcance y credencial los decide el Control Plane al autorizar: un rechazo no ejecuta, no consume y conserva el resultado vigente.
    e, ref = _local_reference(monkeypatch)
    before = _path(e).read_bytes()
    _remote_cfg(monkeypatch)
    status, gov = refusal
    seen = _transport(monkeypatch, lambda r: pytest.fail("no se ejecuta"),
                      governed=lambda kind, r: httpx.Response(status, json={"contract": "service-error/v1", "error": {"code": gov}}) if kind == "post" else None)
    calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(e, force=True)
    assert st.error_code == f"REMOTE_{code}" and not seen and not seen.caps and calls == [] and seen.events("consumed") == []
    assert st.judgment == ref.judgment and _path(e).read_bytes() == before
    assert "VanHaus" not in (st.reason or "") and vh.GovernedLedger.for_config().pending() == []
    if code.startswith("GOVERNED_REFUSED"):
        assert "No se consumieron créditos" in st.reason


# ─────────────────────────── camino satisfactorio ───────────────────────────
@pytest.mark.parametrize("rs", [V4, V7])
def test_remote_is_the_executor_and_the_local_engine_never_runs(env, monkeypatch, rs):
    _ruleset(monkeypatch, rs)
    e, ref = _local_reference(monkeypatch)
    ref_core = _envelope_core(ref)
    _remote_cfg(monkeypatch)
    bodies = []
    seen = _transport(monkeypatch, lambda r: bodies.append(r.content) or _ok(_remote_operation(r.content)))
    local_calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(e, force=True)
    assert st.state == svc.CURRENT and len(seen) == 1 and local_calls == []
    assert _envelope_core(st) == ref_core                                           # mismo resultado metodológico que LOCAL (paridad acreditada)
    env_doc = svc._load_envelope("Acme", st.terminal_am)
    prov = env_doc["execution_provenance"]
    req = json.loads(bodies[0])
    assert prov["executor"] == "VANHAUS_REMOTE" and prov["execution_id"] == "exec-gov-1" and prov["ruleset"] == rs == st.judgment["ruleset_version"]
    assert prov["request_digest"] == hashlib.sha256(bodies[0]).hexdigest() and prov["pool_signature"] == env_doc["input_pool_signature"]
    assert prov["client_ref"] == req["client_ref"] and req["ratified_contracts"] == [] and req["path"] == "GOVERNED"
    [rec] = _records()
    assert rec["executor"] == "VANHAUS_REMOTE" and rec["error_code"] is None and rec["execution_id"] == "exec-gov-1"
    assert rec["signatures"]["output_signature"] == st.judgment["output_signature"]


def test_a_retry_after_an_uncertain_result_resumes_the_same_execution_without_consuming_again(env, monkeypatch):
    # Recorrido REAL del Hub: se pierde la lectura de estado y se vuelve a pedir el Assessment ⇒ mismo cuerpo, misma identidad, un solo consumo.
    e, _ref = _local_reference(monkeypatch)
    _remote_cfg(monkeypatch)
    lost = ["status"]

    def governed(kind, request):
        if lost and kind == lost[0]:
            lost.pop()
            raise httpx.ReadTimeout("lectura perdida", request=request)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)), governed=governed)
    assert svc.generate(e, force=True).error_code and len(vh.GovernedLedger.for_config().pending()) == 1
    st = svc.generate(e, force=True)
    assert st.state == svc.CURRENT and not st.error_code
    assert len(seen) == 1 and len(seen.events("consumed")) == 1 and vh.GovernedLedger.for_config().pending() == []


def test_first_creation_runs_remote_without_any_local_engine_call(env, monkeypatch):
    _remote_cfg(monkeypatch)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    local_calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and len(seen) == 1 and local_calls == [] and st.judgment["output_signature"]


def test_single_living_version_is_replaced_in_place(env, monkeypatch):
    e, _ref = _local_reference(monkeypatch)
    _remote_cfg(monkeypatch)
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    _forbid_local_engine(monkeypatch)
    svc.generate(e, force=True)
    files = list(_path(e).parent.glob("*.json"))
    assert files == [_path(e)] and json.loads(_path(e).read_text(encoding="utf-8"))["execution_provenance"]["executor"] == "VANHAUS_REMOTE"


# ─────────────────────────── fallos: preservan el resultado vigente, nunca ND ───────────────────────────
def _sig_mutation(op):
    op["assessment"]["meta"]["pool_signature"] = "0" * 64
    op["assessment"]["assessment"]["scope"]["pool_signature"] = "0" * 64


def _ruleset_mutation(op):
    op["judgment"]["judgment"]["ruleset_version"] = "judgment-rules/v1"


def _sidecar_mutation(op):
    sc = op["structural_evidence"]["sidecar"]
    if sc is None:
        op["structural_evidence"]["sidecar"] = {"binding": {"artifact_signature": "0" * 64}}
    else:
        sc.setdefault("binding", {})["artifact_signature"] = "0" * 64


FAILURES = [
    ("engine_busy", lambda r: httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "ENGINE_BUSY"}}, headers={"Retry-After": "5"}),
     "REMOTE_ENGINE_BUSY:503"),
    ("504_retry_after", lambda r: httpx.Response(504, text="gateway timeout", headers={"Retry-After": "5"}), "REMOTE_HTTP_ERROR:504:EXECUTION_PENDING"),
    ("401", lambda r: httpx.Response(401, json={"contract": "service-error/v1", "error": {"code": "UNAUTHORIZED"}}), "REMOTE_UNAUTHORIZED:401"),
    ("timeout", lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t")), "REMOTE_TIMEOUT:EXECUTION_PENDING"),
    ("not_json", lambda r: httpx.Response(200, text="<html>"), "REMOTE_RESPONSE_INVALID:200"),
    ("contract", lambda r: httpx.Response(200, json={"contract": "otro"}), "REMOTE_RESPONSE_INVALID:200"),
    ("failed", lambda r: _ok(_remote_operation(r.content, mutate=lambda op: op.update(
        execution={"status": "FAILED", "stage": "ASSESSMENT", "error_code": "ASSESSMENT_ERROR"}, judgment=None))), "REMOTE_REMOTE_NOT_SUCCEEDED:FAILED"),
    ("rejected", lambda r: _ok(_remote_operation(r.content, mutate=lambda op: op.update(
        execution={"status": "REJECTED", "stage": "REQUEST", "error_code": "INPUT_NOT_ADMITTED_FOR_PATH"}, judgment=None))), "REMOTE_REMOTE_NOT_SUCCEEDED:REJECTED"),
    ("path", lambda r: _ok(_remote_operation(r.content, mutate=lambda op: op.update(path="AD_HOC"))), "REMOTE_RESPONSE_INADMISSIBLE:PATH_OR_MODE"),
    ("evidence_identity", lambda r: _ok(_remote_operation(r.content, mutate=_sig_mutation)), "REMOTE_EVIDENCE_IDENTITY_MISMATCH"),
    ("judgment_ruleset", lambda r: _ok(_remote_operation(r.content, mutate=_ruleset_mutation)), "REMOTE_JUDGMENT_INADMISSIBLE"),
    ("sidecar_binding", lambda r: _ok(_remote_operation(r.content, mutate=_sidecar_mutation)), "REMOTE_SIDECAR_BINDING_MISMATCH"),
    ("profile_invalid", lambda r: _ok(_remote_operation(r.content, mutate=lambda op: op["assessment"]["assessment"].pop("versions"))),
     "REMOTE_PROFILE_INVALID"),
]


@pytest.mark.parametrize("name,handler,code", FAILURES, ids=[f[0] for f in FAILURES])
def test_remote_failures_preserve_the_previous_valid_result_without_retries_and_never_nd(env, monkeypatch, name, handler, code):
    _ruleset(monkeypatch, V7)
    e, ref = _local_reference(monkeypatch)
    before = _path(e).read_bytes()
    _remote_cfg(monkeypatch)
    seen = _transport(monkeypatch, handler)
    local_calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(e, force=True)
    assert len(seen) == 1 and local_calls == []                                                   # una solicitud, sin reintentos, sin LOCAL
    expected = ("al reintentar se retoma la MISMA ejecución" if code.endswith(":EXECUTION_PENDING") else "El motor metodológico no ejecutó")
    assert st.error_code.startswith(code) and expected in (st.reason or "") and "VanHaus" not in (st.reason or "")
    assert st.state == ref.state and st.judgment == ref.judgment                                  # resultado vigente intacto: nunca ND
    assert _path(e).read_bytes() == before                                                        # ningún reemplazo del sobre válido
    [rec] = _records()
    assert rec["executor"] == "VANHAUS_REMOTE" and rec["error_code"].startswith(code.removeprefix("REMOTE_"))


def test_remote_failure_without_previous_result_writes_nothing(env, monkeypatch):
    _remote_cfg(monkeypatch)
    _transport(monkeypatch, lambda r: httpx.Response(504, text="x", headers={"Retry-After": "5"}))
    _forbid_local_engine(monkeypatch)
    st = svc.generate(entry("Acme", ACME))
    assert st.error_code == "REMOTE_HTTP_ERROR:504:EXECUTION_PENDING" and not _path(None).exists() and st.judgment is None


# ─────────────────────────── gobernanza del Hub (antes y después de transmitir) ───────────────────────────
def _store_previous_with(e, **keys):
    env_doc = svc._load_envelope("Acme", "4AM_ACME")
    svc._store_envelope({**env_doc, **keys})


@pytest.mark.parametrize("key,code", [("judgment_candidate", "RULESET_ACTIVATION_IN_PROGRESS"), ("judgment_review", "DECISION_PENDING_REEVALUATION")])
def test_transition_abstentions_happen_before_any_traffic(env, monkeypatch, key, code):
    e, _ref = _local_reference(monkeypatch)
    _store_previous_with(e, **{key: {"synthetic": True}})
    before = _path(e).read_bytes()
    _remote_cfg(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    st = svc.generate(e, force=True)
    assert st.error_code == code and not seen and _path(e).read_bytes() == before


def _consumed_world(monkeypatch, *, lost):
    item = {"leaf": "SYNTH_LEAF", "decision": "SYNTHETIC", "event_id": "gd-synth"}
    monkeypatch.setattr(jd, "consumed", lambda j: [dict(item)] if j else [])
    monkeypatch.setattr(svc, "judgment_is_current_version", lambda j, ruleset=None: True)
    verified = []
    monkeypatch.setattr(svc, "_verify_consumed_decision", lambda client, it, leaves, now, am=None: verified.append((it["leaf"], am, isinstance(leaves, dict))))
    monkeypatch.setattr(jd, "lost_decisions", lambda persisted, fresh, report=None: ([{"leaf": "SYNTH_LEAF"}] if lost else []))
    return item, verified


def _strip_ratified(r):
    req = json.loads(r.content)
    req["ratified_contracts"] = []                                                  # el remoto simulado no conoce la decisión sintética
    return _ok(_remote_operation(json.dumps(req).encode()))


@pytest.mark.parametrize("lost", [False, True])
def test_consumed_decisions_are_sent_and_reverified_against_the_remote_evidence(env, monkeypatch, lost):
    e, _ref = _local_reference(monkeypatch)
    item, verified = _consumed_world(monkeypatch, lost=lost)
    before = _path(e).read_bytes()
    _remote_cfg(monkeypatch)
    bodies = []
    seen = _transport(monkeypatch, lambda r: bodies.append(r.content) or _strip_ratified(r))
    local_calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(e, force=True)
    assert len(seen) == 1 and local_calls == [] and json.loads(bodies[0])["ratified_contracts"] == [item]
    assert verified == [("SYNTH_LEAF", "4AM_ACME", True)]
    if lost:
        assert st.error_code == "RATIFICATION_NOT_REAPPLIED" and _path(e).read_bytes() == before
    else:
        assert st.state == svc.CURRENT and svc._load_envelope("Acme", "4AM_ACME")["execution_provenance"]["ratified_contracts"] == 1


def test_connection_spaces_reconstruction_is_transported(env, monkeypatch):
    """HCA-4/6B: la reconstrucción gobernada (Spaces del origen autorizado) viaja como ``pool.connection_spaces``: el Hub resuelve, VanHaus aplica."""
    e, _ref = _local_reference(monkeypatch)
    _remote_cfg(monkeypatch)
    bodies = []
    seen = _transport(monkeypatch, lambda r: bodies.append(r.content) or _ok(_remote_operation(r.content)))
    local_calls = _forbid_local_engine(monkeypatch)
    with svc.connection_spaces(["SP_SYNTH"]):
        st = svc.generate(e, force=True)
    assert len(seen) == 1 and local_calls == [] and json.loads(bodies[0])["pool"]["connection_spaces"] == ["SP_SYNTH"]
    assert st.state == svc.CURRENT and svc._load_envelope("Acme", "4AM_ACME")["execution_provenance"]["connection_spaces"] is True


def test_remote_telemetry_carries_no_secrets_or_content(env, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    _remote_cfg(monkeypatch)
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    svc.generate(entry("Acme", ACME))
    from webapp.services import vanhaus_telemetry as TL
    text = TL.record_path("assessment", "GOVERNED").read_text(encoding="utf-8") + caplog.text
    for forbidden in ("vh-SYNTHETIC-secret-000", "content_b64", "authorization", "Basic "):
        assert forbidden not in text
