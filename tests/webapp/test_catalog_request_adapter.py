"""HCA-2A — Adaptador de entrada del Catálogo hacia VanHaus (``catalog-request/v1``). Evidencia y contexto SINTÉTICOS en ``tmp_path``: sin red, sin
pools reales, sin catálogo institucional. La paridad de selección se acredita con el generador institucional (``generate_all``) sobre el pool
original y sobre el pool reconstruido desde el request: mismas salidas.
"""
from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import shutil
from pathlib import Path

import httpx
import pytest

from tools.catalog import catalog_retirement as CR
from tools.catalog import generate_catalog as gc
from webapp.services import catalog_request_adapter as A
from webapp.services import vanhaus_client as vh

CLIENT = "Cliente_Sint"


# ─────────────────────────── fixtures sintéticos ───────────────────────────
def _w(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload if isinstance(payload, bytes) else json.dumps(payload, indent=1).encode("utf-8"))


def _table(name):
    return {"definitions": {name: {"kind": "entity", "@EndUserText.label": name,
                                   "@DataWarehouse.repository": {"technicalType": {"#": "DWC_LOCAL_TABLE"}},
                                   "elements": {"K": {"type": "cds.String", "length": 10, "key": True}, "M": {"type": "cds.Decimal", "precision": 13, "scale": 3}}}}}


def _view(name, src, *, label=None, cube=False):
    body = {"kind": "entity", "@EndUserText.label": label or name,
            "query": {"SELECT": {"from": {"ref": [src]}, "columns": [{"ref": [src, "K"], "as": "K"}, {"ref": [src, "M"], "as": "M"}]}},
            "elements": {"K": {"type": "cds.String", "length": 10}, "M": {"type": "cds.Decimal", "precision": 13, "scale": 3}}}
    if cube:
        body.update({"@Analytics.dataCategory": {"#": "CUBE"}, "@ObjectModel.modelingPattern": {"#": "ANALYTICAL_CUBE"}})
    return {"definitions": {name: body}}


def _pool(root: Path, client: str = CLIENT) -> Path:
    c = root / client
    _w(c / "local-tables" / "TA_VENTAS.json", _table("TA_VENTAS"))
    _w(c / "views" / "1VR_VENTAS.json", _view("1VR_VENTAS", "TA_VENTAS"))
    _w(c / "views" / "1VR_VENTAS.txt", b"SELECT K, M FROM TA_VENTAS\r\n")                 # SQL preview: bytes exactos (CRLF incluido)
    _w(c / "analytic-models" / "AM_VENTAS.json", _view("AM_VENTAS", "1VR_VENTAS", label="Ventas", cube=True))
    _w(c / "local-tables" / "TA_STOCK.json", _table("TA_STOCK"))
    _w(c / "views" / "1VR_STOCK.json", _view("1VR_STOCK", "TA_STOCK"))
    _w(c / "analytic-models" / "AM_STOCK.json", _view("AM_STOCK", "1VR_STOCK", label="Stock", cube=True))
    # ruido que el Catálogo NO lee (mismas exclusiones que el generador)
    _w(c / "Conexiones" / "conn_space_SP.json", [{"name": "S4", "typeId": "SAPS4HANAOP", "host": "SYNTH-HOST.invalid"}])
    _w(c / "Seguridad" / "matriz.json", {"roles": ["SYNTH"]})
    _w(c / "Espacios" / "SP.json", {"space": "SP"})
    _w(c / "CDS" / "x.json", {"cds": 1})
    _w(c / "APIs" / "api.json", {"api": 1})
    _w(c / "02. Data Products" / "dp.json", {"dp": 1})
    _w(c / "README.md", b"# notas")
    _w(c / "views" / "1VR_VENTAS.json.bak", b"{}")
    _w(c / "Huerfano" / "solo.txt", b"SELECT 1")                                             # .txt sin grupo .json
    _w(root / "Otro_Cliente" / "views" / "1VR_OTRO.json", _view("1VR_OTRO", "TA_OTRO"))     # fuera de alcance: no se lee
    return root


def _catalog(tmp: Path, pool: Path) -> Path:
    out = tmp / "catalog"
    gc.generate_all(pool, out)
    return out


def _decode(build) -> dict:
    return json.loads(build.body)


def _snapshot(*roots: Path) -> dict:
    return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for r in roots for p in sorted(Path(r).rglob("*")) if p.is_file()}


@pytest.fixture()
def env(tmp_path):
    pool = _pool(tmp_path / "pool")
    return pool, _catalog(tmp_path, pool)


# ─────────────────────────── contrato, determinismo, bytes ───────────────────────────
def test_builds_a_valid_deterministic_catalog_request(env):
    pool, catalog = env
    a = A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], client_ref="hca2a-synth")
    b = A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], client_ref="hca2a-synth")
    assert a.body == b.body and a.digest == b.digest == hashlib.sha256(a.body).hexdigest()
    doc = _decode(a)
    vh.check_catalog_request(doc)                                                           # forma de catalog-request/v1 (HCA-1)
    assert set(doc) == {"contract", "pool", "context", "client_ref"} and doc["contract"] == "catalog-request/v1"
    assert set(doc["context"]) == {"governed_names", "curation", "previous_outputs", "retired", "reactivate", "only_clients"}
    assert doc["context"]["only_clients"] == [CLIENT] and doc["context"]["curation"] is None
    paths = [f["path"] for f in doc["pool"]["files"]]
    assert paths == sorted(paths) and all(p.startswith(f"{CLIENT}/") and ".." not in p and not p.startswith("/") for p in paths)


def test_included_files_are_byte_exact(env):
    pool, catalog = env
    doc = _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT]))
    for f in doc["pool"]["files"]:
        assert base64.b64decode(f["content_b64"], validate=True) == (pool / f["path"]).read_bytes()
    assert base64.b64decode(next(f for f in doc["pool"]["files"] if f["path"].endswith(".txt"))["content_b64"]).endswith(b"\r\n")


def test_selection_is_exactly_the_catalog_evidence_and_excludes_irrelevant_folders(env):
    pool, catalog = env
    build = A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    paths = {f["path"] for f in _decode(build)["pool"]["files"]}
    assert paths == {f"{CLIENT}/local-tables/TA_VENTAS.json", f"{CLIENT}/views/1VR_VENTAS.json", f"{CLIENT}/views/1VR_VENTAS.txt",
                     f"{CLIENT}/analytic-models/AM_VENTAS.json", f"{CLIENT}/local-tables/TA_STOCK.json", f"{CLIENT}/views/1VR_STOCK.json",
                     f"{CLIENT}/analytic-models/AM_STOCK.json"}
    assert build.counters["excluded"] == {"ignored_dir": 6, "no_client_domain": 0, "other_extension": 2, "txt_without_group": 1}
    assert not any(k in json.dumps(_decode(build)) for k in ("SYNTH-HOST", "Otro_Cliente", "matriz", "conn_space"))


def test_minimization_does_not_change_the_local_catalog(env, tmp_path):
    """Paridad: el generador institucional produce EXACTAMENTE las mismas salidas sobre el pool reconstruido desde el request."""
    pool, catalog = env
    rebuilt = tmp_path / "rebuilt"
    for f in _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT]))["pool"]["files"]:
        _w(rebuilt / f["path"], base64.b64decode(f["content_b64"]))
    out_a, out_b = tmp_path / "out_a", tmp_path / "out_b"
    only = shutil.copytree(pool, tmp_path / "only_client", ignore=lambda d, names: [n for n in names if Path(d) == pool and n != CLIENT])
    gc.generate_all(only, out_a)
    gc.generate_all(rebuilt, out_b)
    md = lambda root: {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*.md"))}
    assert md(out_a) == md(out_b) and len(md(out_a)) >= 4


def test_client_dir_with_spaces_maps_to_the_generator_key(tmp_path):
    pool = _pool(tmp_path / "pool", client="Cliente Sint")
    doc = _decode(A.build_catalog_request(pool_root=pool, catalog_root=tmp_path / "none", only_clients=["Cliente_Sint"]))
    assert doc["context"]["only_clients"] == ["Cliente_Sint"] and all(f["path"].startswith("Cliente Sint/") for f in doc["pool"]["files"])


def test_out_of_scope_clients_are_never_read_nor_walked(env, monkeypatch):
    pool, catalog = env
    walked, read = [], []
    real_walk, real_read = os.walk, Path.read_bytes
    monkeypatch.setattr(A.os, "walk", lambda top, **kw: (walked.append(Path(top).name), real_walk(top, **kw))[1])
    monkeypatch.setattr(Path, "read_bytes", lambda self: (read.append(self.as_posix()), real_read(self))[1])
    A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    assert walked == [CLIENT] and not any("Otro_Cliente" in p for p in read)


# ─────────────────────────── alcance y parámetros ───────────────────────────
@pytest.mark.parametrize("clients,reason", [([], None), (["Cliente_Sint", "Cliente_Sint"], None), (["../x"], None), ([".retired"], None),
                                            (["Cliente Sint"], "CLIENT_DIR_FORM")])
def test_invalid_scope(env, clients, reason):
    pool, catalog = env
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=clients)
    assert (e.value.code, e.value.reason) == (A.SCOPE_INVALID, reason)


def test_client_not_in_pool_blocks(env):
    pool, catalog = env
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT, "Inexistente"])
    assert e.value.code == A.SCOPE_CLIENT_NOT_IN_POOL and "Inexistente" not in str(e.value)


def test_missing_pool_root_blocks(tmp_path):
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=tmp_path / "nope", catalog_root=tmp_path, only_clients=[CLIENT])
    assert e.value.code == A.EVIDENCE_ROOT_INVALID


@pytest.mark.parametrize("kw,code", [({"reactivate": [""]}, A.REACTIVATE_INVALID), ({"reactivate": [" AM"]}, A.REACTIVATE_INVALID),
                                     ({"client_ref": "no válido"}, A.CLIENT_REF_INVALID), ({"client_ref": "x" * 65}, A.CLIENT_REF_INVALID),
                                     ({"curation_policy": "PARTIAL"}, A.CURATION_POLICY_INVALID), ({"curation_policy": "FULL"}, A.CURATION_POLICY_INVALID)])
def test_invalid_parameters(env, kw, code):
    pool, catalog = env
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], **kw)
    assert e.value.code == code


def test_reactivate_is_explicit_sorted_and_deduplicated(env):
    pool, catalog = env
    doc = _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], reactivate=["AM_VENTAS", "AM_STOCK", "AM_VENTAS"]))
    assert doc["context"]["reactivate"] == ["AM_STOCK", "AM_VENTAS"]


# ─────────────────────────── límites ───────────────────────────
@pytest.mark.parametrize("kw,reason", [({"max_files": 3}, "TOO_MANY_FILES"), ({"max_file_bytes": 50}, "FILE_TOO_LARGE"),
                                       ({"max_body_bytes": 100}, "BODY_TOO_LARGE_ESTIMATED")])
def test_limits_are_checked_before_reading(env, monkeypatch, kw, reason):
    pool, catalog = env
    monkeypatch.setattr(Path, "read_bytes", lambda self: pytest.fail("no debe leer"))
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], **kw)
    assert (e.value.code, e.value.reason) == (A.LIMIT_EXCEEDED, reason)


def test_serialized_body_limit_is_checked_after_building(env):
    pool, catalog = env
    full = A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    files_b64 = sum(len(f["content_b64"]) for f in _decode(full)["pool"]["files"])
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], max_body_bytes=files_b64 + 10)
    assert (e.value.code, e.value.reason) == (A.LIMIT_EXCEEDED, "BODY_TOO_LARGE")


# ─────────────────────────── governed_names ───────────────────────────
def _manifest(catalog: Path, run: str, objects, *, replaces=True, client=CLIENT):
    _w(catalog / ".lineage_runs" / client / run / "lineage-manifest.json",
       {"objects": objects, **({"replaces": {"space": "SP_ANTERIOR"}} if replaces else {})})


def test_governed_names_match_the_generator_including_precedence(env):
    pool, catalog = env
    _manifest(catalog, "run_1", [{"technical_name": "1VR_VENTAS", "object_type": "views", "sha256": "1" * 64}])
    _manifest(catalog, "run_2", [{"technical_name": "1VR_VENTAS", "object_type": "views", "sha256": "2" * 64},
                                 {"technical_name": "TA_STOCK", "object_type": "local-tables", "sha256": "3" * 64}])
    _manifest(catalog, "run_3", [{"technical_name": "AM_STOCK", "object_type": "analytic-models", "sha256": "4" * 64}], replaces=False)
    doc = _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT]))
    expected = {k: list(v) for k, v in gc._governed_names(catalog, CLIENT).items()}
    assert doc["context"]["governed_names"] == {CLIENT: expected}
    assert expected["1VR_VENTAS"] == ["views", "2" * 64] and "AM_STOCK" not in expected


def test_absent_governed_context_is_legitimate(env):
    pool, catalog = env
    assert _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT]))["context"]["governed_names"] is None


@pytest.mark.parametrize("payload,code,reason", [(b"{no json", A.GOVERNED_CONTEXT_INVALID, "MANIFEST_NOT_JSON"),
                                                 (b"[1]", A.GOVERNED_CONTEXT_INVALID, "MANIFEST_NOT_OBJECT"),
                                                 (json.dumps({"replaces": {}, "objects": {"x": 1}}).encode(), A.GOVERNED_CONTEXT_INVALID, "OBJECTS_NOT_LIST"),
                                                 (json.dumps({"replaces": {}, "objects": [{"technical_name": "X"}]}).encode(), A.GOVERNED_CONTEXT_INVALID, "OBJECT_ENTRY")])
def test_unreadable_or_malformed_governed_context_blocks_instead_of_being_absent(env, payload, code, reason):
    pool, catalog = env
    _w(catalog / ".lineage_runs" / CLIENT / "run_x" / "lineage-manifest.json", payload)
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    assert (e.value.code, e.value.reason) == (code, reason)


# ─────────────────────────── previous_outputs y curaduría ───────────────────────────
def test_previous_outputs_are_the_existing_flow_and_view_markdown_of_the_scope(env):
    pool, catalog = env
    gc.generate_all(_pool(pool.parent / "pool_otro", client="Otro_Cliente"), catalog, only_clients={"Otro_Cliente"})   # otro cliente: fuera de alcance
    _w(catalog / CLIENT / "README.md", b"# fuera")
    _w(catalog / CLIENT / "Ventas" / "notas.md", b"# fuera")
    outputs = _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT]))["context"]["previous_outputs"]
    expected = sorted(p.relative_to(catalog).as_posix() for p in (catalog / CLIENT).rglob("*.md")
                      if p.name.startswith("flujo_") or p.parent.name == "vistas")
    assert outputs == expected and len(outputs) >= 4
    assert all(o.startswith(f"{CLIENT}/") for o in outputs) and f"{CLIENT}/README.md" not in outputs and f"{CLIENT}/Ventas/notas.md" not in outputs


def test_curation_is_withheld_by_default_and_declared(env):
    pool, catalog = env
    b = A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    assert _decode(b)["context"]["curation"] is None and b.context["curation_policy"] == "OMIT"
    assert b.diagnostics == [{"code": "CURATION_WITHHELD", "outputs": b.context["previous_outputs"]}]


def test_full_curation_is_explicit_and_equals_the_generator_reading(env):
    pool, catalog = env
    flow = next((catalog / CLIENT).rglob("flujo_*.md"))
    import re
    text, n = re.subn(r"(?m)^(\s*)notas_senior: .*$", r"\1notas_senior: NOTA-SINTETICA", flow.read_text(encoding="utf-8"))
    assert n == 1
    flow.write_text(text, encoding="utf-8")
    doc = _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], curation_policy="FULL", allow_full_curation=True))
    cur = doc["context"]["curation"]
    expected = {o: gc._read_manual(catalog / o) for o in doc["context"]["previous_outputs"]}
    assert cur == {k: v for k, v in expected.items() if v} and cur[flow.relative_to(catalog).as_posix()]["notas_senior"] == "NOTA-SINTETICA"


@pytest.mark.parametrize("content,reason", [("sin front matter", "NO_FRONT_MATTER"), ("---\nmanual: [\n---\n", "YAML"),
                                            ("---\nmanual: texto\n---\n", "MANUAL_NOT_MAPPING"), ("---\nmanual:\n  fecha: 2026-11-30\n---\n", "MANUAL_NOT_JSON")])
def test_invalid_curation_blocks_full_policy_but_not_omit(env, content, reason):
    pool, catalog = env
    flow = next((catalog / CLIENT).rglob("flujo_*.md"))
    flow.write_text(content, encoding="utf-8")
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], curation_policy="FULL", allow_full_curation=True)
    assert (e.value.code, e.value.reason) == (A.CURATION_INVALID, reason)
    assert gc._read_manual(flow) == {} or reason == "MANUAL_NOT_MAPPING" or isinstance(gc._read_manual(flow).get("fecha"), datetime.date)
    A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])     # OMIT no lee el contenido: no bloquea


# ─────────────────────────── retiro y reactivación ───────────────────────────
def _folders(catalog: Path) -> list[str]:
    return sorted(p.name for p in (catalog / CLIENT).iterdir() if p.is_dir() and any(p.glob("flujo_*.md")))


def _retire(catalog: Path, folder: str, *, am=None, dir_=True, catalog_dir=None, entry_id=None, cliente="Cliente Sint", purged=True, client=CLIENT):
    eid = entry_id or CR._entry_id_for(client, folder)
    rec = {"schema": 1, "entry_id": eid, "cliente": cliente, "dominio": folder, "retired_by": "synthetic", "retired_at": "2026-11-30T00:00:00Z"}
    if am:
        rec["terminal_am"] = am
    if catalog_dir:
        rec["catalog_dir"] = catalog_dir
    if purged:
        rec["files_deleted"] = {"dir": f"{client}/{folder}", "count": 3, "at": "2026-11-30T00:00:00Z"} if dir_ else {"count": 3}
    _w(catalog / ".retired" / f"{eid}.json", rec)
    return eid


def test_retirement_translation_matches_the_generator_suppression(env):
    pool, catalog = env
    ventas, stock = _folders(catalog)[1], _folders(catalog)[0]
    _retire(catalog, ventas, am="AM_VENTAS")                                                   # AM anclado ⇒ models
    _retire(catalog, stock)                                                                     # sin AM ⇒ flows (carpeta verificada)
    _retire(catalog, "Viejo", purged=False)                                                    # retiro lógico: no aplica
    _retire(catalog, "Ajeno", cliente="Otro Cliente", client="Otro_Cliente")                  # fuera de alcance
    b = A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    assert _decode(b)["context"]["retired"] == {CLIENT: {"models": ["AM_VENTAS"], "flows": [stock]}}
    assert b.context["retired"] == {"records": 4, "applied_models": 1, "applied_flows": 1, "logical_only": 1, "out_of_scope": 1}
    sup = CR.purged_retirements(catalog)[CLIENT.casefold()]
    assert sup.models == {"AM_VENTAS"} and {e for e, am in sup.by_id.items() if am is None} == {CR._entry_id_for(CLIENT, stock)}
    # mismo efecto en el generador institucional: ambos flujos suprimidos, y la reactivación explícita los devuelve
    for f in (ventas, stock):
        shutil.rmtree(catalog / CLIENT / f)
    gc.generate_all(pool, catalog, only_clients={CLIENT})
    assert _folders(catalog) == []
    gc.generate_all(pool, catalog, only_clients={CLIENT}, reactivate={"AM_VENTAS", "AM_STOCK"})
    assert _folders(catalog) == sorted([ventas, stock])


def test_absent_retirement_registry_is_legitimate(env):
    pool, catalog = env
    assert _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT]))["context"]["retired"] is None


@pytest.mark.parametrize("kind,code,reason", [
    ("no_folder", A.RETIREMENT_IDENTITY_UNRESOLVED, "NO_FOLDER"),
    ("deep_folder", A.RETIREMENT_IDENTITY_UNRESOLVED, "FOLDER_FORMAT"),
    ("other_client_folder", A.RETIREMENT_IDENTITY_UNRESOLVED, "FOLDER_FORMAT"),
    ("conflict", A.RETIREMENT_IDENTITY_AMBIGUOUS, "FOLDER_CONFLICT"),
    ("slug_mismatch", A.RETIREMENT_IDENTITY_MISMATCH, "ENTRY_ID_SLUG"),
    ("not_json", A.RETIREMENT_RECORD_INVALID, "NOT_JSON"),
    ("stem_mismatch", A.RETIREMENT_RECORD_INVALID, "ENTRY_ID"),
])
def test_unaccreditable_retirements_block_the_request(env, kind, code, reason):
    pool, catalog = env
    folder = _folders(catalog)[0]
    if kind == "no_folder":
        _retire(catalog, folder, dir_=False)
    elif kind == "deep_folder":
        eid = _retire(catalog, folder)
        rec = json.loads((catalog / ".retired" / f"{eid}.json").read_text(encoding="utf-8"))
        rec["files_deleted"]["dir"] = f"{CLIENT}/{folder}/vistas"
        _w(catalog / ".retired" / f"{eid}.json", rec)
    elif kind == "other_client_folder":
        eid = _retire(catalog, folder)
        rec = json.loads((catalog / ".retired" / f"{eid}.json").read_text(encoding="utf-8"))
        rec["files_deleted"]["dir"] = f"Otro_Cliente/{folder}"
        _w(catalog / ".retired" / f"{eid}.json", rec)
    elif kind == "conflict":
        _retire(catalog, folder, catalog_dir=f"{CLIENT}/OtraCarpeta")
    elif kind == "slug_mismatch":
        _retire(catalog, folder, entry_id="cliente-sint-otra-flujo-otra")
    elif kind == "not_json":
        _w(catalog / ".retired" / "roto.json", b"{no json")
    elif kind == "stem_mismatch":
        eid = _retire(catalog, folder)
        (catalog / ".retired" / f"{eid}.json").rename(catalog / ".retired" / "otro-nombre.json")
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    assert (e.value.code, e.value.reason) == (code, reason)
    assert folder not in str(e.value) and CLIENT not in str(e.value)


def test_consistent_catalog_dir_and_files_deleted_dir_are_accepted(env):
    pool, catalog = env
    folder = _folders(catalog)[0]
    _retire(catalog, folder, catalog_dir=f"{CLIENT}/{folder}")
    assert _decode(A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT]))["context"]["retired"][CLIENT]["flows"] == [folder]


# ─────────────────────────── ausencia de efectos y de red ───────────────────────────
def test_no_mutation_of_sources_or_previous_state(env):
    pool, catalog = env
    _manifest(catalog, "run_1", [{"technical_name": "1VR_VENTAS", "object_type": "views", "sha256": "1" * 64}])
    _retire(catalog, _folders(catalog)[0], am="AM_STOCK")
    before = _snapshot(pool, catalog)
    A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT], curation_policy="FULL", allow_full_curation=True,
                            reactivate=["AM_STOCK"])
    assert _snapshot(pool, catalog) == before


def test_no_http_and_no_client_instantiation(env, monkeypatch):
    pool, catalog = env
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: pytest.fail("sin red"))
    monkeypatch.setattr(vh, "VanHausClient", lambda *a, **k: pytest.fail("sin cliente"))
    A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])


def test_errors_and_summaries_carry_no_sensitive_values(env):
    pool, catalog = env
    _manifest(catalog, "run_1", [{"technical_name": "1VR_VENTAS", "object_type": "views", "sha256": "1" * 64}])
    b = A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    text = json.dumps([b.counters, b.context, b.diagnostics])
    for forbidden in (CLIENT, "1VR_VENTAS", "AM_", "Ventas", str(pool), str(catalog)):
        assert forbidden not in text


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="sin soporte de enlaces")
def test_symlinked_evidence_is_out_of_scope(env, tmp_path):
    pool, catalog = env
    target = tmp_path / "fuera"
    target.mkdir()
    try:
        os.symlink(target, pool / CLIENT / "views" / "enlace", target_is_directory=True)
    except OSError:
        pytest.skip("el sistema no permite crear enlaces simbólicos")
    with pytest.raises(A.CatalogRequestError) as e:
        A.build_catalog_request(pool_root=pool, catalog_root=catalog, only_clients=[CLIENT])
    assert (e.value.code, e.value.reason) == (A.EVIDENCE_OUT_OF_SCOPE, "SYMLINK")
