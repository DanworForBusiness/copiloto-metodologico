"""HCA-4/6B — caminos operativos REMOTE: destinos por entorno (G) y Assessment AD_HOC REMOTE (B). Solo transporte SIMULADO y evidencia SINTÉTICA.

G: A) Hub local → VanHaus loopback (``VANHAUS_DEV_LOOPBACK_HTTP``), B/C) ``https://engine.vanhaus.co``. La excepción de desarrollo NO debilita producción.
B: VanHaus ejecuta Assessment + Judgment AD_HOC sobre la evidencia que extrajo el Hub; el motor LOCAL no corre y el informe muestra el Juicio REMOTO persistido.
CIS-01: REMOTE = las tres variables de integración (sin modos, caminos ni allowlists); sin fallback LOCAL.
"""
from __future__ import annotations

import base64
import copy
import json
import tempfile
from pathlib import Path

import httpx
import pytest

import config
from tests.webapp.test_datasphere_assessment import SECRET  # noqa: F401
from tests.webapp.vanhaus_fixtures import VH_SECRET, _ok, _transport, _vals, fake_export, remote_env, set_integration  # noqa: F401
from tools.catalog.methodological_judgment import evaluate_judgment
from tools.catalog.modeling_assessment import shadow as ma_shadow
from webapp.services import assessment_service as asvc
from webapp.services import datasphere_assessment_service as svc
from webapp.services import vanhaus_adoption as AD
from webapp.services import vanhaus_client as vh
from webapp.services import vanhaus_telemetry as TL


@pytest.fixture(autouse=True)
def _fresh_warnings():
    AD.reset_warnings()
    yield
    AD.reset_warnings()


# ═══════════════════════════ G: destinos por entorno ═══════════════════════════
def _dest(monkeypatch, url, *, flag=""):
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", url)
    monkeypatch.setattr(config, "VANHAUS_API_KEY", VH_SECRET)
    monkeypatch.setattr(config, "VANHAUS_DEV_LOOPBACK_HTTP", flag)
    return vh.settings_from_config()


@pytest.mark.parametrize("url", ["https://engine.vanhaus.co", "https://engine.vanhaus.co/"])
@pytest.mark.parametrize("flag", ["", "1"])
def test_production_destination_is_unchanged_with_or_without_the_dev_flag(monkeypatch, url, flag):
    s, why = _dest(monkeypatch, url, flag=flag)
    assert why is None and s.base_url == "https://engine.vanhaus.co"


@pytest.mark.parametrize("url", ["http://127.0.0.1:8090", "http://localhost:8090", "http://[::1]:8090", "https://127.0.0.1:8443"])
def test_loopback_requires_the_explicit_dev_flag(monkeypatch, url):
    assert _dest(monkeypatch, url) == (None, "DESTINATION_NOT_AUTHORIZED")              # seguro por defecto
    s, why = _dest(monkeypatch, url, flag="1")
    assert why is None and s.base_url == url


@pytest.mark.parametrize("url", ["http://engine.vanhaus.co", "http://evil.example.com:8090", "https://evil.example.com", "https://engine.vanhaus.co:8443",
                                 "http://127.0.0.1", "http://127.0.0.1:8090/api", "http://u:p@127.0.0.1:8090", "http://127.0.0.1:8090?x=1",
                                 "http://127.0.0.2:8090", "http://localhost.evil.com:8090", "ftp://127.0.0.1:8090", "http://127.0.0.1:99999"])
def test_the_dev_flag_never_authorizes_other_destinations(monkeypatch, url):
    assert _dest(monkeypatch, url, flag="1") == (None, "DESTINATION_NOT_AUTHORIZED")


@pytest.mark.parametrize("mode", ["remote", "read-only"])
def test_the_dev_flag_is_ignored_outside_local_persistence(monkeypatch, mode):
    monkeypatch.setattr(config, "PERSISTENCE_MODE", mode)                         # producción: el flag filtrado no habilita loopback
    assert _dest(monkeypatch, "http://127.0.0.1:8090", flag="1") == (None, "DESTINATION_NOT_AUTHORIZED")
    s, why = _dest(monkeypatch, "https://engine.vanhaus.co", flag="1")
    assert why is None and s.base_url == "https://engine.vanhaus.co"


@pytest.mark.parametrize("flag", ["0", "false", "no", "yes-please", " "])
def test_only_explicit_true_values_enable_the_dev_flag(monkeypatch, flag):
    assert _dest(monkeypatch, "http://127.0.0.1:8090", flag=flag) == (None, "DESTINATION_NOT_AUTHORIZED")


def test_the_api_key_is_required_in_development_too(monkeypatch):
    _dest(monkeypatch, "http://127.0.0.1:8090", flag="1")
    monkeypatch.setattr(config, "VANHAUS_API_KEY", "")
    assert vh.settings_from_config() == (None, "CONFIG_INCOMPLETE")


def test_loopback_request_keeps_auth_endpoint_and_redirect_hardening(monkeypatch):
    s, _ = _dest(monkeypatch, "http://127.0.0.1:8090", flag="1")
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(307, headers={"Location": "https://evil.example.com/"})
    with pytest.raises(vh.VanHausError) as e:
        vh.VanHausClient(s, transport=httpx.MockTransport(handler)).assess(b"{}")
    (req,) = seen
    assert str(req.url) == "http://127.0.0.1:8090/api/v1/governed/assessment" and req.headers["authorization"] == f"Bearer {VH_SECRET}"
    assert e.value.code == vh.REDIRECT_REFUSED and len(seen) == 1


# ═══════════════════════════ B: AD_HOC REMOTE ═══════════════════════════
def _adhoc_operation(body: bytes, *, mutate=None) -> dict:
    """VanHaus AD_HOC SIMULADO con el motor directo (sin las funciones del Hub, que en REMOTE están prohibidas)."""
    req = json.loads(body)
    pool = req["pool"]
    assert req["path"] == "AD_HOC" and pool["generic_root"] is True
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for f in pool["files"]:
            p = root / f["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(base64.b64decode(f["content_b64"]))
        doc, meta = ma_shadow.assess(root, pool["client"], pool["root_object"], pool["domain"], generic_root=True, root_type=pool.get("root_type"),
                                     evidence_scope=pool.get("evidence_scope"))
        _k, group = ma_shadow.select_pool(root, pool["client"], pool["domain"])
        sig = ma_shadow.pool_signature(root, [*group["jsons"], *group["txts"]])
    j = evaluate_judgment(copy.deepcopy(doc), ruleset=req["ruleset"])
    op = {"operation_version": "assessment-operation/v1", "mode": "BASELINE_PARITY", "path": "AD_HOC",
          "execution": {"status": "SUCCEEDED", "stage": "JUDGMENT", "error_code": None, "error_detail": None},
          "assessment": {"execution": {"status": "SUCCEEDED"}, "assessment": doc, "meta": {**meta, "pool_signature": sig}},
          "judgment_invoked": True, "judgment": {"execution": {"status": "SUCCEEDED"}, "judgment": j}}
    if mutate:
        mutate(op)
    return op


def _remote_adhoc_cfg(monkeypatch):
    set_integration(monkeypatch)                                                      # CIS-01: la configuración completa ES la activación


def _forbid_local(monkeypatch):
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"motor LOCAL invocado en AD_HOC REMOTE: {name}")
        return f
    for name in ("assess_evidence_root", "_engine_assess", "_derive_judgment", "provisional_judgment"):
        monkeypatch.setattr(asvc, name, boom(name))
    return calls


def _remote_records():
    p = TL.record_path("assessment", "AD_HOC_REMOTE")
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p and p.exists() else []


def test_adhoc_remote_is_the_executor_and_the_report_shows_the_persisted_remote_judgment(monkeypatch, remote_env):
    _remote_adhoc_cfg(monkeypatch)
    bodies = []
    seen = _transport(monkeypatch, lambda r: bodies.append(r.content) or _ok(_adhoc_operation(r.content)))
    calls = _forbid_local(monkeypatch)
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and len(seen) == 1 and calls == [] and remote_env["exports"] == 1      # una extracción, una solicitud, sin LOCAL
    rec = svc.load_result(out.result_id)
    prov = rec["execution_provenance"]
    assert prov["executor"] == "VANHAUS_REMOTE" and prov["path"] == "AD_HOC" and prov["execution_id"] == "exec-synth-1"
    req = json.loads(bodies[0])
    assert req["ruleset"] == asvc.active_ruleset() == rec["judgment"]["ruleset_version"] and prov["client_ref"] == req["client_ref"]
    st = svc.result_status(rec)                                                                       # el informe NO re-deriva: muestra el Juicio REMOTO
    assert st.judgment == rec["judgment"] and calls == []
    assert svc.catalog_continuity(rec)["diagnostic"]["level"] == rec["judgment"].get("level")
    [r] = _remote_records()
    assert r["executor"] == "VANHAUS_REMOTE" and r["error_code"] is None and r["contract"] == TL.RECORD_V2
    assert not (TL.record_path("assessment", "AD_HOC") or Path("x")).exists()                         # el v1 congelado no se toca


@pytest.mark.parametrize("handler,code", [
    (lambda r: httpx.Response(504, text="gateway", headers={"Retry-After": "5"}), "REMOTE_HTTP_ERROR:504:EXECUTION_PENDING"),
    (lambda r: httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "ENGINE_BUSY"}}), "REMOTE_ENGINE_BUSY:503"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t")), "REMOTE_TIMEOUT:EXECUTION_PENDING"),
    (lambda r: _ok(_adhoc_operation(r.content, mutate=lambda op: op["assessment"]["meta"].update(pool_signature="0" * 64))),
     "REMOTE_EVIDENCE_IDENTITY_MISMATCH"),
    (lambda r: _ok(_adhoc_operation(r.content, mutate=lambda op: op["judgment"]["judgment"].update(ruleset_version="judgment-rules/v1"))),
     "REMOTE_JUDGMENT_INADMISSIBLE"),
    (lambda r: _ok(_adhoc_operation(r.content, mutate=lambda op: op.update(execution={"status": "FAILED", "stage": "ASSESSMENT", "error_code": "X"},
                                                                         judgment=None))), "REMOTE_REMOTE_NOT_SUCCEEDED"),
])
def test_adhoc_remote_failures_are_failed_outcomes_never_nd_and_never_local(monkeypatch, remote_env, handler, code):
    _remote_adhoc_cfg(monkeypatch)
    seen = _transport(monkeypatch, handler)
    calls = _forbid_local(monkeypatch)
    out = svc.run(_vals(), SECRET)
    assert out.state == "FAILED" and out.error_code.startswith(code) and not out.result_id and len(seen) == 1 and calls == []
    expected = "al reintentar se retoma la MISMA ejecución" if code.endswith(":EXECUTION_PENDING") else "El motor metodológico no ejecutó"
    assert expected in out.message and "VanHaus" not in out.message and svc._dirs()[1].exists() and list(svc._dirs()[1].glob("*.json")) == []


def test_adhoc_remote_domain_outcome_keeps_the_local_code(monkeypatch, remote_env):
    _remote_adhoc_cfg(monkeypatch)
    _transport(monkeypatch, lambda r: _ok(_adhoc_operation(r.content, mutate=lambda op: op.update(
        execution={"status": "REJECTED", "stage": "ASSESSMENT", "error_code": "UNKNOWN_ROOT_OBJECT"}, assessment=None, judgment=None))))
    _forbid_local(monkeypatch)
    out = svc.run(_vals(), SECRET)
    assert out.state == "FAILED" and out.error_code == "ROOT_NOT_IN_EVIDENCE"


def test_adhoc_remote_applies_to_every_governed_client_without_allowlists(monkeypatch, remote_env):
    """CIS-01 B: REMOTE aplica a todo cliente que el Hub gobierna; no hay allowlist que consultar (el cliente sintético no figura en ninguna)."""
    _remote_adhoc_cfg(monkeypatch)
    monkeypatch.setenv("VANHAUS_REMOTE_CLIENTS", "OtroCliente")                       # variable de la transición: ignorada
    seen = _transport(monkeypatch, lambda r: _ok(_adhoc_operation(r.content)))
    _forbid_local(monkeypatch)
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and len(seen) == 1
    assert svc.load_result(out.result_id)["execution_provenance"]["executor"] == "VANHAUS_REMOTE"


def test_adhoc_without_integration_is_local_without_traffic(monkeypatch, remote_env):
    set_integration(monkeypatch, "", "")
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    out = svc.run(_vals(), SECRET)
    rec = svc.load_result(out.result_id)
    assert out.state == "SUCCESS" and not seen and not seen.caps and "execution_provenance" not in rec


# ─────────────────────────── OBS-01: métricas y diagnóstico de AD_HOC REMOTE en el log operativo ───────────────────────────
_OBS_RESOURCES = {"contract": "execution-resources/v1", "scope": "process", "method": {"rss_source": "win32:K32GetProcessMemoryInfo", "sample_interval_ms": 50,
                                                                                      "samples": 4, "peak_exact": True},
                  "rss_bytes": {"start": 50 * 2**20, "peak_observed": 80 * 2**20, "end": 60 * 2**20}, "process_peak_rss_bytes": 80 * 2**20, "cpu_s": 0.4,
                  "stages_s": {"read": 0.0, "decode": 0.01, "operate": 0.5}, "total_s": 0.51,
                  "transport": {"content_encoding": "identity", "wire_bytes": 1000, "decoded_body_bytes": 1000, "files": 3, "file_bytes": 700},
                  "status": "SUCCEEDED"}


def test_adhoc_remote_success_persists_the_final_stats_block_and_identical_judgment(monkeypatch, remote_env):
    _remote_adhoc_cfg(monkeypatch)

    def handler(r):
        resp = _ok(_adhoc_operation(r.content))
        return httpx.Response(200, json={**json.loads(resp.content), "resources": _OBS_RESOURCES}, headers=dict(resp.headers))
    _transport(monkeypatch, handler)
    _forbid_local(monkeypatch)
    live = []
    out = svc.run(_vals(), SECRET, on_line=live.append)
    assert out.state == "SUCCESS"
    rec = svc.load_result(out.result_id)
    log_text = "\n".join(rec["execution_log"])
    assert "── Estadísticas de ejecución ──" in log_text and "VanHaus" not in log_text and "Assessment AD_HOC · exec exec-synth-1 · SUCCEEDED" in log_text
    assert "pico de la operación 80,0 MiB · fin" in log_text and SECRET not in log_text and any("Estadísticas" in l for l in live)
    assert log_text.count("── Estadísticas de ejecución") == 1                                   # drenado: no se duplica al final
    [r] = _remote_records()
    assert r["resources"]["cpu_s"] == 0.4 and r.get("diagnostic") is None


def test_adhoc_remote_engine_failure_keeps_stage_code_and_class_in_the_log(monkeypatch, remote_env):
    _remote_adhoc_cfg(monkeypatch)
    _transport(monkeypatch, lambda r: _ok(_adhoc_operation(r.content, mutate=lambda op: op.update(
        execution={"status": "FAILED", "stage": "ASSESSMENT", "error_code": "ENGINE_ERROR", "error_detail": "KeyError: 'ZTABLA_PRIVADA'"}, judgment=None))))
    _forbid_local(monkeypatch)
    live = []
    out = svc.run(_vals(), SECRET, on_line=live.append)
    text = "\n".join(out.trace)
    assert out.state == "FAILED" and "falla técnica" in text and "etapa ASSESSMENT" in text and "motor FAILED:ENGINE_ERROR" in text
    assert "ZTABLA_PRIVADA" not in text and "ZTABLA_PRIVADA" not in json.dumps(_remote_records())
    [r] = _remote_records()
    assert r["diagnostic"] == {"cause_class": "TECHNICAL_FAILURE", "code": "REMOTE_NOT_SUCCEEDED:FAILED:ASSESSMENT:ENGINE_ERROR", "stage": "ASSESSMENT",
                               "engine_code": "ENGINE_ERROR", "engine_status": "FAILED", "execution_id": "exec-synth-1"}
