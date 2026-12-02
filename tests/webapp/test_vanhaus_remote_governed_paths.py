"""HCA-4/6B — REMOTE en la ACTUALIZACIÓN GOBERNADA (``_regenerate_core`` y variantes del Hub) y en la REGENERACIÓN PARA PUBLICACIÓN (``prepare_regeneration``).

Evidencia sintética y transporte/ejecución SIMULADOS. En REMOTE el motor LOCAL no corre (``_engine_assess`` / ``_structural_for`` / ``evaluate_judgment``
fallan si se invocan); el Hub conserva gobierno (decisiones consumidas, abstenciones, clasificaciones, reglas de reemplazo) y no escribe nada en memoria.
"""
from __future__ import annotations

import copy
import json

import httpx
import pytest

from tests.webapp.test_assessment_service import ACME, entry
from tests.webapp.test_governed_update_replay import _stale_candidate, core  # noqa: F401
from tests.webapp.test_assessment_decision_replay import world  # noqa: F401
from tests.webapp.test_vanhaus_governed_remote import _forbid_local_engine, _remote_cfg
from tests.webapp.test_vanhaus_governed_shadow import V7, _ok, _remote_operation, _ruleset, _transport, env  # noqa: F401
from tools.catalog import publication_txn
from webapp.services import assessment_remote as RM
from webapp.services import assessment_service as svc
from webapp.services import judgment_decisions as jd


def _forbid_all_local(monkeypatch):
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"motor LOCAL invocado en REMOTE: {name}")
        return f
    for name in ("_engine_assess", "_structural_for", "evaluate_judgment"):
        monkeypatch.setattr(svc, name, boom(name))
    return calls


def _remote_world(core, monkeypatch, judgment, *, ratified=None, fail=None):
    """REMOTE activo para el caso + ``assessment_remote.execute`` simulado con el resultado VALIDADO que devolvería VanHaus."""
    doc = {**core.state["doc"], "assessment_state": "ASSESSED", "scope": {**(core.state["doc"].get("scope") or {}), "pool_signature": "sig"}}
    prev = core.state["previous"]
    sent = []
    monkeypatch.setattr(svc, "_governed_remote_probe", lambda res: {"fallback": "NONE", "excluded": None})

    def fake_execute(res, am, previous, *, probe_info, transport=None, connection_spaces=None, allow_write_lock=False):
        sent.append({"am": am, "previous": previous is prev, "allow_write_lock": allow_write_lock})
        if fail:
            raise fail
        consumed = jd.consumed((previous or {}).get("judgment"))
        return RM.RemoteGoverned(state="ASSESSED", profile=copy.deepcopy(doc), meta={}, judgment=copy.deepcopy(judgment), sidecar=None,
                                 pool_signature="sig", carried={k: previous[k] for k in svc._SIBLINGS_CARRIED if previous.get(k) is not None},
                                 provenance={"contract": RM.PROVENANCE_CONTRACT, "executor": RM.EXECUTOR_REMOTE, "execution_id": "exec-x",
                                             "ruleset": (judgment or {}).get("ruleset_version")},
                                 ratified=list(consumed if ratified is None else ratified))
    monkeypatch.setattr(RM, "execute", fake_execute)
    return sent


# ═══════════════════════════ C: actualización gobernada ═══════════════════════════
def test_governed_update_replay_runs_remote_and_keeps_hub_governance(core, monkeypatch):
    local = svc.regenerate_current_evidence_replay(core.entry)                        # referencia LOCAL (mismas decisiones consumidas)
    sent = _remote_world(core, monkeypatch, local.envelope["judgment"])
    calls = _forbid_all_local(monkeypatch)
    cand = svc.regenerate_current_evidence_replay(core.entry)
    assert calls == [] and sent == [{"am": "AM_X", "previous": True, "allow_write_lock": True}]
    assert cand.envelope["judgment"] == local.envelope["judgment"] and cand.notes == local.notes          # mismo Juicio y mismo plan proyectado
    assert [i["event_id"] for i in jd.consumed(cand.envelope["judgment"])] == [i["event_id"] for i in jd.consumed(core.world.persisted)]
    assert (cand.envelope["domain_classification"], cand.envelope["business_classification"]) == ({"d": 1}, {"b": 1})   # hermanos del Hub intactos
    assert cand.envelope["previous_judgment"] == core.world.previous["previous_judgment"]
    assert cand.envelope["execution_provenance"]["executor"] == "VANHAUS_REMOTE"


@pytest.mark.parametrize("fail,code", [(RM.RemoteFailure("HTTP_ERROR:504"), "REMOTE_HTTP_ERROR:504"),
                                       (RM.RemoteFailure("ENGINE_BUSY:503"), "REMOTE_ENGINE_BUSY:503"),
                                       (svc.ReplacementAbstained("RATIFICATION_NOT_ACTIVE"), "RATIFICATION_NOT_ACTIVE")])
def test_governed_update_remote_failure_or_abstention_writes_nothing(core, monkeypatch, fail, code):
    _remote_world(core, monkeypatch, None, fail=fail)
    calls = _forbid_all_local(monkeypatch)
    with pytest.raises(svc.EnrichmentError) as e:
        svc.regenerate_current_evidence_replay(core.entry)
    assert e.value.code == code and calls == []                                       # `_store_envelope` del fixture falla si se escribe


def test_a_remote_judgment_for_another_profile_is_rejected(core, monkeypatch):
    local = svc.regenerate_current_evidence_replay(core.entry)
    _remote_world(core, monkeypatch, local.envelope["judgment"])
    real = svc._artifact_signature
    monkeypatch.setattr(svc, "_artifact_signature", lambda p: real(p) if svc._REMOTE_JUDGMENT.get() is None else "otro-perfil")
    _forbid_all_local(monkeypatch)
    with pytest.raises(svc.EnrichmentError) as e:
        svc.regenerate_current_evidence_replay(core.entry)
    assert e.value.code in ("REMOTE_PROFILE_MISMATCH", "REMOTE_LOCAL_DERIVATION_REQUIRED")


def test_migration_hooks_use_the_remote_replay_or_fail_explicitly(core, monkeypatch):
    doc, prev = core.state["doc"], core.state["previous"]
    local = svc._derive_judgment(doc, jd.consumed(prev["judgment"]))
    consumed = jd.consumed(prev["judgment"])
    _forbid_all_local(monkeypatch)
    tokens = (svc._REMOTE_JUDGMENT.set({"artifact_signature": svc._artifact_signature(doc), "judgment": local, "carried": {}, "ratified": consumed,
                                        "ruleset": local["ruleset_version"]}), svc._REMOTE_SCOPE.set(True))
    try:
        overrides, _notes = svc._harmonization_envelope_hook(doc, prev)               # misma derivación que ejecutó VanHaus ⇒ el Juicio remoto
        assert overrides["judgment"] == local
        with pytest.raises(svc.RemoteLocalDerivation):                                # cualquier otra derivación (p. ej. sin decisiones) ⇒ fallo explícito
            svc._derive_judgment(doc)
    finally:
        svc._REMOTE_JUDGMENT.reset(tokens[0])
        svc._REMOTE_SCOPE.reset(tokens[1])


def test_stale_migration_candidate_from_remote_is_not_rederived_locally(core, monkeypatch):
    replayed = svc._derive_judgment(core.state["doc"], jd.consumed(core.world.persisted))
    cand = _stale_candidate(core, replayed)
    cand.envelope["execution_provenance"] = {"executor": "VANHAUS_REMOTE"}
    monkeypatch.setattr(svc, "regenerate_stale_evidence", lambda e, m: cand)
    calls = _forbid_all_local(monkeypatch)
    out = svc.regenerate_stale_evidence_replay(core.entry, "evidence_source_application_api_v6")
    assert calls == [] and out.envelope["judgment"] is replayed and out.envelope["previous_judgment"] == core.world.previous["previous_judgment"]


# ═══════════════════════════ D: regeneración para publicación ═══════════════════════════
def _core_env(env_doc):
    return {k: env_doc.get(k) for k in ("profile_json", "judgment", "structural_evidence", "input_pool_signature", "assessment_artifact_signature",
                                        "status", "review_evidence", "domain_classification", "business_classification", "closure_signature")}


def test_publication_preparation_runs_remote_under_the_writer_lock_and_writes_nothing(env, monkeypatch):
    _ruleset(monkeypatch, V7)
    from tests.webapp.test_vanhaus_governed_shadow import _cfg
    _cfg(monkeypatch, mode="")
    e = entry("Acme", ACME)
    local = svc.prepare_regeneration(e)
    _remote_cfg(monkeypatch)
    bodies = []
    seen = _transport(monkeypatch, lambda r: bodies.append(r.content) or _ok(_remote_operation(r.content)))
    calls = _forbid_local_engine(monkeypatch)
    with publication_txn.writer_lock(5):                                              # la unidad de publicación retiene el lock
        prep = svc.prepare_regeneration(e)
    assert len(seen) == 1 and calls == [] and not svc.governed_path("Acme", "4AM_ACME").exists()
    assert _core_env(prep.envelope) == _core_env(local.envelope)                       # mismo candidato que LOCAL
    assert prep.envelope["execution_provenance"]["executor"] == "VANHAUS_REMOTE" and prep.action == local.action
    assert json.loads(bodies[0])["path"] == "GOVERNED"


@pytest.mark.parametrize("handler,code", [
    (lambda r: httpx.Response(504, text="x", headers={"Retry-After": "5"}), "REMOTE_HTTP_ERROR:504"),
    (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("t")), "REMOTE_TIMEOUT"),
])
def test_publication_preparation_failure_rolls_back_without_writing(env, monkeypatch, handler, code):
    _remote_cfg(monkeypatch)
    seen = _transport(monkeypatch, handler)
    calls = _forbid_local_engine(monkeypatch)
    with pytest.raises(svc.PrepareError) as e:
        svc.prepare_regeneration(entry("Acme", ACME))
    assert e.value.code == code and len(seen) == 1 and calls == [] and not svc.governed_path("Acme", "4AM_ACME").exists()


def test_publication_preparation_abstains_before_traffic_during_a_ruleset_activation(env, monkeypatch):
    from tests.webapp.test_vanhaus_governed_shadow import _cfg
    _cfg(monkeypatch, mode="")
    e = entry("Acme", ACME)
    svc.generate(e)
    env_doc = svc._load_envelope("Acme", "4AM_ACME")
    svc._store_envelope({**env_doc, "judgment_candidate": {"synthetic": True}})
    _remote_cfg(monkeypatch)
    seen = _transport(monkeypatch, lambda r: pytest.fail("sin tráfico"))
    with pytest.raises(svc.PrepareError) as exc:
        svc.prepare_regeneration(e)
    assert exc.value.code == "RULESET_ACTIVATION_IN_PROGRESS" and not seen
