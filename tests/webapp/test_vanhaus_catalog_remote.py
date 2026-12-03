"""HCA-4/6B / CIS-01 — Catalog REMOTE (E) y composición Catalog + Assessment (F). Sin VanHaus ni red: el motor se simula detrás del ``VanHausClient`` REAL
(``httpx.MockTransport``). La respuesta de Catalog se arma desde el Markdown del generador (helper homologado de HCA-2B) y la de Assessment con la
composición GOVERNED simulada de HCA-3.1. En el camino REMOTE el generador metodológico LOCAL (``generate_all`` / ``process_folder`` /
``evaluate_compliance``) y el motor de Assessment LOCAL fallan si se invocan."""
from __future__ import annotations

import json
import shutil

import httpx
import pytest

import config
from tools.catalog import DSP_CLI_Export_Lineage as dsp
from tools.catalog import generate_catalog as gc
from tools.catalog import publication_txn
from webapp.services import assessment_service as asvc
from webapp.services import catalog_remote as CR
from webapp.services import vanhaus_adoption as AD
from webapp.services import vanhaus_client as vh

import test_catalog_projection as TP
from tests.webapp.vanhaus_fixtures import caps_doc, clear_integration, set_integration, transport_for
from tests.webapp.vanhaus_governed_fixtures import _remote_operation

CLIENT = TP.CLIENT
VH_SECRET = "vh-SYNTHETIC-secret-000"


@pytest.fixture(autouse=True)
def _fresh_warnings():
    AD.reset_warnings()
    yield
    AD.reset_warnings()


@pytest.fixture()
def remote(monkeypatch, tmp_path):
    set_integration(monkeypatch, secret=VH_SECRET)                    # las ÚNICAS tres variables: REMOTE para todo cliente gobernado
    tel = tmp_path / "telemetry"
    monkeypatch.setattr(asvc, "cache_dir", lambda: tel)
    return tel


class Engine:
    """VanHaus simulado: ``/api/v1/catalog`` → respuesta preparada; ``/api/v1/assessment`` → composición GOVERNED simulada (HCA-3.1)."""

    def __init__(self, catalog_response=None, *, status=200, fail=None):
        self.catalog_response, self.status, self.fail, self.calls = catalog_response, status, fail, []

    def handler(self, request):
        self.calls.append(request.url.path)
        assert request.headers["authorization"].startswith("Basic ")
        if self.fail:
            return self.fail(request)
        if request.url.path == "/api/v1/catalog":
            return httpx.Response(self.status, json={**self.catalog_response, "execution_id": "exec-cat"}, headers={"X-VanHaus-Execution-Id": "exec-cat"})
        return httpx.Response(200, json={"contract": "assessment-response/v1", "execution_id": "exec-asm", "operation": _remote_operation(request.content)},
                              headers={"X-VanHaus-Execution-Id": "exec-asm"})


def _install(monkeypatch, engine, *, caps=None):
    real = vh.VanHausClient
    mock, seen = transport_for(engine.handler, caps=caps)            # capacidades negociadas antes de cada operación (CIS-01 C)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: real(s, transport=mock))
    return seen


def _forbid_local_catalog(monkeypatch):
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"generador metodológico LOCAL invocado en Catalog REMOTE: {name}")
        return f
    for name in ("generate_all", "process_folder", "evaluate_compliance"):   # load_folder es el PARSER CSN (también lo usa la resolución): no es metodología
        monkeypatch.setattr(gc, name, boom(name))
    return calls


def _oracle(tmp_path, pool, name="oracle"):
    out = tmp_path / name
    gc.generate_all(pool, out)
    return out


def _md_tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*.md"))}


def _manifest_flows(root):
    return json.loads((root / gc.CATALOG_MANIFEST).read_text(encoding="utf-8"))["flows"]


# ═══════════════════════════ E: Catalog REMOTE ═══════════════════════════
def test_catalog_remote_builds_through_vanhaus_with_the_institutional_result(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)                                  # LOCAL de referencia (mismo pool)
    engine = Engine(TP._response(oracle, CLIENT))
    _install(monkeypatch, engine)
    calls = _forbid_local_catalog(monkeypatch)
    out = tmp_path / "catalog"
    summary = CR.regenerate(pool, out)
    assert calls == [] and engine.calls == ["/api/v1/catalog"] and "REMOTE" in summary
    assert _md_tree(out) == _md_tree(oracle)                         # mismo Markdown institucional, byte a byte
    assert _manifest_flows(out) == _manifest_flows(oracle)           # mismo manifiesto incremental
    [rec] = [json.loads(l) for l in (remote / "vanhaus_shadow" / "catalog.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rec["executor"] == "VANHAUS_REMOTE" and rec["execution_id"] == "exec-cat" and rec["capability"] == "catalog" and rec["error_code"] is None


def test_incremental_manifest_rule_is_the_generators(remote, monkeypatch, tmp_path):
    """Misma regla de salto que ``generate_all``: un dominio EXPLÍCITO sin cambios no se regenera (sin solicitud); un 'General' segmentado por cubo
    nunca «existe» bajo General (``_catalog_outputs_exist``) y el generador lo regenera siempre: REMOTE conserva esa semántica."""
    pool = tmp_path / "pool"
    c = pool / CLIENT / "Ventas"
    TP._w(c / "local-tables" / "TA_VENTAS.json", TP._table("TA_VENTAS"))
    TP._w(c / "views" / "1VR_VENTAS.json", TP._view("1VR_VENTAS", "TA_VENTAS"))
    TP._w(c / "analytic-models" / "AM_VENTAS.json", TP._view("AM_VENTAS", "1VR_VENTAS", label="Ventas", cube=True))
    oracle = _oracle(tmp_path, pool)
    engine = Engine(TP._response(oracle, CLIENT, domain_dir="Ventas"))
    _install(monkeypatch, engine)
    _forbid_local_catalog(monkeypatch)
    out = tmp_path / "catalog"
    CR.regenerate(pool, out)
    assert _md_tree(out) == _md_tree(oracle)
    CR.regenerate(pool, out)
    assert engine.calls == ["/api/v1/catalog"]                       # sin cambios: la segunda corrida no solicita nada
    TP._w(c / "views" / "1VR_VENTAS.txt", b"SELECT 1")                # cambio de evidencia del grupo ⇒ nueva solicitud
    CR.regenerate(pool, out)
    assert engine.calls == ["/api/v1/catalog", "/api/v1/catalog"]


@pytest.mark.parametrize("engine_kw,code", [
    ({"fail": lambda r: httpx.Response(504, text="x", headers={"Retry-After": "5"})}, "HTTP_ERROR:504"),
    ({"fail": lambda r: httpx.Response(503, json={"contract": "service-error/v1", "error": {"code": "ENGINE_BUSY"}})}, "ENGINE_BUSY:503"),
])
def test_remote_failure_preserves_the_previous_catalog(remote, monkeypatch, tmp_path, engine_kw, code):
    pool = TP._two_cubes(tmp_path / "pool")
    out = _oracle(tmp_path, pool, "catalog")                         # Catálogo vigente
    (pool / CLIENT / "views" / "1VR_NUEVA.json").write_text(json.dumps(TP._view("1VR_NUEVA", "TA_VENTAS")), encoding="utf-8")   # cambio ⇒ hay solicitud
    before = TP._snapshot(out)
    _install(monkeypatch, Engine(None, **engine_kw))
    _forbid_local_catalog(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR.regenerate(pool, out)
    assert e.value.code == code and TP._snapshot(out) == before


def test_a_partial_or_unprojectable_result_is_never_accepted(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    resp = TP._response(_oracle(tmp_path, pool), CLIENT)
    resp["operation"]["catalog"]["groups"][0]["flows"][0]["auto"]["compliance"]["verdict"] = "desconocido"
    out = tmp_path / "catalog"
    _install(monkeypatch, Engine(resp))
    _forbid_local_catalog(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR.regenerate(pool, out)
    assert e.value.code.startswith("PROJECTION:NOT_PROJECTABLE") and not list(out.rglob("*.md"))


def test_superseded_domains_proposed_by_the_engine_are_removed_like_the_generator(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)
    out = tmp_path / "catalog"
    (out / CLIENT / "General").mkdir(parents=True)
    (out / CLIENT / "General" / "flujo_General.md").write_text("---\nauto: {}\nmanual: {}\n---\n", encoding="utf-8")
    _install(monkeypatch, Engine(TP._response(oracle, CLIENT, obsolete=("General",))))
    _forbid_local_catalog(monkeypatch)
    CR.regenerate(pool, out)
    assert not (out / CLIENT / "General").exists() and _md_tree(out) == _md_tree(oracle)


def test_without_integration_every_client_stays_on_the_local_generator(remote, monkeypatch, tmp_path):
    clear_integration(monkeypatch)
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(None)
    seen = _install(monkeypatch, engine)
    out = tmp_path / "catalog"
    assert not CR.applies(pool, None)
    dsp.regenerate_catalog_from_pool(pool, out)
    assert engine.calls == [] and not seen.caps and _md_tree(out) == _md_tree(_oracle(tmp_path, pool))


def test_transition_variables_do_not_condition_the_catalog(remote, monkeypatch, tmp_path):
    for name, value in (("VANHAUS_CATALOG_MODE", "LOCAL"), ("VANHAUS_REMOTE_CLIENTS", "OtroCliente"), ("VANHAUS_REMOTE_FALLBACK", "LOCAL")):
        monkeypatch.setenv(name, value)
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(TP._response(_oracle(tmp_path, pool), CLIENT))
    _install(monkeypatch, engine)
    _forbid_local_catalog(monkeypatch)
    assert CR.applies(pool, None)
    CR.regenerate(pool, tmp_path / "catalog")
    assert engine.calls == ["/api/v1/catalog"]


def test_partial_configuration_is_an_explicit_error_without_traffic_or_local_generation(remote, monkeypatch, tmp_path):
    set_integration(monkeypatch, cid="")
    pool = TP._two_cubes(tmp_path / "pool")
    out = _oracle(tmp_path, pool, "catalog")
    (pool / CLIENT / "views" / "1VR_NUEVA.json").write_text(json.dumps(TP._view("1VR_NUEVA", "TA_VENTAS")), encoding="utf-8")
    before = TP._snapshot(out)
    engine = Engine(None)
    seen = _install(monkeypatch, engine)
    calls = _forbid_local_catalog(monkeypatch)
    assert CR.applies(pool, None)                                     # no se degrada a LOCAL en silencio
    with pytest.raises(CR.CatalogRemoteError) as e:
        dsp.regenerate_catalog_from_pool(pool, out)
    assert e.value.code == "CONFIG_INVALID:CONFIG_INCOMPLETE" and engine.calls == [] and not seen.caps and calls == []
    assert TP._snapshot(out) == before


def test_publication_hook_dispatches_to_remote_under_the_writer_lock(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)
    engine = Engine(TP._response(oracle, CLIENT))
    _install(monkeypatch, engine)
    calls = _forbid_local_catalog(monkeypatch)
    monkeypatch.setenv(publication_txn.LOCK_DIR_ENV, str(tmp_path / "locks"))
    out = tmp_path / "catalog"
    with publication_txn.writer_lock(5):
        dsp.regenerate_catalog_from_pool(pool, out, only_clients={CLIENT})
    assert calls == [] and engine.calls == ["/api/v1/catalog"] and _md_tree(out) == _md_tree(oracle)


def test_unavailable_service_fails_explicitly_without_fallback(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    out = _oracle(tmp_path, pool, "catalog")
    (pool / CLIENT / "views" / "1VR_NUEVA.json").write_text(json.dumps(TP._view("1VR_NUEVA", "TA_VENTAS")), encoding="utf-8")
    before = TP._snapshot(out)
    engine = Engine(None)
    seen = _install(monkeypatch, engine, caps=httpx.Response(503, text="down"))
    calls = _forbid_local_catalog(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR.regenerate(pool, out)
    assert e.value.code == "CAPABILITIES:HTTP_ERROR:503" and engine.calls == [] and len(seen.caps) == 1 and calls == []
    assert TP._snapshot(out) == before


def test_announced_limits_are_respected_without_a_hardcoded_cap(remote, monkeypatch, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(TP._response(_oracle(tmp_path, pool), CLIENT))
    _install(monkeypatch, engine, caps=caps_doc(max_files=1))
    _forbid_local_catalog(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR.regenerate(pool, tmp_path / "catalog")
    assert e.value.code.startswith("REQUEST:LIMIT_EXCEEDED") and engine.calls == []


# ═══════════════════════════ F: composición Catalog + Assessment (una evidencia, dos ejecuciones VanHaus) ═══════════════════════════
def test_catalog_and_governed_assessments_both_run_on_vanhaus_from_the_same_pool(remote, monkeypatch, tmp_path):
    # Cliente SIN «_»: el Catálogo publica la etiqueta «A B» de la carpeta «A_B» y la resolución LOCAL del pool (``ma_shadow.select_pool``,
    # sin cambios) no la mapea de vuelta; con «Cliente_Sint» la etapa de Assessments fallaría igual en LOCAL (POOL_UNAVAILABLE). Se elige un
    # nombre que ambas resoluciones comparten, para acreditar la composición y no esa limitación preexistente.
    client = "ClienteComp"
    pool = tmp_path / "pool"
    c = pool / client
    for t, v, am, label in (("TA_VENTAS", "1VR_VENTAS", "AM_VENTAS", "Ventas"), ("TA_STOCK", "1VR_STOCK", "AM_STOCK", "Stock")):
        TP._w(c / "local-tables" / f"{t}.json", TP._table(t))
        TP._w(c / "views" / f"{v}.json", TP._view(v, t))
        TP._w(c / "analytic-models" / f"{am}.json", TP._view(am, v, label=label, cube=True))
    oracle = _oracle(tmp_path, pool)
    cat = tmp_path / "catalog"
    monkeypatch.setenv("DANWOR_CATALOG_CSN_CACHE", str(pool))
    monkeypatch.setenv("DANWOR_CATALOG_DIR", str(cat))
    monkeypatch.setenv("DANWOR_GOVERNED_ASSESSMENTS_DIR", str(tmp_path / "governed"))
    monkeypatch.setenv(publication_txn.LOCK_DIR_ENV, str(tmp_path / "locks"))
    engine = Engine(TP._response(oracle, client))
    _install(monkeypatch, engine)
    cat_calls = _forbid_local_catalog(monkeypatch)
    asm_calls = []

    def boom(name):
        def f(*a, **k):
            asm_calls.append(name)
            raise AssertionError(name)
        return f
    for name in ("_engine_assess", "_structural_for", "_derive_judgment"):
        monkeypatch.setattr(asvc, name, boom(name))
    asvc.reset_memory_cache()
    asvc.invalidate_pool_index()
    with publication_txn.writer_lock(5):                              # unidad de publicación: Catálogo → etapa de Assessments
        dsp.regenerate_catalog_from_pool(pool, cat, only_clients={client})
        from tools.catalog import catalog_service                     # el MISMO lector del Catálogo que usa el Hub (sin la caché de proceso)
        entries = catalog_service.load_catalog(str(cat))
        mine = [e for e in entries if str(getattr(e, "cliente", "")) == client]
        assert mine, f"sin entradas del catálogo REMOTE ({len(entries)} totales)"
        prepared = [p for p in (asvc.prepare_regeneration(e) for e in mine) if p is not None]
    assert cat_calls == [] and asm_calls == []                        # ni el generador ni el motor de Assessment LOCAL
    assert engine.calls[0] == "/api/v1/catalog" and engine.calls.count("/api/v1/assessment") == len(prepared) >= 1
    assert all(p.envelope["execution_provenance"]["executor"] == "VANHAUS_REMOTE" for p in prepared)
    assert {p.envelope["input_pool_signature"] for p in prepared} <= {asvc.resolve_entry(e).pool_signature for e in mine}   # misma evidencia canónica
    assert not (tmp_path / "governed").exists() or not list((tmp_path / "governed").rglob("*.json"))   # preparar NO escribe (la unidad decide)
    asvc.reset_memory_cache()
    asvc.invalidate_pool_index()


# ═══════════════════════════ E: hook de «Generar catálogo» (admin_tools) ═══════════════════════════
def _admin_env(monkeypatch, tmp_path, pool, out):
    from pathlib import Path
    real_base = Path(__file__).resolve().parents[2]                              # raíz del repo (código), no el BASE_DIR aislado por conftest
    monkeypatch.setenv("DANWOR_CATALOG_INBOUND_DIR", str(pool))
    monkeypatch.setenv("DANWOR_CATALOG_DIR", str(out))
    monkeypatch.setenv(publication_txn.LOCK_DIR_ENV, str(tmp_path / "locks"))
    monkeypatch.setattr(config, "BASE_DIR", real_base, raising=False)      # el panel importa tools/catalog desde el BASE_DIR real (código)
    from webapp.services import admin_tools
    monkeypatch.setattr(admin_tools, "_reconciliation_line", lambda out_dir: "")   # escribiría reports/ bajo el BASE_DIR real (fuera de alcance)


def test_admin_generate_catalog_dispatches_authorized_clients_to_vanhaus(remote, monkeypatch, tmp_path):
    from webapp.services import admin_tools
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)
    out = tmp_path / "catalog"
    engine = Engine(TP._response(oracle, CLIENT))
    _install(monkeypatch, engine)
    _admin_env(monkeypatch, tmp_path, pool, out)
    result = admin_tools.run_catalog_generation(graph_token="")
    assert "[ERROR]" not in result and "REMOTE" in result
    assert engine.calls == ["/api/v1/catalog"] and _md_tree(out) == _md_tree(oracle)


def test_admin_generate_catalog_remote_failure_reports_and_preserves_the_catalog(remote, monkeypatch, tmp_path):
    from webapp.services import admin_tools
    pool = TP._two_cubes(tmp_path / "pool")
    out = _oracle(tmp_path, pool, "catalog")
    (pool / CLIENT / "views" / "1VR_NUEVA.json").write_text(json.dumps(TP._view("1VR_NUEVA", "TA_VENTAS")), encoding="utf-8")
    before = _md_tree(out)
    _install(monkeypatch, Engine(None, fail=lambda r: httpx.Response(504, text="x")))
    _admin_env(monkeypatch, tmp_path, pool, out)
    result = admin_tools.run_catalog_generation(graph_token="")
    assert "[ERROR]" in result and "CatalogRemoteError" in result
    assert _md_tree(out) == before
