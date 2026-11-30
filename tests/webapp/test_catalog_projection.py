"""HCA-2B — proyección institucional del Catálogo VanHaus (``catalog_projection``) y su comparador (``catalog_projection_compare``).

Sin VanHaus ni red: la respuesta ``catalog-build/v2`` de prueba se arma a partir del Markdown que el generador institucional produce en un temporal
(el generador es SOLO oráculo de comparación). La acreditación contra la operación directa de VanHaus vive bajo custodia (HCA-2B_work).
"""
from __future__ import annotations

import copy
import inspect
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from tools.catalog import generate_catalog as gc
from webapp.services import catalog_projection as P
from webapp.services import catalog_projection_compare as K

CLIENT = "Cliente_Sint"
_FM = re.compile(r"^---\n(.*?)\n---", re.S)


def _w(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload if isinstance(payload, bytes) else json.dumps(payload, indent=1).encode("utf-8"))


def _table(name):
    return {"definitions": {name: {"kind": "entity", "@EndUserText.label": name, "@DataWarehouse.repository": {"technicalType": {"#": "DWC_LOCAL_TABLE"}},
                                   "elements": {"K": {"type": "cds.String", "length": 10, "key": True}, "M": {"type": "cds.Decimal", "precision": 13, "scale": 3}}}}}


def _view(name, src, *, label=None, cube=False):
    body = {"kind": "entity", "@EndUserText.label": label or name,
            "query": {"SELECT": {"from": {"ref": [src]}, "columns": [{"ref": [src, "K"], "as": "K"}, {"ref": [src, "M"], "as": "M"}]}},
            "elements": {"K": {"type": "cds.String", "length": 10}, "M": {"type": "cds.Decimal", "precision": 13, "scale": 3}}}
    if cube:
        body.update({"@Analytics.dataCategory": {"#": "CUBE"}, "@ObjectModel.modelingPattern": {"#": "ANALYTICAL_CUBE"}})
    return {"definitions": {name: body}}


def _two_cubes(root: Path) -> Path:
    c = root / CLIENT
    _w(c / "local-tables" / "TA_VENTAS.json", _table("TA_VENTAS"))
    _w(c / "views" / "1VR_VENTAS.json", _view("1VR_VENTAS", "TA_VENTAS"))
    _w(c / "analytic-models" / "AM_VENTAS.json", _view("AM_VENTAS", "1VR_VENTAS", label="Ventas", cube=True))
    _w(c / "local-tables" / "TA_STOCK.json", _table("TA_STOCK"))
    _w(c / "views" / "1VR_STOCK.json", _view("1VR_STOCK", "TA_STOCK"))
    _w(c / "analytic-models" / "AM_STOCK.json", _view("AM_STOCK", "1VR_STOCK", label="Stock", cube=True))
    return root


def _single_cube(root: Path, client: str, label: str) -> Path:
    c = root / client
    _w(c / "local-tables" / "TA_QX.json", _table("TA_QX"))
    _w(c / "views" / "1VR_QX.json", _view("1VR_QX", "TA_QX"))
    _w(c / "analytic-models" / "AM_QX.json", _view("AM_QX", "1VR_QX", label=label, cube=True))
    return root


def _front(text: str) -> dict:
    return yaml.safe_load(_FM.match(text).group(1))


def _md(catalog: Path, client: str) -> dict:
    return {p.relative_to(catalog).as_posix(): p.read_text(encoding="utf-8") for p in sorted((catalog / client).rglob("*.md"))}


def _response(catalog: Path, client: str, *, domain_dir: str = "General", obsolete=(), pool_client: str | None = None) -> dict:
    """``catalog-response/v1`` equivalente al Markdown del generador (auto tal cual; compliance devuelto a su forma neutral v2). ``client`` es la
    carpeta de materialización (la que escribe el generador); ``pool_client`` la carpeta física del pool (``group.client_dir``), si difiere."""
    inv = {v: k for k, v in P.fitness_table().items()}
    flows = []
    for fp in sorted((catalog / client).glob("*/flujo_*.md")):
        doc = _front(fp.read_text(encoding="utf-8"))
        auto, folder = doc["auto"], fp.parent.name
        c = auto["compliance"]
        v2 = {k: ({"verdict": c["mirada_danwor"], "fitness": inv[c["apto_para"]], "hallazgos": c["hallazgos"]} if k == "compliance" else v)
              for k, v in auto.items()}
        vistas = {n: _front((fp.parent / "vistas" / f"{n}.md").read_text(encoding="utf-8"))["auto"] for n in auto["artefactos"]}
        flows.append({"client_dir": client, "folder": folder, "path": f"{client}/{folder}", "cliente": doc["manual"]["cliente"], "dominio": auto["dominio"],
                      "auto": v2, "vistas": vistas, "curation": {"flow": None, "vistas": {n: None for n in vistas}},
                      "portability": {"status": "EVALUATED" if "portabilidad_bdc" in auto else "NOT_EVALUATED", "error_code": None},
                      "pending_capabilities": []})
    group = {"client_dir": pool_client or client, "domain_dir": domain_dir, "cliente": client.replace("_", " "), "dominio": domain_dir.replace("_", " "),
             "evidence_signature": {"files": []}, "outcome": "BUILT", "flows": flows, "retired": [], "legacy_log": "x"}
    catalog_doc = {"core_version": "catalog-core/v1", "contract": "catalog-build/v2",
                   "execution": {"status": "SUCCEEDED", "stage": "BUILD", "error_code": None, "error_detail": None},
                   "groups": [group], "obsolete_outputs": [{"client_dir": client, "domain_dir": d, "proposal": "SUPERSEDED"} for d in obsolete],
                   "diagnostics": {"portability_policy": None, "pending_capabilities": []},
                   "signatures": {"evidence": "e" * 64, "result": "r" * 64, "context": "c" * 64, "policy": "p" * 64, "implementation": {"engine": "i" * 64}},
                   "provenance": {"legacy_baseline": "77eab070"}}
    op = {"operation_version": "catalog-operation/v1", "catalog_contract": "catalog-build/v2", "execution": dict(catalog_doc["execution"]),
          "admissibility": {"status": "ADMITTED", "error_code": None}, "catalog": catalog_doc}
    return {"contract": "catalog-response/v1", "execution_id": "x", "service_version": "t", "client_ref": None, "request": {}, "timings": {}, "operation": op}


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(Path(root).rglob("*")) if p.is_file()}


@pytest.fixture()
def env(tmp_path):
    pool = _two_cubes(tmp_path / "pool")
    catalog = tmp_path / "catalog"
    gc.generate_all(pool, catalog)
    return catalog


def _flow(resp):
    return resp["operation"]["catalog"]["groups"][0]["flows"][0]


# ─────────────────────────── renderer y traducción ───────────────────────────
def test_projection_reproduces_the_institutional_markdown_exactly(env):
    resp = _response(env, CLIENT)
    snap = copy.deepcopy(resp)
    res = P.project_catalog(resp, catalog_root=env)
    assert res.status == P.PROJECTED and res.outputs == _md(env, CLIENT)
    assert resp == snap                                                          # la entrada no se muta
    cmp_ = K.compare_projection(status=res.status, outputs=res.outputs, oracle=_md(env, CLIENT), proposals=res.proposals, oracle_removed=[])
    assert all(cmp_[k]["status"] == "MATCH" for k in ("technical", "methodological", "contractual", "presentation_markdown", "presentation_front_matter", "curation"))


def test_fitness_table_is_the_generator_translation():
    table = P.fitness_table()
    assert len(table) == 6 and len(set(table.values())) == 6
    src = inspect.getsource(gc.evaluate_compliance)
    for phrase in ("Reutilizable con reserva puntual — origen crudo minoritario y periférico", "Reutilizable — origen por vista estándar SAP",
                   "Reutilizable — revisar origen"):
        assert phrase in src and phrase in table.values()
    for literal in ('APTO_CANONICAL["parcial"]', "f\"{APTO_CANONICAL['buena']} (BW Bridge)\"", "f\"{APTO_CANONICAL['plena']} (atender notas menores)\""):
        assert literal in src
    assert table["CONCEPTUAL_INSPIRATION_WITH_RESERVATIONS"] == gc.APTO_CANONICAL["parcial"]
    assert table["REUSABLE_WITH_SPECIFICITY_BW_BRIDGE"] == f"{gc.APTO_CANONICAL['buena']} (BW Bridge)"
    assert table["REUSABLE_REFERENCE_MINOR_NOTES"] == f"{gc.APTO_CANONICAL['plena']} (atender notas menores)"


def test_compliance_translation_keeps_verdict_and_findings():
    comp = {"verdict": "parcial", "fitness": "CONCEPTUAL_INSPIRATION_WITH_RESERVATIONS", "hallazgos": [{"severidad": "alto", "titulo": "t", "evidencia": "e"}]}
    assert P.project_compliance(comp) == {"mirada_danwor": "parcial", "apto_para": gc.APTO_CANONICAL["parcial"], "hallazgos": comp["hallazgos"]}


# ─────────────────────────── admisibilidad ───────────────────────────
@pytest.mark.parametrize("mutate, code", [
    (lambda r: _flow(r)["auto"]["compliance"].__setitem__("fitness", "INEXISTENTE"), P.FITNESS_UNKNOWN),
    (lambda r: _flow(r)["auto"]["compliance"].__setitem__("verdict", "excelente"), P.VERDICT_UNKNOWN),
    (lambda r: r["operation"].__setitem__("catalog_contract", "catalog-build/v1"), P.CONTRACT_UNEXPECTED),
    (lambda r: r.__setitem__("contract", "otro/v1"), P.CONTRACT_UNEXPECTED),
    (lambda r: r["operation"]["execution"].__setitem__("status", "FAILED"), P.RESULT_FAILED),
    (lambda r: (r["operation"]["execution"].__setitem__("status", "REJECTED"), r["operation"]["admissibility"].__setitem__("status", "REJECTED")), P.RESULT_REJECTED),
    (lambda r: r["operation"].__setitem__("catalog", None), P.CONTRACT_UNEXPECTED),
    (lambda r: r["operation"]["catalog"]["groups"][0].__setitem__("outcome", "RARO"), P.RESULT_INVALID),
    (lambda r: _flow(r).__setitem__("path", "../fuera"), P.PATH_INVALID),
    (lambda r: _flow(r)["auto"].__setitem__("extra", 1), P.RESULT_INVALID),
    (lambda r: _flow(r)["vistas"].popitem(), P.RESULT_INVALID),
    (lambda r: _flow(r)["portability"].__setitem__("status", "NOT_EVALUATED"), P.RESULT_INVALID),          # inconsistente: hay portabilidad_bdc
    (lambda r: r["operation"]["catalog"]["obsolete_outputs"].append({"client_dir": CLIENT, "domain_dir": "..", "proposal": "SUPERSEDED"}), P.PATH_INVALID),
    (lambda r: r["operation"]["catalog"]["obsolete_outputs"].append({"client_dir": "Otro", "domain_dir": "X", "proposal": "SUPERSEDED"}), P.RESULT_INVALID),
])
def test_results_that_cannot_be_projected_are_explicit(env, mutate, code):
    resp = _response(env, CLIENT)
    mutate(resp)
    res = P.project_catalog(resp, catalog_root=env)
    assert res.status == P.NOT_PROJECTABLE and res.code == code and res.outputs == {}


def test_portability_not_evaluated_keeps_the_other_dimensions(env):
    resp = _response(env, CLIENT)
    f = _flow(resp)
    del f["auto"]["portabilidad_bdc"]
    f["portability"] = {"status": "NOT_EVALUATED", "error_code": "PORTABILITY_POLICY_UNAVAILABLE"}
    res = P.project_catalog(resp, catalog_root=env)
    assert res.status == P.PROJECTED
    flow_md = res.outputs[f"{f['path']}/flujo_{f['folder']}.md"]
    assert "portabilidad_bdc" not in _front(flow_md)["auto"] and _front(flow_md)["auto"]["compliance"]["mirada_danwor"] == f["auto"]["compliance"]["verdict"]
    assert {"code": "PORTABILITY_NOT_EVALUATED", "flow": f["path"], "error_code": "PORTABILITY_POLICY_UNAVAILABLE"} in res.diagnostics
    assert all(res.outputs[p] == _md(env, CLIENT)[p] for p in res.outputs if "/vistas/" in p)


def test_non_built_groups_are_reported_not_projected(env):
    resp = _response(env, CLIENT)
    g = resp["operation"]["catalog"]["groups"][0]
    g.update({"outcome": "RETIRED", "flows": [], "retired": [{"client_dir": CLIENT, "folder": "Ventas", "model": "AM_VENTAS"}]})
    res = P.project_catalog(resp, catalog_root=env)
    assert res.status == P.PROJECTED and res.outputs == {} and res.retired == g["retired"]
    assert {"code": "GROUP_RETIRED", "group": f"{CLIENT}/General"} in res.diagnostics


# ─────────────────────────── firmas, propuestas, efectos ───────────────────────────
def test_vanhaus_signatures_are_preserved_verbatim_and_digest_is_the_consumers(env):
    resp = _response(env, CLIENT)
    res = P.project_catalog(resp, catalog_root=env, request_digest="d" * 64, execution_id="exec-1")
    assert res.provenance["vanhaus_signatures"] == resp["operation"]["catalog"]["signatures"]
    assert res.provenance["request_digest"] == "d" * 64 and res.provenance["execution_id"] == "exec-1"
    assert re.fullmatch(r"[0-9a-f]{64}", res.representation_digest) and res.representation_digest not in json.dumps(resp)
    record = json.dumps(res.as_record(), ensure_ascii=False)
    assert "TA_VENTAS" not in record and "Cliente Sint" not in record                  # telemetría sin contenido


def test_obsolete_outputs_are_proposals_never_applied(env):
    resp = _response(env, CLIENT, obsolete=("General",))
    _w(env / CLIENT / "General" / "flujo_General.md", gc._fm({}, {"notas": "x"}).encode())
    before = _snapshot(env)
    res = P.project_catalog(resp, catalog_root=env)
    assert res.proposals == [{"client_dir": CLIENT, "domain_dir": "General", "proposal": "SUPERSEDED", "action": "NONE"}]
    assert _snapshot(env) == before                                              # nada se poda, ni manifiestos ni registros


def test_projection_never_recalculates_nor_reaches_the_network(env, monkeypatch):
    src = Path(P.__file__).read_text(encoding="utf-8")
    for forbidden in ("evaluate_compliance(", "generate_all(", "process_folder(", "load_folder(", "_infer_domain(", "evaluate_portability(", "published_lineage(",
                      "gc.render_vista", "gc.render_flujo", "_write_flow", "vanhaus_client", "httpx", "socket", "requests", "urllib"):
        assert forbidden not in src, forbidden
    resp = _response(env, CLIENT)

    def boom(*a, **k):
        raise AssertionError("evaluador invocado")
    for name in ("generate_all", "process_folder", "evaluate_compliance", "load_folder", "_infer_domain", "render_vista", "render_flujo", "_write_flow",
                 "_legacy_general_manual", "_seed_legacy_manual", "_read_manual", "published_lineage"):
        monkeypatch.setattr(gc, name, boom)
    monkeypatch.setattr("socket.socket.connect", boom)
    assert P.project_catalog(resp, catalog_root=env).status == P.PROJECTED


# ─────────────────────────── curaduría local (HCA-D06) ───────────────────────────
def test_existing_local_curation_is_preserved_and_response_curation_is_ignored(env):
    flow_md = next((env / CLIENT).glob("*/flujo_*.md"))
    flow_md.write_text(flow_md.read_text(encoding="utf-8").replace("notas_senior: ''", "notas_senior: NOTA-LOCAL"), encoding="utf-8")
    resp = _response(env, CLIENT)
    for f in resp["operation"]["catalog"]["groups"][0]["flows"]:
        f["curation"]["flow"] = {"notas_senior": "ECO-REMOTO"}
    res = P.project_catalog(resp, catalog_root=env)
    rel = flow_md.relative_to(env).as_posix()
    assert _front(res.outputs[rel])["manual"]["notas_senior"] == "NOTA-LOCAL" and res.curation[rel] == {"source": "LOCAL"}
    assert "ECO-REMOTO" not in json.dumps(res.outputs, ensure_ascii=False)
    assert any(d["code"] == "CURATION_ECHO_IGNORED" for d in res.diagnostics)


def test_new_models_have_no_curation(env, tmp_path):
    res = P.project_catalog(_response(env, CLIENT), catalog_root=tmp_path / "vacio")
    assert {v["source"] for v in res.curation.values()} == {"NONE"} and res.status == P.PROJECTED


def _migration_env(tmp_path, client, label):
    pool = _single_cube(tmp_path / "mpool", client, label)
    fresh = tmp_path / "fresh"
    gc.generate_all(pool, fresh)
    prev = tmp_path / "prev"
    _w(prev / client / "General" / "flujo_General.md", gc._fm({}, {"cliente": "x", "proyecto": "x · General", "intent_negocio": "INTENT-G"}).encode())
    _w(prev / client / "General" / "vistas" / "1VR_QX.md", gc._fm({}, {"descripcion_negocio": "DESC-G"}).encode())
    oracle = tmp_path / "oracle"
    shutil.copytree(prev, oracle)
    gc.generate_all(pool, oracle)
    return fresh, prev, oracle


def test_general_curation_migrates_to_the_single_model_like_the_generator(tmp_path):
    client = "Cliente_Mig"
    fresh, prev, oracle = _migration_env(tmp_path, client, "Qx Zeta")
    res = P.project_catalog(_response(fresh, client, obsolete=("General",)), catalog_root=prev)
    assert res.outputs == _md(oracle, client)
    flow = next(p for p in res.outputs if "/flujo_" in p)
    assert _front(res.outputs[flow])["manual"]["intent_negocio"] == "INTENT-G" and res.curation[flow] == {"source": "MIGRATED_FROM_GENERAL"}
    assert "proyecto" in _front(res.outputs[flow])["manual"] and _front(res.outputs[flow])["manual"]["proyecto"].endswith("Qx Zeta")


def test_destination_curation_wins_over_migration(tmp_path):
    client = "Cliente_Mig"
    fresh, prev, _oracle = _migration_env(tmp_path, client, "Qx Zeta")
    _w(prev / client / "Qx_Zeta" / "flujo_Qx_Zeta.md", gc._fm({}, {"intent_negocio": "PROPIO"}).encode())
    oracle = tmp_path / "oracle2"
    shutil.copytree(prev, oracle)
    gc.generate_all(tmp_path / "mpool", oracle)
    res = P.project_catalog(_response(fresh, client, obsolete=("General",)), catalog_root=prev)
    assert res.outputs == _md(oracle, client)
    assert res.curation[f"{client}/Qx_Zeta/flujo_Qx_Zeta.md"] == {"source": "LOCAL"}


def test_single_model_named_by_vocabulary_does_not_migrate(tmp_path):
    client = "Cliente_Voc"
    fresh, prev, oracle = _migration_env(tmp_path, client, "Ventas Qx")
    res = P.project_catalog(_response(fresh, client, obsolete=("General",)), catalog_root=prev)
    assert res.outputs == _md(oracle, client) and "MIGRATED_FROM_GENERAL" not in {v["source"] for v in res.curation.values()}


def test_invalid_local_curation_fails_closed(env):
    flow_md = next((env / CLIENT).glob("*/flujo_*.md"))
    resp = _response(env, CLIENT)
    flow_md.write_text("sin front-matter\n", encoding="utf-8")
    res = P.project_catalog(resp, catalog_root=env)
    assert res.status == P.NOT_PROJECTABLE and res.code == P.CURATION_INVALID and res.outputs == {}


# ─────────────────────────── materialización ───────────────────────────
def test_materialization_is_confined_to_an_explicit_empty_ephemeral_destination(env, tmp_path):
    res = P.project_catalog(_response(env, CLIENT), catalog_root=env)
    with pytest.raises(P.ProjectionError):
        P.materialize(res, env)                                                  # no vacío (el Catálogo)
    inside = env / "efimero"
    inside.mkdir()
    with pytest.raises(P.ProjectionError):
        P.materialize(res, inside, forbidden_roots=(env,))
    dest = tmp_path / "efimero"
    dest.mkdir()
    written = P.materialize(res, dest, forbidden_roots=(env,))
    assert sorted(written) == sorted(res.outputs)
    assert all((dest / p).read_bytes() == res.outputs[p].encode("utf-8") for p in written)
    with pytest.raises(P.ProjectionError):
        P.materialize(P.ProjectionResult(status=P.NOT_PROJECTABLE), tmp_path / "otro")


# ─────────────────────────── comparador ───────────────────────────
def test_comparator_levels_detect_each_kind_of_difference(env):
    res = P.project_catalog(_response(env, CLIENT), catalog_root=env)
    oracle = _md(env, CLIENT)
    flow = next(p for p in oracle if "/flujo_" in p)
    view = next(p for p in oracle if "/vistas/" in p)
    lvl = lambda o, **kw: K.compare_projection(status=P.PROJECTED, outputs=res.outputs, oracle=o, proposals=res.proposals, **kw)
    assert lvl({**oracle, flow: oracle[flow].replace("mirada_danwor: buena", "mirada_danwor: parcial")})["methodological"]["status"] == "DIFFERENT"
    apto = _front(oracle[flow])["auto"]["compliance"]["apto_para"]
    c = lvl({**oracle, flow: oracle[flow].replace(apto, "Otra frase")})
    assert c["contractual"]["status"] == "DIFFERENT" and c["methodological"]["status"] == "MATCH"
    c = lvl({**oracle, view: oracle[view].replace("notas: ''", "notas: OTRA")})
    assert c["curation"]["status"] == "DIFFERENT" and c["methodological"]["status"] == "MATCH"
    c = lvl({**oracle, view: oracle[view] + "\nextra"})
    assert c["presentation_markdown"]["status"] == "DIFFERENT" and c["presentation_front_matter"]["status"] == "MATCH"
    assert lvl(oracle, oracle_removed=[(CLIENT, "General")])["contractual"]["status"] == "DIFFERENT"
    c = lvl({k: v for k, v in oracle.items() if k != view})
    assert c["not_evaluable"]["only_projection"] == [view] and c["contractual"]["status"] == "DIFFERENT"
    assert K.compare_projection(status=P.NOT_PROJECTABLE, outputs={}, oracle=oracle)["technical"]["status"] == "NOT_PROJECTED"


# ─────────────────────────── identidad de cliente (HCA-2B.1) ───────────────────────────
def test_materialization_identity_is_the_generator_transformation():
    assert P.materialization_client("Cliente Esp") == "Cliente_Esp" == P.materialization_client("Cliente_Esp")
    assert P.materialization_client("Cliente  Doble") == "Cliente__Doble"


def _space_env(tmp_path, *, migrate: bool):
    pool = _single_cube(tmp_path / "pool", "Cliente Esp", "Qx Zeta")             # carpeta física del pool CON espacio
    fresh = tmp_path / "fresh"
    gc.generate_all(pool, fresh)                                                  # el generador materializa en Cliente_Esp
    prev = tmp_path / "prev"
    prev.mkdir()
    if migrate:
        _w(prev / "Cliente_Esp" / "General" / "flujo_General.md", gc._fm({}, {"intent_negocio": "INTENT-ESP"}).encode())
        _w(prev / "Cliente_Esp" / "General" / "vistas" / "1VR_QX.md", gc._fm({}, {"descripcion_negocio": "DESC-ESP"}).encode())
    oracle = tmp_path / "oracle"
    shutil.copytree(prev, oracle)
    gc.generate_all(pool, oracle)
    return fresh, prev, oracle


@pytest.mark.parametrize("migrate", [False, True])
def test_pool_client_with_spaces_projects_on_the_materialization_folder(tmp_path, migrate):
    fresh, prev, oracle = _space_env(tmp_path, migrate=migrate)
    resp = _response(fresh, "Cliente_Esp", pool_client="Cliente Esp", obsolete=("General",) if migrate else ())
    snap = copy.deepcopy(resp)
    res = P.project_catalog(resp, catalog_root=prev)
    assert res.status == P.PROJECTED and res.outputs == _md(oracle, "Cliente_Esp")
    assert all(p.startswith("Cliente_Esp/") for p in res.outputs) and resp == snap           # identificadores de VanHaus intactos
    assert res.provenance["vanhaus_signatures"] == resp["operation"]["catalog"]["signatures"]
    if migrate:
        assert "MIGRATED_FROM_GENERAL" in {v["source"] for v in res.curation.values()}
        assert res.proposals == [{"client_dir": "Cliente_Esp", "domain_dir": "General", "proposal": "SUPERSEDED", "action": "NONE"}]


def test_incompatible_flow_identity_is_rejected(tmp_path):
    fresh, prev, _ = _space_env(tmp_path, migrate=False)
    resp = _response(fresh, "Cliente_Esp", pool_client="Otro Cliente")
    res = P.project_catalog(resp, catalog_root=prev)
    assert res.status == P.NOT_PROJECTABLE and (res.code, res.reason) == (P.RESULT_INVALID, "FLOW_CLIENT")


def test_obsolete_in_physical_form_is_rejected(tmp_path):
    fresh, prev, _ = _space_env(tmp_path, migrate=True)
    resp = _response(fresh, "Cliente_Esp", pool_client="Cliente Esp")
    resp["operation"]["catalog"]["obsolete_outputs"] = [{"client_dir": "Cliente Esp", "domain_dir": "General", "proposal": "SUPERSEDED"}]
    res = P.project_catalog(resp, catalog_root=prev)
    assert res.status == P.NOT_PROJECTABLE and (res.code, res.reason) == (P.RESULT_INVALID, "OBSOLETE_CLIENT")


@pytest.mark.parametrize("other", ["Cliente_Esp", "cliente esp"])
def test_identity_collision_blocks_only_the_affected_materialization(env, tmp_path, other):
    fresh, prev, _ = _space_env(tmp_path, migrate=False)
    a = _response(fresh, "Cliente_Esp", pool_client="Cliente Esp")
    b = copy.deepcopy(a)
    gb = b["operation"]["catalog"]["groups"][0]
    gb["client_dir"] = other
    for f in gb["flows"]:
        f["client_dir"] = P.materialization_client(other)
        f["path"] = f"{f['client_dir']}/{f['folder']}"
    ok = _response(env, CLIENT)                                                   # un cliente NO afectado en la misma respuesta
    cat = a["operation"]["catalog"]
    cat["groups"] += [gb] + ok["operation"]["catalog"]["groups"]
    cat["obsolete_outputs"] = [{"client_dir": "Cliente_Esp", "domain_dir": "General", "proposal": "SUPERSEDED"}]
    res = P.project_catalog(a, catalog_root=prev)
    assert res.status == P.PARTIALLY_PROJECTED
    assert not any(p.casefold().startswith("cliente_esp/") for p in res.outputs)         # nada del cliente afectado: ni fusión ni sobrescritura
    assert res.outputs == P.project_catalog(_response(env, CLIENT), catalog_root=prev).outputs                 # el resto se proyecta íntegro
    assert set(p.split("/")[0] for p in res.outputs) == {CLIENT}
    diag = next(d for d in res.diagnostics if d["code"] == P.CLIENT_IDENTITY_COLLISION)
    assert diag["physical_clients"] == sorted(["Cliente Esp", other]) and res.proposals == []
    dest = tmp_path / "efimero"
    dest.mkdir()
    assert sorted(P.materialize(res, dest)) == sorted(res.outputs)
    c = K.compare_projection(status=res.status, outputs=res.outputs, oracle=_md(env, CLIENT))
    assert c["technical"]["status"] == "PARTIAL" and c["methodological"]["status"] == "MATCH"


def test_output_paths_that_differ_only_in_case_are_not_materialized(env):
    resp = _response(env, CLIENT)
    g = resp["operation"]["catalog"]["groups"][0]
    dup = copy.deepcopy(g["flows"][0])
    dup["folder"] = dup["folder"].upper() if dup["folder"] != dup["folder"].upper() else dup["folder"].lower()
    dup["path"] = f"{CLIENT}/{dup['folder']}"
    g["flows"].append(dup)
    res = P.project_catalog(resp, catalog_root=env)
    assert res.status == P.NOT_PROJECTABLE and res.code == P.OUTPUT_PATH_COLLISION and res.outputs == {}
