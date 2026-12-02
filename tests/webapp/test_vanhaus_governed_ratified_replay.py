"""Integridad metodológica del contexto ratificado que viaja al servicio en GOVERNED (HCA-D10), conservada al retirar SHADOW GOVERNED (CIS-01).

``ratified_contracts`` = ``judgment_decisions.consumed(<Juicio vigente>)``: el registro de ENTRADA de la única resolución que hizo el Hub, reinyectado SIN
PÉRDIDA. El replay con ese contexto reproduce byte a byte el Juicio persistido, y sin él no (el contexto es lo que hace posible la paridad GOVERNED).
"""
from __future__ import annotations

import copy

import pytest

from tests.webapp.test_governed_ratification_link import CLIENT, CRITICAL, NOW, gp, ratified
from tools.catalog.methodological_judgment import evaluate_judgment
from tools.catalog.methodological_judgment.engine import decision_inputs
from webapp.services import governed_decisions as gd
from webapp.services import judgment_decisions as jd

V4, V7 = "judgment-rules/v4", "judgment-rules/v7"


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
    sent = jd.consumed(persisted)                                                       # exactamente lo que envía assessment_remote.execute
    assert len(sent) == len(CRITICAL) and decision_inputs(sent) == persisted["decision_inputs"]
    if scoped:
        assert all(i.get("applies_to") for i in sent)
    replay = evaluate_judgment(copy.deepcopy(p), ruleset=rs, ratified_contracts=sent)    # lo que hará el servicio con lo enviado
    assert replay == persisted and replay["output_signature"] == persisted["output_signature"]


def test_the_ratified_context_is_what_makes_governed_parity_possible():
    p, persisted = _ratified_world(V4)
    with_ctx = evaluate_judgment(copy.deepcopy(p), ruleset=V4, ratified_contracts=jd.consumed(persisted))
    without = evaluate_judgment(copy.deepcopy(p), ruleset=V4, ratified_contracts=[])
    assert with_ctx == persisted
    assert without["output_signature"] != persisted["output_signature"]
