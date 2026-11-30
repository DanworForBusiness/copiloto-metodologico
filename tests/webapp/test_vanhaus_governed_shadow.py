"""HCA-3.1 — VanHaus Assessment SHADOW GOVERNED: homologación focalizada con evidencia SINTÉTICA y transporte SIMULADO (HCA-D15).

Sin red, sin engine.vanhaus.co, sin SAP, sin datos reales. El pool es el sintético ``write_inbound`` (Acme) y el escenario ratificado es el sintético
``biogenesis_sellout_gp`` de las pruebas P0.1. El "remoto" simulado reproduce la composición GOVERNED de VanHaus (``operation.operate``: assess_pool →
build_sidecar → judge con ``ratified_contracts`` TAL CUAL) con el MISMO motor, sobre los archivos que viajan en el cuerpo.

Decisiones que fija: HCA-D10 (A3, replay sin pérdida) · HCA-D11 (posterior a persistir, sincrónico, sin locks) · HCA-D12 (governed_names efectivos) ·
HCA-D13 (A y E; B por equivalencia) · HCA-D14 (U3-D08 estricto) · HCA-D15 (sintético + simulado).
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
from tests.webapp.test_assessment_service import ACME, entry
from tests.webapp.test_governed_ratification_link import CLIENT, CRITICAL, NOW, gp, ratified
from tools.catalog import publication_txn
from tools.catalog.methodological_judgment import evaluate_judgment
from tools.catalog.methodological_judgment.engine import decision_inputs
from tools.catalog.modeling_assessment import shadow as ma_shadow
from tests._modeling_assessment_m7_fixtures import write_inbound
from webapp.services import assessment_service as svc
from webapp.services import assessment_shadow as SH
from webapp.services import governed_decisions as gd
from webapp.services import judgment_activation as ja
from webapp.services import judgment_decisions as jd
from webapp.services import structural_evidence as SE
from webapp.services import vanhaus_client as vh

VH_SECRET = "vh-SYNTHETIC-secret-000"
V4, V7 = "judgment-rules/v4", "judgment-rules/v7"
_REAL_CLIENT = vh.VanHausClient


# ─────────────────────────── entorno sintético ───────────────────────────
@pytest.fixture()
def env(tmp_path, monkeypatch):
    inbound = write_inbound(tmp_path / "pool")
    monkeypatch.setenv("DANWOR_CATALOG_CSN_CACHE", str(inbound))
    monkeypatch.setenv("DANWOR_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("DANWOR_GOVERNED_ASSESSMENTS_DIR", str(tmp_path / "governed-assessments"))
    monkeypatch.setenv(publication_txn.LOCK_DIR_ENV, str(tmp_path / "locks"))
    monkeypatch.setattr(config, "ASSESSMENT_CACHE_DIR", tmp_path / "runtime-cache")
    svc.reset_memory_cache()
    svc.invalidate_pool_index()
    yield tmp_path
    svc.reset_memory_cache()
    svc.invalidate_pool_index()


def _cfg(monkeypatch, *, mode="SHADOW", paths="GOVERNED", clients="Acme"):
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_MODE", mode)
    monkeypatch.setattr(config, "VANHAUS_ASSESSMENT_PATHS", paths)
    monkeypatch.setattr(config, "VANHAUS_SHADOW_CLIENTS", clients)
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", "https://engine.vanhaus.co")
    monkeypatch.setattr(config, "VANHAUS_CLIENT_ID", "danwor-hub-test")
    monkeypatch.setattr(config, "VANHAUS_CLIENT_SECRET", VH_SECRET)


@pytest.fixture()
def shadow(env, monkeypatch):
    _cfg(monkeypatch)
    return env


def _ruleset(monkeypatch, rs):
    monkeypatch.setattr(ja, "active_ruleset", lambda: rs)


# ─────────────────────────── remoto SIMULADO (forma assessment-operation/v1 GOVERNED) ───────────────────────────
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


def _transport(monkeypatch, handler):
    seen: list[httpx.Request] = []

    def h(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: _REAL_CLIENT(s, transport=httpx.MockTransport(h)))
    return seen


def _records() -> list[dict]:
    from webapp.services import vanhaus_telemetry as TL
    p = TL.record_path("assessment", "GOVERNED")
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p and p.exists() else []


def _envelope_core(st) -> dict:
    env = svc._load_envelope(st.client, st.terminal_am)
    return {k: env.get(k) for k in ("profile_json", "judgment", "structural_evidence", "input_pool_signature", "assessment_artifact_signature", "status",
                                    "review_evidence", "domain_classification", "business_classification")}


# ─────────────────────────── LOCAL por defecto (sin captura, sin tráfico, llamadas históricas) ───────────────────────────
@pytest.mark.parametrize("mode,paths", [("", "GOVERNED"), ("LOCAL", "GOVERNED"), ("REMOTE", "GOVERNED"), ("SHADOW", "AD_HOC"), ("SHADOW", "")])
def test_local_by_default_no_capture_no_call_no_record_and_the_historic_engine_call(env, monkeypatch, mode, paths):
    _cfg(monkeypatch, mode=mode, paths=paths)
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    calls = []
    real = svc._engine_assess

    def positional_only(*a):                                    # la llamada LOCAL es EXACTAMENTE la histórica (sin kwargs nuevos)
        calls.append(a)
        return real(*a)
    monkeypatch.setattr(svc, "_engine_assess", positional_only)
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and len(calls) == 1 and not seen and _records() == []


def test_not_selected_client_is_local(shadow, monkeypatch):
    _cfg(monkeypatch, clients="OtroCliente")
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    assert svc.generate(entry("Acme", ACME)).state == svc.CURRENT and not seen and _records() == []


# ─────────────────────────── paridad de punta a punta (flujo A) ───────────────────────────
@pytest.mark.parametrize("rs", [V4, V7])
def test_governed_match_end_to_end_preserves_the_local_envelope(env, monkeypatch, rs):
    _ruleset(monkeypatch, rs)
    _cfg(monkeypatch, mode="")                                  # 1) LOCAL puro: referencia
    e = entry("Acme", ACME)
    ref = svc.generate(e)
    ref_core = _envelope_core(ref)
    _cfg(monkeypatch)                                           # 2) SHADOW: misma generación (force) ⇒ mismo sobre
    bodies = []
    seen = _transport(monkeypatch, lambda r: bodies.append(r.content) or _ok(_remote_operation(r.content)))
    st = svc.generate(e, force=True)
    assert st.state == svc.CURRENT and len(seen) == 1                                      # una sola solicitud, sin reintentos
    assert _envelope_core(st) == ref_core                                                  # LOCAL no cambia por la sombra
    req = json.loads(bodies[0])
    assert req["path"] == "GOVERNED" and req["ruleset"] == rs == st.judgment["ruleset_version"]
    assert req["ratified_contracts"] == [] and req["pool"]["root_object"] == st.terminal_am
    for absent in ("generic_root", "root_type", "evidence_scope", "connection_spaces", "governed_names"):
        assert absent not in req["pool"]
    assert not any(k in json.dumps(req) for k in ("structural_evidence", "join_key_profile", "sidecar"))   # el sidecar NO viaja
    assert not any(k in json.dumps(req) for k in ("output_signature", "decision_inputs", "level_rule", "judgment_schema_version"))   # ni el Juicio LOCAL
    [rec] = _records()
    assert rec["comparison"] == "MATCH" and rec["diff_paths"] == [] and rec["error_code"] is None
    assert rec["contract"] == "vanhaus-shadow-record/v2" and rec["capability"] == "assessment" and rec["path"] == "GOVERNED"
    assert rec["execution_id"] == "exec-gov-1" and rec["client_ref"] == req["client_ref"]
    assert rec["case"] == {"client_dir": "Acme", "terminal_am": st.terminal_am, "generated_at": st.generated_at}
    s = rec["signatures"]
    assert s["output_signature"]["local"] == s["output_signature"]["remote"] == st.judgment["output_signature"]
    assert s["pool_signature"]["local"] == s["pool_signature"]["remote"]
    assert s["decision_inputs_signature"]["local"] == s["decision_inputs_signature"]["remote"]


def test_flow_e_reassess_uses_the_same_hook(shadow, monkeypatch):
    from webapp.services import assessment_backfill as ab
    e = entry("Acme", ACME)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    svc.generate(e)                                             # CURRENT previo (1 solicitud)
    out = ab.reassess_selected([e], apply=True, governed_state_present=lambda: True, remote_enabled=lambda: False)
    assert out["records"][0]["action"] == ab.REASSESSED
    assert len(seen) == 2 and [r["comparison"] for r in _records()] == ["MATCH", "MATCH"]


def test_flow_b_is_equivalent_to_flow_a(env, monkeypatch):
    """HCA-D13: la regeneración masiva invoca la MISMA ``generate(entry)`` (sin force, sin contexto propio): el request es idéntico salvo ``client_ref``."""
    from webapp.services import client_assessment_regeneration as regen
    monkeypatch.setattr(regen, "log_activity", lambda *a, **k: None, raising=False)
    e = entry("Acme", ACME)
    bodies = []

    def handler(r):
        bodies.append(json.loads(r.content))
        return _ok(_remote_operation(r.content))
    _cfg(monkeypatch)
    _transport(monkeypatch, handler)
    svc.generate(e)                                             # flujo A
    svc.remove_governed_local("Acme", "4AM_ACME")               # mismo punto de partida para B (sin sobre previo)
    svc.forget("Acme", "4AM_ACME")
    stale = lambda _e: svc.AssessmentStatus(svc.STALE, e.entry_id, "Acme", "4AM_ACME")   # noqa: E731
    target = regen.Target(e, "4AM_ACME", svc.STALE, (e.entry_id,))
    regen.start("Acme", [target], "owner@example.invalid", pack="p", result_url=None, status_of=stale, run_async=False)   # flujo B (generate real)
    assert len(bodies) == 2
    a, b = (dict(x) for x in bodies)
    a.pop("client_ref"), b.pop("client_ref")
    assert a == b and [r["comparison"] for r in _records()] == ["MATCH", "MATCH"]


# ─────────────────────────── HCA-D12: governed_names EFECTIVOS ───────────────────────────
def test_effective_governed_names_are_captured_once_and_sent(shadow, monkeypatch):
    authoritative = shadow / "pool" / "Acme" / "views" / "3VF_P.json"
    names = {"3VF_P": ("views", publication_txn.sha256_text_file(authoritative))}
    resolutions = []
    monkeypatch.setattr(ma_shadow, "governed_names", lambda root, client: resolutions.append(client) or dict(names))
    bodies = []
    _transport(monkeypatch, lambda r: bodies.append(json.loads(r.content)) or _ok(_remote_operation(r.content)))
    during = []
    real_run = svc._run_governed_shadow
    monkeypatch.setattr(svc, "_run_governed_shadow", lambda c: (during.append(len(resolutions)), real_run(c), during.append(len(resolutions))))
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT
    assert len(during) == 2 and during[0] == during[1] >= 1                                  # la sombra NO resuelve governed_names: usa los de LOCAL
    assert bodies[0]["pool"]["governed_names"] == {"3VF_P": list(names["3VF_P"])}
    [rec] = _records()
    assert rec["comparison"] == "MATCH" and rec["sizes"]["governed_names"] == 1
    assert "3VF_P" not in json.dumps(rec)                                                  # sin nombres en la telemetría


# ─────────────────────────── HCA-D10: replay SIN PÉRDIDA de las ratificaciones consumidas ───────────────────────────
def _scoped(p, leaf, am, event_id):
    lr = next(r for r in p["canonical_evidence"]["source_contract_classes"]["leaves"] if r["leaf"] == leaf)
    subject = {"client": CLIENT, "technical_id": gd.cds_technical_id(gd.cds_identity(lr))}
    return gd.build_ratification(event_id=event_id, subject=subject, rationale="sintético", actor="owner@example.invalid", decided_at="2026-10-01T00:00:00Z",
                                 evidence_ref_override=gd.cds_evidence_ref(lr), applies_to=[am])


def _ratified_world(rs, scoped=False):
    p = gp()
    am = (p.get("scope") or {}).get("terminal_analytic_model") or "AM_SELLOUT_GP"
    events = [(_scoped(p, leaf, am, f"gd-{leaf}") if scoped else ratified(p, leaf, event_id=f"gd-{leaf}")) for leaf in CRITICAL]
    persisted, _rep = jd.derive(p, CLIENT, jd.Snapshot(jd.MODE_REGISTRY, NOW, {CLIENT: tuple(events)}), ruleset=rs)
    return p, persisted


REPLAY_CASES = [("judgment-rules/v3", False), ("judgment-rules/v4", False), ("judgment-rules/v5", False), ("judgment-rules/v6", False), (V7, False), (V7, True)]


@pytest.mark.parametrize("rs,scoped", REPLAY_CASES)
def test_ratified_replay_is_lossless_and_reproduces_the_local_judgment(rs, scoped):
    p, persisted = _ratified_world(rs, scoped)
    ratified_contracts, lossless = SH.ratified_for(persisted)
    assert lossless and len(ratified_contracts) == len(CRITICAL)
    assert decision_inputs(ratified_contracts) == persisted["decision_inputs"]
    if scoped:
        assert all(i.get("applies_to") for i in ratified_contracts)
    replay = evaluate_judgment(copy.deepcopy(p), ruleset=rs, ratified_contracts=ratified_contracts)   # lo que hará VanHaus con lo enviado
    assert replay == persisted and replay["output_signature"] == persisted["output_signature"]


def _op_for(p, judgment, sig="sig-synth", ext=None):
    return {"path": "GOVERNED", "execution": {"status": "SUCCEEDED", "stage": "JUDGMENT"},
            "assessment": {"assessment": p, "meta": {"pool_signature": sig, "evidence_extensions": ext or {}}},
            "structural_evidence": {"status": "NOT_BUILT", "sidecar": None}, "judgment": {"execution": {"status": "SUCCEEDED"}, "judgment": judgment}}


def test_the_ratified_context_is_what_makes_governed_parity_possible():
    p, persisted = _ratified_world(V4)
    sent, _ = SH.ratified_for(persisted)
    kw = dict(local_profile=p, local_extensions={}, local_pool_signature="sig-synth", local_sidecar=None, local_structural_error=None, local_judgment=persisted)
    with_ctx = SH.compare_governed(**kw, operation=_op_for(p, evaluate_judgment(copy.deepcopy(p), ruleset=V4, ratified_contracts=sent)))
    without = SH.compare_governed(**kw, operation=_op_for(p, evaluate_judgment(copy.deepcopy(p), ruleset=V4, ratified_contracts=[])))
    assert with_ctx["comparison"] == "MATCH"
    assert without["comparison"] == "MISMATCH" and any(d.startswith("judgment/") for d in without["diff_paths"])


def _capture(env_root, judgment, *, pool_signature=None, **over):
    return {"engine": {"governed_names": None, "connection_spaces": None}, "structural": {}, "client": "Acme", "pool_root": env_root / "pool",
            "client_dir": "Acme", "domain_dir": "General", "terminal_am": "4AM_ACME", "profile": {}, "extensions": {},
            "pool_signature": pool_signature, "sidecar": None, "judgment": judgment, "generated_at": "t", **over}


def test_a_non_lossless_ratified_projection_is_not_evaluable_without_traffic(shadow, monkeypatch):
    _p, persisted = _ratified_world(V4)
    tampered = copy.deepcopy(persisted)
    tampered["decision_inputs"]["signature"] = "sha256:" + "0" * 64
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    rec = SH.after_governed(_capture(shadow, tampered))
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == SH.RATIFIED_REPLAY_NOT_LOSSLESS and not seen


# ─────────────────────────── HCA-D11: posterior a persistir, sincrónico, sin locks ───────────────────────────
def test_shadow_runs_after_persistence_with_the_flight_released_and_no_lock_held(shadow, monkeypatch):
    e = entry("Acme", ACME)
    key = ("Acme", "4AM_ACME")
    observed = {}

    def handler(r):
        path = svc.governed_path(*key)
        observed.update(persisted=path is not None and path.is_file(), flight_released=key not in svc._flights,
                        cache_lock_free=not svc._cache_lock._is_owned(), writer_depth=getattr(publication_txn._state, "depth", 0),
                        flights_lock_free=not svc._flights_lock.locked())
        return _ok(_remote_operation(r.content))
    _transport(monkeypatch, handler)
    st = svc.generate(e)
    assert st.state == svc.CURRENT
    assert observed == {"persisted": True, "flight_released": True, "cache_lock_free": True, "writer_depth": 0, "flights_lock_free": True}


def test_a_held_writer_lock_is_never_used_by_the_shadow(shadow, monkeypatch):
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    with publication_txn.writer_lock(timeout=0):
        st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and not seen
    [rec] = _records()
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == SH.WRITE_LOCK_HELD


def test_followers_of_the_single_flight_never_wait_for_the_shadow(shadow, monkeypatch):
    """El seguidor recibe el resultado LOCAL en cuanto el líder libera el flight, aunque la sombra del líder siga en curso."""
    import threading
    gate, follower_done = threading.Event(), threading.Event()

    def handler(r):
        threading.Thread(target=lambda: (svc.generate(entry("Acme", ACME)), follower_done.set()), daemon=True).start()
        assert follower_done.wait(10)                             # el seguidor terminó MIENTRAS la sombra del líder estaba en vuelo
        gate.set()
        return _ok(_remote_operation(r.content))
    _transport(monkeypatch, handler)
    assert svc.generate(entry("Acme", ACME)).state == svc.CURRENT and gate.is_set()


# ─────────────────────────── alcance: exclusiones (HCA-D13) ───────────────────────────
def test_connection_spaces_context_is_out_of_scope(shadow, monkeypatch):
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    with svc.connection_spaces(["SPACE_X"]):
        svc.generate(entry("Acme", ACME))
    assert not seen and _records() == []


def test_current_failed_and_abstained_generations_produce_no_shadow(shadow, monkeypatch):
    e = entry("Acme", ACME)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    svc.generate(e)
    assert len(seen) == 1
    svc.generate(e)                                                                         # CURRENT sin force: no regenera ⇒ sin sombra
    monkeypatch.setattr(svc, "judgment_for_replacement", lambda *a, **k: (_ for _ in ()).throw(svc.ReplacementAbstained("RATIFICATION_NOT_ACTIVE")))
    assert svc.generate(e, force=True).error_code == "RATIFICATION_NOT_ACTIVE"            # abstención P0.1: no escribe ⇒ sin sombra
    monkeypatch.setattr(svc, "_engine_assess", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert svc.generate(e, force=True).state == svc.FAILED                                  # FAILED ⇒ sin sombra
    assert len(seen) == 1 and len(_records()) == 1


# ─────────────────────────── HCA-D14: U3-D08 estricto; ausencia legítima ───────────────────────────
def test_u3d08_end_to_end_only_for_a_local_structural_exception(shadow, monkeypatch):
    monkeypatch.setattr(SE, "build_sidecar", lambda *a, **k: (_ for _ in ()).throw(ValueError("sintético")))

    def remote_failed(op):
        op.update(execution={"status": "FAILED", "stage": "STRUCTURAL_EVIDENCE", "error_code": "STRUCTURAL_EVIDENCE_ERROR", "error_detail": "x"},
                  judgment=None, judgment_invoked=False, structural_evidence=None)
    _transport(monkeypatch, lambda r: _ok(_remote_operation_without_sidecar(r.content, remote_failed)))
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and st.judgment is not None                               # LOCAL juzga sin evidencia estructural, como siempre
    [rec] = _records()
    assert rec["comparison"] == "RATIFIED_TECHNICAL_DIVERGENCE" and rec["error_code"] == "U3-D08"


def _remote_operation_without_sidecar(body, mutate):
    with pytest.MonkeyPatch.context() as m:
        m.setattr(SE, "build_sidecar", lambda *a, **k: None)
        return _remote_operation(body, mutate=mutate)


@pytest.mark.parametrize("local_error,ex,assessment_equal,expected", [
    ("ValueError", {"status": "FAILED", "stage": "STRUCTURAL_EVIDENCE", "error_code": "STRUCTURAL_EVIDENCE_ERROR"}, True, "RATIFIED_TECHNICAL_DIVERGENCE"),
    (None, {"status": "FAILED", "stage": "STRUCTURAL_EVIDENCE", "error_code": "STRUCTURAL_EVIDENCE_ERROR"}, True, "NOT_EVALUABLE"),   # ausencia legítima local
    ("ValueError", {"status": "FAILED", "stage": "JUDGMENT", "error_code": "X"}, True, "NOT_EVALUABLE"),                              # otra etapa
    ("ValueError", {"status": "FAILED", "stage": "STRUCTURAL_EVIDENCE", "error_code": "OTRO"}, True, "NOT_EVALUABLE"),                # otro código
    ("ValueError", {"status": "REJECTED", "stage": "STRUCTURAL_EVIDENCE", "error_code": "STRUCTURAL_EVIDENCE_ERROR"}, True, "NOT_EVALUABLE"),
    ("ValueError", {"status": "FAILED", "stage": "STRUCTURAL_EVIDENCE", "error_code": "STRUCTURAL_EVIDENCE_ERROR"}, False, "NOT_EVALUABLE"),  # evaluación distinta
])
def test_u3d08_scope_is_strict(local_error, ex, assessment_equal, expected):
    p = {"assessment_state": "ASSESSED", "x": 1}
    op = {"path": "GOVERNED", "execution": ex, "assessment": {"assessment": p if assessment_equal else {**p, "x": 2}, "meta": {"pool_signature": "s"}}}
    out = SH.compare_governed(local_profile=p, local_extensions={}, local_pool_signature="s", local_sidecar=None, local_structural_error=local_error,
                              local_judgment={"output_signature": "o"}, operation=op)
    assert out["comparison"] == expected
    if expected == "NOT_EVALUABLE":
        assert out["error_code"].startswith("REMOTE_")                                       # nunca ND, nunca MATCH


def test_legitimate_absence_of_the_sidecar_on_both_sides_is_part_of_match():
    p = {"assessment_state": "ASSESSED"}
    j = {"output_signature": "o"}
    op = _op_for(p, j, sig="s")
    out = SH.compare_governed(local_profile=p, local_extensions={}, local_pool_signature="s", local_sidecar=None, local_structural_error=None,
                              local_judgment=j, operation=op)
    assert out["comparison"] == "MATCH"
    op["structural_evidence"] = {"status": "BUILT", "sidecar": {"version": "structural-evidence/v1"}}   # remoto con sidecar, LOCAL sin él ⇒ divergencia
    assert SH.compare_governed(local_profile=p, local_extensions={}, local_pool_signature="s", local_sidecar=None, local_structural_error=None,
                               local_judgment=j, operation=op)["comparison"] == "MISMATCH"


# ─────────────────────────── HCA-3.1a: semántica estructural A–E ───────────────────────────
_SC = {"version": "structural-evidence/v1", "block_digest": "d"}


@pytest.mark.parametrize("case,local_sidecar,local_error,report,expected,code", [
    ("A ausencia legítima en ambos", None, None, {"status": "NOT_BUILT", "sidecar": None}, "MATCH", None),
    ("B equivalentes", _SC, None, {"status": "BUILT", "sidecar": dict(_SC)}, "MATCH", None),
    ("C solo remoto", None, None, {"status": "BUILT", "sidecar": dict(_SC)}, "MISMATCH", None),
    ("C solo LOCAL", _SC, None, {"status": "NOT_BUILT", "sidecar": None}, "MISMATCH", None),
    ("D excepción LOCAL + remoto sin sidecar (antes: MATCH)", None, "ValueError", {"status": "NOT_BUILT", "sidecar": None}, "NOT_EVALUABLE",
     "LOCAL_STRUCTURAL_EVIDENCE_ERROR:ValueError"),
    ("D excepción LOCAL + remoto con sidecar", None, "ValueError", {"status": "BUILT", "sidecar": dict(_SC)}, "NOT_EVALUABLE",
     "LOCAL_STRUCTURAL_EVIDENCE_ERROR:ValueError"),
    ("D reporte remoto ausente", None, None, None, "NOT_EVALUABLE", "REMOTE_STRUCTURAL_REPORT_INVALID"),
    ("D BUILT sin sidecar", None, None, {"status": "BUILT", "sidecar": None}, "NOT_EVALUABLE", "REMOTE_STRUCTURAL_REPORT_INVALID"),
    ("D NOT_BUILT con sidecar", None, None, {"status": "NOT_BUILT", "sidecar": dict(_SC)}, "NOT_EVALUABLE", "REMOTE_STRUCTURAL_REPORT_INVALID"),
])
def test_structural_semantics_a_to_e(case, local_sidecar, local_error, report, expected, code):
    p, j = {"assessment_state": "ASSESSED"}, {"output_signature": "o"}
    op = _op_for(p, j, sig="s")
    op["structural_evidence"] = report
    out = SH.compare_governed(local_profile=p, local_extensions={}, local_pool_signature="s", local_sidecar=local_sidecar, local_structural_error=local_error,
                              local_judgment=j, operation=op)
    assert (out["comparison"], out.get("error_code")) == (expected, code), case


def test_local_structural_exception_with_a_successful_remote_is_never_match_end_to_end(shadow, monkeypatch):
    """Corrección HCA-3.1a: la excepción LOCAL deja ``None`` y el remoto (SUCCEEDED) tampoco construye sidecar: antes resultaba MATCH."""
    monkeypatch.setattr(SE, "build_sidecar", lambda *a, **k: (_ for _ in ()).throw(ValueError("sintético")))
    _transport(monkeypatch, lambda r: _ok(_remote_operation_without_sidecar(r.content, None)))
    assert svc.generate(entry("Acme", ACME)).state == svc.CURRENT
    [rec] = _records()
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == "LOCAL_STRUCTURAL_EVIDENCE_ERROR:ValueError"


# ─────────────────────────── HCA-3.1a: integridad del contexto de conexiones ───────────────────────────
CONN_DIR = ("Acme", "Conexiones")


def _write_connections(root: Path, type_id="SAPS4HANAOP", host="SYNTH-HOST.invalid"):
    d = root.joinpath("pool", *CONN_DIR)
    d.mkdir(parents=True, exist_ok=True)
    (d / "conn_space_SPC.json").write_text(json.dumps([{"name": "S4PREM", "typeId": type_id, "host": host}]), encoding="utf-8")
    (d / "conn_space_SPC_S4PREM.json").write_text(json.dumps({"name": "S4PREM", "typeId": type_id, "host": host}), encoding="utf-8")


def test_connection_context_is_sent_projected_and_verified(shadow, monkeypatch):
    _write_connections(shadow)
    bodies = []
    _transport(monkeypatch, lambda r: bodies.append(json.loads(r.content)) or _ok(_remote_operation(r.content)))
    assert svc.generate(entry("Acme", ACME)).state == svc.CURRENT
    conns = {f["path"]: json.loads(base64.b64decode(f["content_b64"])) for f in bodies[0]["pool"]["files"] if "/Conexiones/" in f["path"]}
    assert conns == {"Acme/Conexiones/conn_space_SPC.json": [{"name": "S4PREM", "typeId": "SAPS4HANAOP"}],
                     "Acme/Conexiones/conn_space_SPC_S4PREM.json": {"name": "S4PREM", "typeId": "SAPS4HANAOP"}}       # proyección API-D07 (sin host)
    [rec] = _records()
    assert rec["comparison"] == "MATCH" and rec["sizes"]["connection_files"] == 2


@pytest.mark.parametrize("when", ["after_local_before_shadow", "during_local_engine"])
def test_a_typeid_change_inside_the_window_is_drift_without_traffic(shadow, monkeypatch, when):
    _write_connections(shadow)
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    if when == "after_local_before_shadow":                      # otro hilo (p. ej. actualización del Catálogo de Conexiones) reescribe la ficha
        real_run = svc._run_governed_shadow
        monkeypatch.setattr(svc, "_run_governed_shadow", lambda c: (_write_connections(shadow, type_id="OTRO_TIPO"), real_run(c)))
    else:
        real_engine = svc._engine_assess
        monkeypatch.setattr(svc, "_engine_assess", lambda *a, **k: (_write_connections(shadow, type_id="OTRO_TIPO"), real_engine(*a, **k))[1])
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and not seen
    [rec] = _records()
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == SH.CONNECTION_CONTEXT_DRIFT


def test_a_change_of_a_non_consumed_attribute_is_not_drift(shadow, monkeypatch):
    _write_connections(shadow)
    real_run = svc._run_governed_shadow
    monkeypatch.setattr(svc, "_run_governed_shadow", lambda c: (_write_connections(shadow, host="OTRO-HOST.invalid"), real_run(c)))
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    svc.generate(entry("Acme", ACME))
    [rec] = _records()
    assert rec["comparison"] == "MATCH"                          # solo name/typeId (y la forma) entran en el contexto que consume el Assessment


def test_an_unreadable_connection_context_is_not_evaluable_without_traffic(shadow, monkeypatch):
    monkeypatch.setattr(SH, "connection_context_digest", lambda *a, **k: (_ for _ in ()).throw(OSError("sintético")))
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    assert svc.generate(entry("Acme", ACME)).state == svc.CURRENT and not seen
    [rec] = _records()
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == "CONNECTION_CONTEXT_UNVERIFIABLE:OSError"


# ─────────────────────────── HCA-3.1a: aislamiento de LOCAL ante fallos de cada etapa ───────────────────────────
class _Exploding:
    def __getattr__(self, _name):
        raise RuntimeError("sintético")


@pytest.mark.parametrize("stage", ["probe", "capture", "comparator", "telemetry"])
def test_local_is_never_altered_by_a_failure_in_any_shadow_stage(env, monkeypatch, stage):
    _cfg(monkeypatch, mode="")
    e = entry("Acme", ACME)
    ref = _envelope_core(svc.generate(e))
    _cfg(monkeypatch)
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    if stage == "probe":
        monkeypatch.setattr(SH, "governed_probe", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sintético")))
    elif stage == "capture":
        real = svc._capture_governed_shadow
        monkeypatch.setattr(svc, "_capture_governed_shadow", lambda shadow, res, *a: real(shadow, _Exploding(), *a))
    elif stage == "comparator":
        monkeypatch.setattr(SH, "compare_governed", lambda **k: (_ for _ in ()).throw(RuntimeError("sintético")))
    else:
        from webapp.services import vanhaus_telemetry as TL
        monkeypatch.setattr(TL, "write", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sintético")))
    st = svc.generate(e, force=True)
    assert st.state == svc.CURRENT and st.error_code is None and _envelope_core(st) == ref
    recs = _records()
    if stage == "comparator":
        assert [r["error_code"] for r in recs] == ["COMPARISON_ERROR:RuntimeError"]
    else:
        assert recs == []


# ─────────────────────────── clasificación de resultados remotos y técnicos ───────────────────────────
def test_methodological_mismatch_reports_paths_without_values(shadow, monkeypatch):
    def mutate(op):
        op["judgment"]["judgment"]["level"] = "SINTETICO_DISTINTO"
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content, mutate=mutate)))
    svc.generate(entry("Acme", ACME))
    [rec] = _records()
    assert rec["comparison"] == "MISMATCH" and "judgment/level:changed" in rec["diff_paths"] and "SINTETICO_DISTINTO" not in json.dumps(rec)


@pytest.mark.parametrize("handler,code", [
    (lambda r: httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "ENGINE_BUSY"}}, headers={"Retry-After": "5"}), "ENGINE_BUSY:503"),
    (lambda r: httpx.Response(504, text="gateway timeout", headers={"Retry-After": "5"}), "HTTP_ERROR:504"),
    (lambda r: httpx.Response(401, json={}), "UNAUTHORIZED:401"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t")), "TIMEOUT"),
])
def test_technical_failures_are_integration_failures_without_retries_and_local_is_intact(shadow, monkeypatch, handler, code):
    seen = _transport(monkeypatch, handler)
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT and st.judgment is not None and len(seen) == 1
    [rec] = _records()
    assert rec["comparison"] == "INTEGRATION_FAILURE" and rec["error_code"] == code


def test_remote_rejected_is_not_evaluable_never_nd(shadow, monkeypatch):
    def mutate(op):
        op.update(execution={"status": "REJECTED", "stage": "REQUEST", "error_code": "INPUT_NOT_ADMITTED_FOR_PATH", "error_detail": "x"}, judgment=None)
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content, mutate=mutate)))
    svc.generate(entry("Acme", ACME))
    [rec] = _records()
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == "REMOTE_REJECTED:REQUEST:INPUT_NOT_ADMITTED_FOR_PATH"


def test_pool_drift_after_local_is_not_evaluable_without_traffic(shadow, monkeypatch):
    seen = _transport(monkeypatch, lambda r: pytest.fail("no debe haber tráfico"))
    rec = SH.after_governed(_capture(shadow, {"ruleset_version": V4, "output_signature": "o"}, pool_signature="sig-de-otra-operacion"))
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == SH.POOL_DRIFT and not seen


def test_shadow_internal_error_is_isolated_from_local(shadow, monkeypatch):
    monkeypatch.setattr(SH, "build_request_governed", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    st = svc.generate(entry("Acme", ACME))
    assert st.state == svc.CURRENT
    [rec] = _records()
    assert rec["comparison"] == "NOT_EVALUABLE" and rec["error_code"] == "POOL_UNAVAILABLE:RuntimeError"


def test_telemetry_is_minimized(shadow, monkeypatch, caplog):
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    st = svc.generate(entry("Acme", ACME))
    raw = SH_record_text()
    assert seen and seen[0].headers["Authorization"].startswith("Basic ")
    for forbidden in (VH_SECRET, "Basic ", "content_b64", "profile_json", "RAW_T", "3VF_P", "ABAPTABLES", json.dumps(st.profile)[:40]):
        assert forbidden not in raw and forbidden not in caplog.text


def SH_record_text() -> str:
    from webapp.services import vanhaus_telemetry as TL
    return TL.record_path("assessment", "GOVERNED").read_text(encoding="utf-8")
