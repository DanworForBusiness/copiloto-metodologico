"""OBS-01 B2/B3 — diagnóstico saneado y métricas de VanHaus en el Hub. VanHaus simulado detrás del ``VanHausClient`` REAL (``httpx.MockTransport``).

Guardas: el diagnóstico (stage, code, clase de causa, execution_id) ya no se pierde en Catalog REMOTE; nunca viaja ``error_detail``/excepciones/nombres;
las cinco clases quedan distintas; ``execution-resources/v1`` se consume (no se recalcula) y no altera proyección ni firmas; el bloque final llega al
log operativo por el mecanismo vigente; sin colector no hay efectos."""
from __future__ import annotations

import copy
import json

import httpx
import pytest

from webapp.services import catalog_remote as CR
from webapp.services import vanhaus_observability as OBS
from webapp.services import vanhaus_telemetry as TL

import test_catalog_projection as TP
from tests.webapp.test_vanhaus_catalog_remote import CLIENT, Engine, _forbid_local_catalog, _install, _md_tree, _oracle, remote  # noqa: F401

SENSITIVE = "TABLA_SECRETA_ZSINT"
RESOURCES = {"contract": "execution-resources/v1", "scope": "process",
             "method": {"rss_source": "linux:/proc/self/statm", "sample_interval_ms": 50, "samples": 7, "peak_exact": False, "cpu_source": "time.process_time"},
             "rss_bytes": {"start": 100 * 2**20, "peak_observed": 300 * 2**20, "end": 120 * 2**20}, "process_peak_rss_bytes": 900 * 2**20,
             "cpu_s": 1.25, "stages_s": {"read": 0.01, "decode": 0.02, "operate": 1.5}, "total_s": 1.53,
             "transport": {"content_encoding": "gzip", "wire_bytes": 2**20, "decoded_body_bytes": 6 * 2**20, "files": 12, "file_bytes": 5 * 2**20},
             "status": "SUCCEEDED", "intruso": SENSITIVE}


def _records(tel):
    return [json.loads(l) for l in (tel / "vanhaus_shadow" / "catalog.jsonl").read_text(encoding="utf-8").splitlines()]


# ─────────────────────────── unidades ───────────────────────────
@pytest.mark.parametrize("code,cls", [
    ("HTTP_ERROR:504", OBS.TRANSPORT), ("ENGINE_BUSY:503", OBS.TRANSPORT), ("CAPABILITIES:TIMEOUT", OBS.TRANSPORT),
    ("REQUEST:LIMIT_EXCEEDED:decoded", OBS.TRANSPORT),
    ("PROJECTION:RESULT_FAILED:CATALOG_ERROR", OBS.TECHNICAL_FAILURE), ("PROJECTION:NOT_PROJECTABLE:RESULT_FAILED", OBS.TECHNICAL_FAILURE),
    ("PROJECTION:NOT_PROJECTABLE:RESULT_REJECTED", OBS.METHODOLOGICAL_REJECTION), ("REMOTE_NOT_SUCCEEDED:FAILED:OPERATION:X", OBS.TECHNICAL_FAILURE),
    ("CONFIG_INVALID:missing", OBS.TECHNICAL_FAILURE),
    ("PROJECTION:RESULT_REJECTED:PATH_TRAVERSAL", OBS.METHODOLOGICAL_REJECTION), ("REMOTE_NOT_SUCCEEDED:REJECTED:ADM:X", OBS.METHODOLOGICAL_REJECTION),
    ("DOMAIN:AM_NOT_TERMINAL", OBS.METHODOLOGICAL_REJECTION),
    ("PROJECTION:NOT_PROJECTABLE:VERDICT", OBS.INSTITUTIONAL_VALIDATION), ("RESPONSE_INADMISSIBLE:STATE", OBS.INSTITUTIONAL_VALIDATION),
    ("EVIDENCE_IDENTITY_MISMATCH", OBS.INSTITUTIONAL_VALIDATION), ("ABSTAINED:RATIFICATION_NOT_REAPPLIED", OBS.INSTITUTIONAL_VALIDATION),
    (None, None),
])
def test_cause_classes_stay_distinct(code, cls):
    assert OBS.classify(code) == cls


def test_diagnostic_keeps_tokens_and_drops_engine_detail():
    op = {"execution": {"status": "FAILED", "stage": "OPERATION", "error_code": "CATALOG_ERROR", "error_detail": f"KeyError: '{SENSITIVE}'"}}
    d = OBS.diagnostic(code="PROJECTION:RESULT_FAILED:CATALOG_ERROR", execution_id="a" * 32, operation=op)
    assert d == {"cause_class": OBS.TECHNICAL_FAILURE, "code": "PROJECTION:RESULT_FAILED:CATALOG_ERROR", "stage": "OPERATION",
                 "engine_code": "CATALOG_ERROR", "engine_status": "FAILED", "execution_id": "a" * 32}
    free = OBS.diagnostic(code=f"algo {SENSITIVE} con espacios", execution_id="../x", operation={"execution": {"status": "FAILED", "stage": "a b"}})
    assert free["code"] == "UNSPECIFIED" and free["execution_id"] is None and free["stage"] is None and SENSITIVE not in json.dumps(free)


def test_resources_summary_consumes_only_the_known_contract():
    s = OBS.resources_summary({"resources": RESOURCES})
    assert s["rss_bytes"] == {"start": 100 * 2**20, "peak_observed": 300 * 2**20, "end": 120 * 2**20} and s["process_peak_rss_bytes"] == 900 * 2**20
    assert s["peak_exact"] is False and s["cpu_s"] == 1.25 and s["transport"]["content_encoding"] == "gzip" and SENSITIVE not in json.dumps(s)
    assert OBS.resources_summary({"resources": {**RESOURCES, "contract": "otra/v9"}}) is None and OBS.resources_summary({}) is None
    bad = OBS.resources_summary({"resources": {**RESOURCES, "cpu_s": "mucho", "rss_bytes": {"start": -1, "peak_observed": True}}})
    assert bad["cpu_s"] is None and bad["rss_bytes"] == {"start": None, "peak_observed": None, "end": None}


def test_without_a_collector_nothing_is_recorded():
    assert OBS.record("catalog", execution_id="x") is None and OBS.drain() == []


def test_final_block_distinguishes_operation_peak_from_process_history_and_marks_rollback():
    with OBS.collecting():
        OBS.record("governed", execution_id="e1", status="SUCCEEDED", resources=OBS.resources_summary({"resources": RESOURCES}),
                   hub={"total_s": 2.0, "rtt_s": 1.8, "response_bytes": 3 * 2**20})
        OBS.record("catalog", execution_id="e2", status="REJECTED",
                   diag=OBS.diagnostic(code="PROJECTION:RESULT_REJECTED:PATH_TRAVERSAL", execution_id="e2",
                                       operation={"execution": {"status": "REJECTED", "stage": "ADMISSIBILITY", "error_code": "PATH_TRAVERSAL"}}))
        lines = OBS.drain(unit_status="ROLLED_BACK", rolled_back=True)
        assert OBS.drain() == []                                          # vaciado: no se duplica
    text = "\n".join(lines)
    assert lines[0] == "── Estadísticas de ejecución ──"
    assert "pico de la operación 300,0 MiB (muestreado)" in text and "máximo histórico del proceso 900,0 MiB" in text
    assert "1.0 MiB" not in text and "1,0 MiB transportados (gzip)" in text and "respuesta 3,0 MiB" in text
    assert "rechazo metodológico · código PROJECTION:RESULT_REJECTED:PATH_TRAVERSAL · etapa ADMISSIBILITY" in text
    assert "unidad deshecha (rollback) · estado ROLLED_BACK" in text and "no es el consumo total del contenedor" in text


def test_emit_uses_the_callers_output_and_never_raises():
    trace, live = [], []
    OBS.emit(["a", "b"], trace=trace, on_line=live.append)
    assert trace == ["a", "b"] and live == ["a", "b"]
    OBS.emit(["c"], trace=None, on_line=lambda line: 1 / 0)                # un on_line roto no rompe la operación


def test_telemetry_refilters_diagnostic_and_resources():
    out = TL.sanitize({"diagnostic": {"code": "X", "error_detail": SENSITIVE}, "resources": {"cpu_s": 1, "raw": SENSITIVE}}, version=TL.RECORD_V2)
    assert out["diagnostic"] == {"code": "X"} and out["resources"] == {"cpu_s": 1}
    assert "resources" not in TL.sanitize({"resources": "texto"}, version=TL.RECORD_V2)
    assert "diagnostic" not in TL.sanitize({"diagnostic": {"code": "X"}}, version=TL.RECORD_V1)   # v1 congelado


# ─────────────────────────── Catalog REMOTE ───────────────────────────
def test_success_carries_resources_without_changing_the_institutional_result(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)
    resp = TP._response(oracle, CLIENT)
    _install(monkeypatch, Engine({**copy.deepcopy(resp), "resources": RESOURCES}))
    _forbid_local_catalog(monkeypatch)
    out = tmp_path / "catalog"
    with OBS.collecting() as blocks:
        CR.regenerate(pool, out)
    assert _md_tree(out) == _md_tree(oracle)                              # métricas fuera de proyección y firmas
    [rec] = _records(remote)
    assert rec["resources"]["rss_bytes"]["peak_observed"] == 300 * 2**20 and rec.get("diagnostic") is None and SENSITIVE not in json.dumps(rec)
    [b] = blocks
    assert b["capability"] == "catalog" and b["status"] == "SUCCEEDED" and b["execution_id"] == "exec-cat" and b["diagnostic"] is None


@pytest.mark.parametrize("execution,admissibility,cls,status", [
    ({"status": "REJECTED", "stage": "ADMISSIBILITY", "error_code": "PATH_TRAVERSAL", "error_detail": SENSITIVE}, {"status": "REJECTED"},
     OBS.METHODOLOGICAL_REJECTION, "REJECTED"),
    ({"status": "FAILED", "stage": "OPERATION", "error_code": "CATALOG_ERROR", "error_detail": f"RuntimeError: {SENSITIVE}"}, {"status": "ADMITTED"},
     OBS.TECHNICAL_FAILURE, "FAILED"),
])
def test_engine_rejection_or_failure_keeps_a_sanitized_diagnostic(remote, monkeypatch, tmp_path, execution, admissibility, cls, status):
    pool = TP._two_cubes(tmp_path / "pool")
    resp = TP._response(_oracle(tmp_path, pool), CLIENT)
    resp["operation"]["execution"], resp["operation"]["admissibility"] = execution, admissibility
    resp["resources"] = {**RESOURCES, "status": status}
    _install(monkeypatch, Engine(resp))
    _forbid_local_catalog(monkeypatch)
    out = tmp_path / "catalog"
    with OBS.collecting() as blocks, pytest.raises(CR.CatalogRemoteError):
        CR.regenerate(pool, out)
    assert not list(out.rglob("*.md"))
    [rec] = _records(remote)
    d = rec["diagnostic"]
    assert d["cause_class"] == cls and d["stage"] == execution["stage"] and d["engine_code"] == execution["error_code"]
    assert d["execution_id"] == "exec-cat" and rec["resources"]["status"] == status
    lines = OBS.final_lines(blocks)
    assert SENSITIVE not in json.dumps(rec) and SENSITIVE not in "\n".join(lines) and f"etapa {execution['stage']}" in "\n".join(lines)


def test_transport_and_institutional_validation_are_reported_as_such(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    resp = TP._response(_oracle(tmp_path, pool), CLIENT)
    resp["operation"]["catalog"]["groups"][0]["flows"][0]["auto"]["compliance"]["verdict"] = "desconocido"
    engine = Engine(resp, fail=lambda r: httpx.Response(504, text="x"))
    _install(monkeypatch, engine)
    _forbid_local_catalog(monkeypatch)
    with OBS.collecting() as blocks, pytest.raises(CR.CatalogRemoteError):
        CR.regenerate(pool, tmp_path / "c1")
    assert blocks[0]["diagnostic"]["cause_class"] == OBS.TRANSPORT and blocks[0]["resources"] is None and blocks[0]["status"] == "NOT_EXECUTED"
    engine.fail = None                                                    # el motor responde; el Hub no admite el resultado
    with OBS.collecting() as blocks, pytest.raises(CR.CatalogRemoteError):
        CR.regenerate(pool, tmp_path / "c2")
    assert blocks[0]["diagnostic"]["cause_class"] == OBS.INSTITUTIONAL_VALIDATION and blocks[0]["status"] == "SUCCEEDED"


# ─────────────────────────── B3: bloque final en el log operativo ───────────────────────────
def test_adhoc_runner_emits_the_final_block_live_and_in_the_trace_even_on_failure(monkeypatch):
    from webapp.services import datasphere_assessment_service as asd

    def fake_run(values, secret, **kw):
        OBS.record("ad_hoc", execution_id="e-ad", status="FAILED",
                   diag=OBS.diagnostic(code="REMOTE_NOT_SUCCEEDED:FAILED:OPERATION:ENGINE_ERROR", execution_id="e-ad",
                                       operation={"execution": {"status": "FAILED", "stage": "OPERATION", "error_code": "ENGINE_ERROR"}}))
        return asd.Outcome("FAILED", "REMOTE_X", "msg", trace=["linea del extractor"])
    monkeypatch.setattr(asd, "_run", fake_run)
    live = []
    out = asd.run(None, "s", on_line=live.append)
    assert out.trace[0] == "linea del extractor" and out.trace[1].startswith("── Estadísticas de ejecución") and live == out.trace[1:]
    assert any("falla técnica · código REMOTE_NOT_SUCCEEDED:FAILED:OPERATION:ENGINE_ERROR · etapa OPERATION" in l for l in live)


def test_local_operations_add_nothing(monkeypatch):
    from webapp.services import datasphere_assessment_service as asd
    monkeypatch.setattr(asd, "_run", lambda *a, **k: asd.Outcome("SUCCESS", trace=["x"]))
    live = []
    assert asd.run(None, "s", on_line=live.append).trace == ["x"] and live == []


def test_publication_runner_marks_a_rolled_back_unit(monkeypatch, tmp_path):
    import contextlib
    import types
    from tools.catalog import DSP_CLI_Export_Lineage as dsp
    from tools.catalog import publication_txn as txn
    from webapp.services import datasphere_assessment_service as asd
    from webapp.services import datasphere_publication_service as pub
    monkeypatch.setattr(asd, "cli_available", lambda: True)
    monkeypatch.setattr(asd, "validate", lambda v, s: [])
    monkeypatch.setattr(txn, "recover_pending", lambda root: None)
    monkeypatch.setattr(pub, "_canonical_roots", lambda: (tmp_path / "cat", tmp_path / "csn"))

    def run_export(request):
        OBS.record("catalog", execution_id="e-cat", status="SUCCEEDED", resources=OBS.resources_summary({"resources": RESOURCES}))
        return types.SimpleNamespace(status=txn.ROLLED_BACK, operation_id="opRB")
    monkeypatch.setattr(dsp, "run_export", run_export)
    monkeypatch.setattr(dsp, "capture_output", contextlib.contextmanager(lambda on_line=None: (yield types.SimpleNamespace(lines=[]))))
    monkeypatch.setattr(pub, "_safe_outcome", lambda *a, **k: pub.PublicationOutcome("FAILED", "ROLLED_BACK", "m", operation_id="opRB", trace=[]))
    values = asd.FormValues.from_mapping({"host": "https://t.eu10.hcs.cloud.sap", "token_url": "https://t.authentication.eu10.hana.ondemand.com/oauth/token",
                                          "client_id": "sb", "space": "PROD", "root_object": "AM_SINT", "client": "Sint", "features": None})
    live = []
    out = pub.run(values, "secret", user_email="ana@x.com", on_line=live.append)
    text = "\n".join(live)
    assert out.state == "FAILED" and "Catálogo · exec e-cat · SUCCEEDED" in text and "unidad deshecha (rollback) · estado ROLLED_BACK" in text
    assert out.trace == live and "secret" not in text



# ─────────────────────────── neutralidad de marca (superficies visibles) ───────────────────────────
def test_visible_block_is_brand_neutral_while_technical_identity_is_preserved():
    diag = OBS.diagnostic(code="HTTP_ERROR:504", execution_id="e1")
    with OBS.collecting():
        OBS.record("catalog", execution_id="e1", status="SUCCEEDED", resources=OBS.resources_summary({"resources": RESOURCES}), hub={"rtt_s": 1.0})
        OBS.record("governed", execution_id="e2", status="NOT_EXECUTED", diag=diag, hub={"body_bytes": 10, "response_bytes": 0})
        text = "\n".join(OBS.drain())
    assert "vanhaus" not in text.lower()
    assert "Motor metodológico:" in text and "RSS del motor: inicio" in text and "Sin métricas del motor" in text
    assert "memoria residente del motor; no es el consumo total del contenedor" in text
    assert "exec e1" in text and "exec e2" in text                       # execution IDs técnicos intactos
    assert OBS.CONTRACT == "hub-execution-stats/v1" and OBS.RESOURCES_CONTRACT == "execution-resources/v1"


def test_remote_user_messages_are_brand_neutral():
    from webapp.services import assessment_remote as RM
    from webapp.services import assessment_service as asvc
    msg = RM.failure_message("HTTP_ERROR:504")
    assert "VanHaus" not in msg and "motor metodológico" in msg and "(HTTP_ERROR)" in msg
    assert all("VanHaus" not in v for d in (asvc.ERROR_MESSAGES, asvc.REPLACEMENT_ABSTENTIONS) for v in d.values() if isinstance(v, str))
    assert RM.EXECUTOR_REMOTE == "VANHAUS_REMOTE"                            # identidad técnica de procedencia preservada
