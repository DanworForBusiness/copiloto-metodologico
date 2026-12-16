"""Cobertura: una captura CLI que no trae todo lo que el Catálogo vigente muestra no lo reemplaza.
Cliente sintético mixto: dos modelos capturados por CLI y vistas que solo existen en archivos de SharePoint. Generador local; sin red ni VanHaus."""
from __future__ import annotations

import json

import pytest

import test_catalog_projection as TP
from tests.cli_capture import capture
from tests.test_catalog_apis_only_sync import tree_hash
from tests.webapp.test_catalog_provenance import hub  # noqa: F401
from tests.webapp.test_vanhaus_catalog_remote import Engine, _forbid_local_catalog, _install, remote  # noqa: F401
from tools.catalog import generate_catalog as gc
from webapp.services import admin_tools
from webapp.services import catalog_cli_pool as CLI

CLIENT = TP.CLIENT


def _delta_table(name):
    doc = TP._table(name)
    body = doc["definitions"][name]
    body["@DataWarehouse.delta"] = {"type": {"#": "ACTIVE"}, "deltaFromEntities": [f"{name}_Delta"]}
    return doc


@pytest.fixture()
def mixed(hub):  # noqa: F811
    """El Catálogo vigente se generó con TODO el pool: tablas de la captura, sus ``_Delta`` de SharePoint y dos definiciones que solo están en SharePoint."""
    pool = hub / ".csn_cache"
    (pool / CLIENT / "RESTO_a1b2.json").unlink()
    (pool / CLIENT / "local-tables" / "TA_VENTAS_Delta.json").unlink()
    TP._w(pool / CLIENT / "local-tables" / "TA_VENTAS.json", _delta_table("TA_VENTAS"))
    capture(pool, hub, only=[CLIENT], sha=True)
    gc.generate_all(pool, hub)
    domains = sorted(p.name for p in (hub / CLIENT).iterdir())
    assert len(domains) == 2
    page = lambda name: f"---\nauto:\n  tipo: vista\n  nombre: {name}\nmanual:\n  notas_senior: curada\n---\n# {name}\n".encode()  # noqa: E731
    for name in ("TA_VENTAS_Delta", "VD_SOLO_SP", "TA_SOLO_SP", "TA_SOLO_SP_Delta"):
        TP._w(hub / CLIENT / domains[0] / "vistas" / f"{name}.md", page(name))
        TP._w(hub / CLIENT / domains[1] / "vistas" / f"{name}.md", page(name))
    TP._w(pool / CLIENT / "VD_SOLO_SP_9f.json", TP._view("VD_SOLO_SP", "TA_SOLO_SP"))
    sp = TP._table("TA_SOLO_SP")
    sp["definitions"]["TA_SOLO_SP_Delta"] = {"kind": "entity", "@DataWarehouse.enclosingObject": "TA_SOLO_SP", "elements": {}}
    TP._w(pool / CLIENT / "TA_SOLO_SP_9f.json", sp)
    return hub


def test_a_mixed_client_keeps_its_catalog_and_learns_what_is_missing(remote, mixed, monkeypatch):  # noqa: F811
    seen = _install(monkeypatch, Engine(None, fail=lambda r: pytest.fail("no debe solicitarse nada")))
    calls = _forbid_local_catalog(monkeypatch)
    before = tree_hash(mixed)
    text = admin_tools.run_catalog_generation()
    assert "no cubre 2 definiciones" in text and "Falta capturar: VD_SOLO_SP. Esas definiciones usan además: TA_SOLO_SP." in text
    assert "1 _Delta incluidas en el CSN de su tabla ni 1 _Delta que llegan con su tabla" in text and "Modelos vigentes con captura completa: 2 de 2" in text
    assert not seen and calls == [] and tree_hash(mixed) == before


def test_derived_delta_pages_alone_do_not_block_but_a_delta_nobody_declares_does(mixed):
    pool = mixed / ".csn_cache"
    for p in [*(mixed / CLIENT).glob("*/vistas/*SOLO_SP*.md")]:
        p.unlink()
    assert CLIENT in CLI.provenance(pool, mixed).files                          # solo queda TA_VENTAS_Delta: está declarada dentro de su tabla
    TP._w(pool / CLIENT / "local-tables" / "TA_VENTAS.json", TP._table("TA_VENTAS"))
    capture(pool, mixed, only=[CLIENT], sha=True)
    assert "TA_VENTAS_Delta" in CLI.provenance(pool, mixed).blocked[CLIENT]     # sin la declaración, el sufijo no prueba nada


def test_what_the_model_stops_using_is_not_kept_as_foreign(mixed):
    pool = mixed / ".csn_cache"
    captured = [p for p in (pool / CLIENT).glob("*/*.json")]
    assert CLI.coverage(pool, mixed, CLIENT, captured, released={"VD_SOLO_SP"}).missing == ["TA_SOLO_SP"]


def test_spaces_security_and_data_products_survive_without_a_source(hub):  # noqa: F811
    """El botón ya no las descarga: sin su carpeta en el pool, las salidas existentes quedan exactamente como estaban."""
    for rel in ("arquitectura/Cli/espacios.md", "seguridad/Cli/dac__X.md", "data_products/DP_X.md"):
        TP._w(hub / rel, b"---\nauto: {}\n---\nvigente\n")
    manifest = json.loads((hub / gc.CATALOG_MANIFEST).read_text(encoding="utf-8"))
    manifest.update({"security_catalog": {"Cli": "sig"}, "spaces_connections": {"Cli": "sig"}})
    TP._w(hub / gc.CATALOG_MANIFEST, manifest)
    pick = lambda: {k: v for k, v in tree_hash(hub).items() if k.startswith(("arquitectura/", "seguridad/", "data_products/"))}  # noqa: E731
    before = pick()
    admin_tools.run_catalog_generation()
    after = json.loads((hub / gc.CATALOG_MANIFEST).read_text(encoding="utf-8"))
    assert pick() == before and after["security_catalog"] == {"Cli": "sig"} and after["spaces_connections"] == {"Cli": "sig"}
