"""Piezas compartidas de las pruebas GOVERNED REMOTE (CIS-01). Evidencia SINTÉTICA y transporte SIMULADO (sin red, sin engine.vanhaus.co, sin SAP).

El pool es el sintético ``write_inbound`` (Acme). El "remoto" simulado reproduce la composición GOVERNED del servicio (``operation.operate``: assess_pool →
build_sidecar → judge con ``ratified_contracts`` TAL CUAL) con el MISMO motor, sobre los archivos que viajan en el cuerpo.
Extraído del módulo de pruebas SHADOW GOVERNED (HCA-3.1), retirado con el mecanismo SHADOW en CIS-01.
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
from tests._modeling_assessment_m7_fixtures import write_inbound
from tests.webapp.vanhaus_fixtures import VH_SECRET, _REAL_CLIENT, clear_integration, set_integration, transport_for  # noqa: F401
from tools.catalog import publication_txn
from tools.catalog.methodological_judgment import evaluate_judgment
from tools.catalog.modeling_assessment import shadow as ma_shadow
from webapp.services import assessment_service as svc
from webapp.services import judgment_activation as ja
from webapp.services import structural_evidence as SE
from webapp.services import vanhaus_client as vh

V4, V7 = "judgment-rules/v4", "judgment-rules/v7"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    inbound = write_inbound(tmp_path / "pool")
    monkeypatch.setenv("DANWOR_CATALOG_CSN_CACHE", str(inbound))
    monkeypatch.setenv("DANWOR_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("DANWOR_GOVERNED_ASSESSMENTS_DIR", str(tmp_path / "governed-assessments"))
    monkeypatch.setenv(publication_txn.LOCK_DIR_ENV, str(tmp_path / "locks"))
    monkeypatch.setattr(config, "ASSESSMENT_CACHE_DIR", tmp_path / "runtime-cache")
    clear_integration(monkeypatch)                                       # LOCAL salvo que la prueba configure la integración
    svc.reset_memory_cache()
    svc.invalidate_pool_index()
    yield tmp_path
    svc.reset_memory_cache()
    svc.invalidate_pool_index()


def _cfg(monkeypatch, *, remote: bool = True):
    """Integración completa (REMOTE) o ausente (LOCAL): las ÚNICAS tres variables."""
    (set_integration if remote else clear_integration)(monkeypatch)


def _ruleset(monkeypatch, rs):
    monkeypatch.setattr(ja, "active_ruleset", lambda: rs)


def _remote_operation(body: bytes, *, mutate=None) -> dict:
    req = json.loads(body)
    pool, rs, am = req["pool"], req["ruleset"], req["pool"]["root_object"]
    assert req["path"] == "GOVERNED" and req["mode"] == "BASELINE_PARITY"
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for f in pool["files"]:
            p = root / f["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(base64.b64decode(f["content_b64"]))
        kw = {"governed_names": pool["governed_names"]} if pool.get("governed_names") else {}
        doc, meta = ma_shadow.assess(root, pool["client"], am, pool["domain"], **kw)
    assert doc["assessment_state"] == "ASSESSED"
    sig = (doc.get("scope") or {}).get("pool_signature") or meta.get("pool_signature")
    sidecar = SE.build_sidecar(meta, doc, am, sig)
    block, _why = SE.verify(sidecar, doc, am)
    extra = {"structural_evidence": {"join_key_profile": block}} if (block is not None and rs == V7) else {}
    j = evaluate_judgment(copy.deepcopy(doc), ruleset=rs, ratified_contracts=list(req.get("ratified_contracts") or ()), **extra)
    op = {"operation_version": "assessment-operation/v1", "mode": "BASELINE_PARITY", "path": "GOVERNED",
          "execution": {"status": "SUCCEEDED", "stage": "JUDGMENT", "error_code": None, "error_detail": None},
          "assessment": {"execution": {"status": "SUCCEEDED"}, "assessment": doc, "meta": {**meta, "pool_signature": sig}},
          "judgment_invoked": True, "structural_evidence": {"status": "BUILT" if sidecar else "NOT_BUILT", "sidecar": sidecar,
                                                            "passed_to_judgment": bool(sidecar) and rs == V7},
          "judgment": {"execution": {"status": "SUCCEEDED"}, "judgment": j}}
    if mutate:
        mutate(op)
    return op


def _ok(op: dict, *, status=200) -> httpx.Response:
    return httpx.Response(status, json={"contract": "assessment-response/v1", "execution_id": "exec-gov-1", "operation": op},
                          headers={"X-VanHaus-Execution-Id": "exec-gov-1"})


def _transport(monkeypatch, handler, *, caps=None, governed=None):
    mock, seen = transport_for(handler, caps=caps, governed=governed)
    monkeypatch.setattr(vh, "_sleep", lambda s: None)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: _REAL_CLIENT(s, transport=mock))
    return seen


def _records() -> list[dict]:
    from webapp.services import vanhaus_telemetry as TL
    p = TL.record_path("assessment", "GOVERNED")
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p and p.exists() else []


def _envelope_core(st) -> dict:
    env = svc._load_envelope(st.client, st.terminal_am)
    return {k: env.get(k) for k in ("profile_json", "judgment", "structural_evidence", "input_pool_signature", "assessment_artifact_signature", "status",
                                    "review_evidence", "domain_classification", "business_classification")}
