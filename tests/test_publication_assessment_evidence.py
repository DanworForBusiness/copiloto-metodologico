"""Evidencia del Assessment al publicar: solo capturas CLI acreditadas. Caso: dos modelos comparten una dimensión y el cliente tiene además archivos de
SharePoint. Unidad y motor reales; tenant simulado; sin red."""
from __future__ import annotations

import json

from tests.publication_fakes import CLIENT, SPACE, view
from tests.publication_fixtures import ctx  # noqa: F401
from tests.test_republication_assessment import AM_A, AM_B, both, entry_of, env_bytes, env_of, pub, world  # noqa: F401
from webapp.services import assessment_service as assess
from webapp.services import catalog_cli_pool as CLI
from webapp.services import datasphere_publication_service as pubsvc


def _change_shared(w):
    w.tenant.put(SPACE, "views", "1VR_DIM_PROD", view("1VR_DIM_PROD", ["RAW_PROD"], cols=("A", "B", "D_NUEVA")))


def _sharepoint(w, rel, doc):
    path = w.pool / CLIENT / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    manifest = w.pool / ".download_manifest"
    data = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}
    data.setdefault("folder", {})[f"{CLIENT}/{rel}"] = "etag"
    manifest.write_text(json.dumps(data), encoding="utf-8")


def _uncapture(w, am, name):
    """``name`` deja de constar en la captura de ``am``: el archivo sigue en el pool, sin procedencia CLI."""
    for path in (w.catalog / ".lineage_runs" / CLIENT).rglob("lineage-manifest.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if any(o["technical_name"] == am for o in doc["objects"]):
            doc["objects"] = [o for o in doc["objects"] if o["technical_name"] != name]
            path.write_text(json.dumps(doc), encoding="utf-8")


def _spy(monkeypatch):
    """(modelo, archivos) de cada evaluación, en el punto común a VanHaus y al motor local."""
    seen, real = [], assess._remote_regeneration
    monkeypatch.setattr(assess, "_remote_regeneration", lambda res, prev: seen.append(
        (res.terminal_am, {p.relative_to(res.pool_root).as_posix() for p in res.pool_root.rglob("*") if p.is_file()})) or real(res, prev))
    return seen


def test_a_shared_dependency_reevaluates_both_models_only_with_cli_evidence(world, monkeypatch):  # noqa: F811
    _sharepoint(world, "VD_AJENA_9f.json", view("VD_AJENA", ["1VR_DIM_PROD"]))
    both(world)
    _change_shared(world)
    seen = _spy(monkeypatch)
    res, _ = pub(world, AM_A)
    assert res.ok and sorted(res.applied["assessment"]["regenerated"]) == [AM_A, AM_B] and not res.applied["assessment"]["pending"]
    assert [am for am, _f in seen] == [AM_A, AM_B] and all(files and not [f for f in files if "AJENA" in f] for _am, files in seen)
    for am in (AM_A, AM_B):
        st, env = assess.status_for_entry(entry_of(world, am)), env_of(am)
        assert st.state == assess.CURRENT and not st.pool_drift
        assert env["input_pool_signature"] == env["profile_json"]["scope"]["pool_signature"] != env["published_pool_signature"]


def test_a_dependent_without_accredited_evidence_stays_pending_and_is_never_sent(world, monkeypatch):  # noqa: F811
    both(world)
    _uncapture(world, AM_B, "3VF_OT")
    before = env_bytes(world, AM_B)
    _change_shared(world)
    seen = _spy(monkeypatch)
    res, lines = pub(world, AM_A)
    summary = res.applied["assessment"]
    assert res.ok and summary["regenerated"] == [AM_A] and summary["pending"] == [AM_B]
    assert [am for am, _f in seen] == [AM_A] and env_bytes(world, AM_B) == before                  # ni se envía ni se pisa
    assert assess.status_for_entry(entry_of(world, AM_B)).state == assess.STALE                    # y no se presenta como vigente
    assert any("[PENDIENTE]" in line and AM_B in line and "3VF_OT" in line for line in lines)
    assert AM_B in pubsvc.pending_note(summary) and "conserva el anterior" in pubsvc.pending_note(summary)
    again, _ = pub(world, AM_A)                                                                    # repetir no reevalúa nada ni insiste con el pendiente
    assert again.ok and len(seen) == 1 and env_bytes(world, AM_B) == before
    fixed, _ = pub(world, AM_B)                                                                    # publicarlo lo resuelve
    assert fixed.error_code in (None, "CLEANUP_DEFERRED")                                          # la prueba editó el manifiesto: solo se difiere la limpieza
    assert [am for am, _f in seen] == [AM_A, AM_B] and assess.status_for_entry(entry_of(world, AM_B)).state == assess.CURRENT


def test_the_published_model_is_blocked_before_anything_is_requested(world, monkeypatch):  # noqa: F811
    both(world)
    before, seen = {am: env_bytes(world, am) for am in (AM_A, AM_B)}, _spy(monkeypatch)
    disk = world.digest()
    _change_shared(world)
    monkeypatch.setattr(CLI.Accredited, "problem", lambda self, model: f"{model} usa una definición sin captura CLI")
    monkeypatch.setattr(CLI, "_generate", lambda *_a: (_ for _ in ()).throw(AssertionError("no debe solicitarse el Catálogo")))
    res, _ = pub(world, AM_A)
    assert not res.ok and res.error_code == "SOURCE_NOT_CAPTURED" and not seen
    assert {am: env_bytes(world, am) for am in before} == before and world.digest() == disk


def test_a_connection_known_only_from_sharepoint_does_not_accredit_a_model(world):  # noqa: F811
    world.tenant.put(SPACE, "remote-tables", "RAW_OT", {"definitions": {"RAW_OT": {"kind": "entity", "elements": {c: {"type": "cds.String"} for c in ("A", "B", "M")},
        "@DataWarehouse.remote.connection": "SSFF", "@DataWarehouse.remote.entity": "EmpJob"}}})
    world.tenant.drop(SPACE, "local-tables", "RAW_OT")
    both(world)
    ficha = {"name": "SSFF", "typeId": "SAPSF"}
    _sharepoint(world, "Conexiones/conn_space_PROD_SSFF.json", ficha)
    evidence = CLI.Accredited(world.pool, world.catalog, CLIENT)
    assert "SSFF" in (evidence.problem(AM_B) or "") and evidence.problem(AM_A) is None and not evidence.connections
    from webapp.services import connectivity_catalog_update as ccu
    (world.pool / ccu.LEDGER).write_text(json.dumps({"rels": [f"{CLIENT}/Conexiones/conn_space_PROD_SSFF.json"]}), encoding="utf-8")   # leída del tenant
    assert CLI.Accredited(world.pool, world.catalog, CLIENT).problem(AM_B) is None


def test_recovering_an_interrupted_publication_keeps_the_stored_result(monkeypatch):
    """Sin contexto (recuperación en el arranque) la versión pudo haberse deshecho: no falla y no descarta el resultado ya consumido."""
    from webapp.services import catalog_remote, republication_stage
    released = []
    monkeypatch.setattr(catalog_remote, "release_results", lambda client=None: released.append(client))
    republication_stage.AssessmentStage().finished(None)
    assert released == []
