"""Procedencia: «Regenerar catálogo» usa SOLO la captura por Datasphere CLI acreditada; «Sincronizar solo APIs/CDS» solo toca APIs/CDS. Ninguno de los dos
escribe en lo del otro. Pool sintético con definiciones CLI (``viewType`` y ``_Delta`` incluidos) y restos de SharePoint; sin red ni VanHaus."""
from __future__ import annotations

import base64
import json
import pathlib

import pytest

import config
import test_catalog_projection as TP
from tests.cli_capture import capture
from tests.test_catalog_apis_only_sync import TOKEN, tree_hash, world  # noqa: F401
from tests.webapp.test_vanhaus_catalog_remote import Engine, _forbid_local_catalog, _install, _md_tree, remote  # noqa: F401
from tools.catalog import generate_catalog as gc
from tools.catalog import publication_txn
from webapp.services import admin_tools
from webapp.services import catalog_apis_sync as apis
from webapp.services import catalog_cli_pool as CLI
from webapp.services import vanhaus_client as vh

CLIENT, LEGACY = TP.CLIENT, "Solo_SharePoint"


@pytest.fixture()
def hub(monkeypatch, tmp_path):
    """Catálogo con un cliente capturado por CLI (más un resto de SharePoint en su carpeta) y otro que solo tiene archivos de SharePoint."""
    out = tmp_path / "app" / "catalog_local"
    pool = TP._two_cubes(out / ".csn_cache")
    delta = TP._table("TA_VENTAS_Delta")
    view = {**TP._view("1VR_VENTAS", "TA_VENTAS"), "viewType": "SQL"}
    TP._w(pool / CLIENT / "local-tables" / "TA_VENTAS_Delta.json", delta)
    TP._w(pool / CLIENT / "views" / "1VR_VENTAS.json", view)
    capture(pool, out)
    sharepoint = {f"{CLIENT}/RESTO_a1b2.json": "s1", f"{LEGACY}/views/V_SP.json": "s2", "01. APIs/I_X.md": "s3"}
    TP._w(pool / CLIENT / "RESTO_a1b2.json", TP._table("SOLO_EN_SHAREPOINT"))
    TP._w(pool / LEGACY / "views" / "V_SP.json", TP._view("V_SP", "T"))
    TP._w(pool / "01. APIs" / "I_X.md", b"# I_X\nversion SharePoint\n")
    TP._w(pool / ".download_manifest", {"folder": sharepoint, "shared": {}})
    TP._w(out / "APIs" / "I_X.md", b"# I_X\nversion vigente\n")
    TP._w(out / LEGACY / "General" / "flujo_General.md", b"---\nauto: {}\n---\nvigente\n")
    TP._w(out / gc.CATALOG_MANIFEST, {"generator_sha256": gc._catalog_generator_signature(),
                                      "flows": {f"{LEGACY}/General": {"cliente": "Solo SharePoint", "dominio": "General", "signature": []}}})
    monkeypatch.setenv("DANWOR_CATALOG_DIR", str(out))
    monkeypatch.delenv("DANWOR_CATALOG_CSN_CACHE", raising=False)
    monkeypatch.setenv(publication_txn.LOCK_DIR_ENV, str(tmp_path / "locks"))
    ledger = tmp_path / "vanhaus-governed" / "pending"
    monkeypatch.setattr(vh.GovernedLedger, "for_config", classmethod(lambda cls: cls(ledger)))
    monkeypatch.setattr(config, "BASE_DIR", pathlib.Path(__file__).resolve().parents[2], raising=False)
    monkeypatch.setattr(config, "SHAREPOINT_CATALOG_CSN_URL", "https://x.sharepoint.com/csn", raising=False)
    monkeypatch.setattr(config, "SHAREPOINT_SECURITY_ROLE_MATRIX_URL", "https://x.sharepoint.com/matriz", raising=False)
    monkeypatch.syspath_prepend(str(pathlib.Path(gc.__file__).parent))
    import catalog_service as cs

    def no_graph(*_a, **_k):
        raise AssertionError("«Regenerar catálogo» no puede leer SharePoint")
    for name in ("_graph_get_json", "_download_text", "_download_bytes"):
        if hasattr(cs, name):
            monkeypatch.setattr(cs, name, no_graph)
    monkeypatch.setattr(admin_tools, "_reconciliation_line", lambda _o: "")
    monkeypatch.setattr(admin_tools, "_portability_line", lambda _o: "")
    return out


def _inputs(out):
    """Todo lo que es fuente: pool completo, manifiestos de captura y de descargas, y las APIs ya sincronizadas."""
    return {k: v for k, v in tree_hash(out).items() if k.startswith((".csn_cache/", ".lineage_runs/", "APIs/"))}


def test_regenerating_sends_only_the_cli_capture_and_writes_none_of_the_sources(remote, hub, monkeypatch, tmp_path):  # noqa: F811
    from tests.webapp.vanhaus_fixtures import transport_for
    reference = tmp_path / "reference"
    gc.generate_all(TP._two_cubes(tmp_path / "pool"), reference)
    engine, bodies = Engine(TP._response(reference, CLIENT)), []

    def handler(request):
        bodies.append(json.loads(request.content))
        return engine.handler(request)
    real = vh.VanHausClient
    mock, seen = transport_for(handler)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: real(s, transport=mock))
    before, legacy = _inputs(hub), tree_hash(hub / LEGACY)
    text = admin_tools.run_catalog_generation(graph_token="token-vigente")        # con sesión de SharePoint disponible: igual no se usa
    [body] = bodies
    sent = {f["path"]: base64.b64decode(f["content_b64"]) for f in body["pool"]["files"]}
    assert body["context"]["only_clients"] == [CLIENT] and len(sent) == 7 and not [p for p in sent if "RESTO" in p or "V_SP" in p]
    assert f"{CLIENT}/local-tables/TA_VENTAS_Delta.json" in sent and json.loads(sent[f"{CLIENT}/views/1VR_VENTAS.json"])["viewType"] == "SQL"
    assert all((hub / ".csn_cache" / p).read_bytes() == b for p, b in sent.items())                                # bytes EXACTOS de la captura
    assert _inputs(hub) == before                                                 # ni el pool, ni los manifiestos, ni las APIs
    assert tree_hash(hub / LEGACY) == legacy and f"{LEGACY}/General" in gc._load_catalog_manifest(hub)["flows"]
    assert f"[BLOQUEADO] {LEGACY}" in text and "[origen] Captura por Datasphere CLI" in text and len(seen.events("consumed")) == 1


@pytest.mark.parametrize("damage,why", [("overwritten", "reemplazadas por otra fuente"), ("registered", "reemplazadas por otra fuente"),
                                        ("missing", "incompleta"), ("no_capture", "no tiene una captura")])
def test_without_an_accredited_capture_nothing_is_requested_or_written(remote, hub, monkeypatch, damage, why):  # noqa: F811
    pool, view = hub / ".csn_cache", hub / ".csn_cache" / CLIENT / "views" / "1VR_VENTAS.json"
    if damage == "overwritten":                                                  # manifiesto con sha256: el contenido ya no es el capturado
        (pool / CLIENT / "RESTO_a1b2.json").unlink()
        capture(pool, hub, only=[CLIENT], sha=True)
        TP._w(view, TP._view("1VR_VENTAS", "TA_VENTAS"))                          # la versión sin ``viewType``
    elif damage == "registered":                                                 # manifiesto sin sha256: figura como bajado de SharePoint
        doc = json.loads((pool / ".download_manifest").read_text(encoding="utf-8"))
        doc["folder"][f"{CLIENT}/views/1VR_VENTAS.json"] = "sp"
        TP._w(pool / ".download_manifest", doc)
    elif damage == "missing":
        (pool / CLIENT / "local-tables" / "TA_VENTAS_Delta.json").unlink()
    else:
        next((hub / ".lineage_runs").rglob("lineage-manifest.json")).unlink()
    seen = _install(monkeypatch, Engine(None, fail=lambda r: pytest.fail("no debe solicitarse nada")))
    calls = _forbid_local_catalog(monkeypatch)
    before = {k: v for k, v in tree_hash(hub).items()}
    text = admin_tools.run_catalog_generation()
    assert text.startswith("[BLOQUEADO]") and why in text and "ni se consumieron créditos" in text
    assert not seen and calls == [] and tree_hash(hub) == before


def test_a_capture_published_over_an_old_sharepoint_file_stays_accredited(hub):
    """El registro de descargas puede conservar la ruta de antes de publicar por CLI: si el contenido es el capturado (sha256), es captura CLI."""
    pool = hub / ".csn_cache"
    capture(pool, hub, only=[CLIENT], sha=True)
    doc = json.loads((pool / ".download_manifest").read_text(encoding="utf-8"))
    doc["folder"][f"{CLIENT}/views/1VR_VENTAS.json"] = "viejo"
    TP._w(pool / ".download_manifest", doc)
    prov = CLI.provenance(pool, hub)
    assert list(prov.files) == [CLIENT] and list(prov.blocked) == [LEGACY]


def test_the_local_generator_gets_the_same_accredited_copy(hub, tmp_path):
    reference = tmp_path / "reference"
    cli_only = TP._two_cubes(tmp_path / "pool")
    for rel in ("local-tables/TA_VENTAS_Delta.json", "views/1VR_VENTAS.json"):
        TP._w(cli_only / CLIENT / rel, (hub / ".csn_cache" / CLIENT / rel).read_bytes())
    gc.generate_all(cli_only, reference)
    before = _inputs(hub)
    admin_tools.run_catalog_generation()
    assert {k: v for k, v in _md_tree(hub).items() if k.startswith(f"{CLIENT}/")} == _md_tree(reference)
    assert _inputs(hub) == before and f"{LEGACY}/General" in gc._load_catalog_manifest(hub)["flows"]


def test_syncing_apis_never_writes_models_cli_captures_or_their_manifests(world):  # noqa: F811
    """El origen trae también modelos con el MISMO nombre que la captura (sin ``viewType``) y carpetas con forma de API dentro de un cliente."""
    out, cache = world.out, world.cache
    TP._w(cache / "Cli_Sint" / "views" / "V.json", {**TP._view("V", "T_Delta"), "viewType": "SQL"})
    TP._w(cache / "Cli_Sint" / "local-tables" / "T_Delta.json", TP._table("T_Delta"))
    capture(cache, out, only=["Cli_Sint"])
    TP._w(out / ".publication_state" / "Cli_Sint.publication.json", {"schema": "publication-ledger/v1", "history": [], "active": {}})
    g = world.graph
    client = g.folder("root", "Cli_Sint")
    g.file(g.folder(client, "views"), "V.json", json.dumps(TP._view("V", "T_Delta")), "v9")
    g.file(g.folder(client, "APIs"), "TRAMPA.md", "# no es la carpeta de APIs\n", "t1")
    before = tree_hash(out)
    plan = apis.build_plan(TOKEN)
    assert apis.apply(TOKEN, plan.plan_id, apis.CONFIRM_PHRASE).state == "ok"
    changed = {k for k in set(before) | set(tree_hash(out)) if before.get(k) != tree_hash(out).get(k)}
    assert changed and all(k.startswith(("APIs/", ".csn_cache/01. APIs/")) or k == ".csn_cache/.download_manifest" for k in changed)
    registry = json.loads((cache / ".download_manifest").read_text(encoding="utf-8"))["folder"]
    assert not any(k.startswith("Cli_Sint/") for k in registry) and list(CLI.provenance(cache, out).files) == ["Cli_Sint"]
