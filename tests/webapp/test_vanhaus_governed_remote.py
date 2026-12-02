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
    assert st.state == svc.CURRENT and len(seen) == 1 and len(seen.caps) == 1
    assert svc._load_envelope("Acme", st.terminal_am)["execution_provenance"]["executor"] == "VANHAUS_REMOTE"


@pytest.mark.parametrize("url,cid,secret,why", [("https://engine.vanhaus.co", "", "s", "CONFIG_INCOMPLETE"), ("", "id", "s", "CONFIG_INCOMPLETE"),
                                                ("https://engine.vanhaus.co", "id", "", "CONFIG_INCOMPLETE"),
                                                ("https://evil.example.com", "id", "s", "DESTINATION_NOT_AUTHORIZED"),
                                                ("https://engine.vanhaus.co", "a:b", "s", "CREDENTIALS_NOT_REPRESENTABLE")])
def test_partial_or_invalid_configuration_is_an_explicit_error_that_keeps_the_current_result(env, monkeypatch, url, cid, secret, why):
    e, ref = _local_reference(monkeypatch)
    before = _path(e).read_bytes()
    set_integration(monkeypatch, url, cid, secret)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(e, force=True)
    assert st.error_code == f"REMOTE_CONFIG_INVALID:{why}" and not seen and not seen.caps and calls == []      # ni REMOTE ni LOCAL implícito
    assert st.state == ref.state and st.judgment == ref.judgment and _path(e).read_bytes() == before


@pytest.mark.parametrize("caps,code", [(httpx.Response(401, json={"contract": "service-error/v1", "error": {"code": "UNAUTHORIZED"}}), "UNAUTHORIZED:401"),
                                       (httpx.Response(503, text="down"), "HTTP_ERROR:503")])
def test_unavailable_or_unauthenticated_service_is_an_explicit_error_without_sending(env, monkeypatch, caps, code):
    e, ref = _local_reference(monkeypatch)
    before = _path(e).read_bytes()
    _remote_cfg(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("la operación no se envía"), caps=caps)
    calls = _forbid_local_engine(monkeypatch)
    st = svc.generate(e, force=True)
    assert st.error_code == f"REMOTE_CAPABILITIES:{code}" and not seen and len(seen.caps) == 1 and calls == []
    assert st.judgment == ref.judgment and _path(e).read_bytes() == before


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
    ("504_retry_after", lambda r: httpx.Response(504, text="gateway timeout", headers={"Retry-After": "5"}), "REMOTE_HTTP_ERROR:504"),
    ("401", lambda r: httpx.Response(401, json={"contract": "service-error/v1", "error": {"code": "UNAUTHORIZED"}}), "REMOTE_UNAUTHORIZED:401"),
    ("timeout", lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t")), "REMOTE_TIMEOUT"),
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
    assert st.error_code.startswith(code) and "El motor metodológico no ejecutó" in (st.reason or "") and "VanHaus" not in (st.reason or "")
    assert st.state == ref.state and st.judgment == ref.judgment                                  # resultado vigente intacto: nunca ND
    assert _path(e).read_bytes() == before                                                        # ningún reemplazo del sobre válido
    [rec] = _records()
    assert rec["executor"] == "VANHAUS_REMOTE" and rec["error_code"].startswith(code.removeprefix("REMOTE_"))


def test_remote_failure_without_previous_result_writes_nothing(env, monkeypatch):
    _remote_cfg(monkeypatch)
    _transport(monkeypatch, lambda r: httpx.Response(504, text="x", headers={"Retry-After": "5"}))
    _forbid_local_engine(monkeypatch)
    st = svc.generate(entry("Acme", ACME))
    assert st.error_code == "REMOTE_HTTP_ERROR:504" and not _path(None).exists() and st.judgment is None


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
