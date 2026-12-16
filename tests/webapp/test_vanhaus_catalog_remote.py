"""HCA-4/6B / CIS-01 — Catalog REMOTE (E) y composición Catalog + Assessment (F). Sin VanHaus ni red: el motor se simula detrás del ``VanHausClient`` REAL
(``httpx.MockTransport``). La respuesta de Catalog se arma desde el Markdown del generador (helper homologado de HCA-2B) y la de Assessment con la
composición GOVERNED simulada de HCA-3.1. En el camino REMOTE el generador metodológico LOCAL (``generate_all`` / ``process_folder`` /
``evaluate_compliance``) y el motor de Assessment LOCAL fallan si se invocan."""
from __future__ import annotations

import json
import pathlib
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
from tests.cli_capture import capture
from tests.webapp.vanhaus_fixtures import caps_doc, clear_integration, set_integration, transport_for
from tests.webapp.vanhaus_governed_fixtures import _remote_operation

CLIENT = TP.CLIENT
VH_SECRET = "vhk_SYNTHETIC0000000000000000secret"


@pytest.fixture(autouse=True)
def _fresh_warnings():
    AD.reset_warnings()
    yield
    AD.reset_warnings()


@pytest.fixture()
def remote(monkeypatch, tmp_path):
    set_integration(monkeypatch, key=VH_SECRET)                       # las ÚNICAS dos variables: REMOTE para todo cliente gobernado
    tel = tmp_path / "telemetry"
    monkeypatch.setattr(asvc, "cache_dir", lambda: tel)
    return tel


class Engine:
    """VanHaus simulado: ``/api/v1/catalog`` → respuesta preparada; ``/api/v1/assessment`` → composición GOVERNED simulada (HCA-3.1)."""

    def __init__(self, catalog_response=None, *, status=200, fail=None):
        self.catalog_response, self.status, self.fail, self.calls = catalog_response, status, fail, []

    def handler(self, request):
        self.calls.append(request.url.path)
        assert request.headers["authorization"].startswith("Bearer vhk_")      # credencial ÚNICA (modalidad gobernada)
        if self.fail:
            return self.fail(request)
        if request.url.path == "/api/v1/catalog":
            return httpx.Response(self.status, json={**self.catalog_response, "execution_id": "exec-cat"}, headers={"X-VanHaus-Execution-Id": "exec-cat"})
        return httpx.Response(200, json={"contract": "assessment-response/v1", "execution_id": "exec-asm", "operation": _remote_operation(request.content)},
                              headers={"X-VanHaus-Execution-Id": "exec-asm"})


def _install(monkeypatch, engine, *, caps=None):
    real = vh.VanHausClient
    mock, seen = transport_for(engine.handler, caps=caps)            # modalidad GOBERNADA emulada alrededor de la operación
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


def test_a_retry_after_an_uncertain_result_resumes_the_same_execution_without_consuming_again(remote, monkeypatch, tmp_path):
    """Recorrido REAL del Hub: se pierde la lectura de estado y la persona vuelve a pedir la regeneración. El cuerpo debe ser idéntico (sin nada aleatorio
    por intento) para que la identidad registrada se reutilice: una sola ejecución y un solo consumo."""
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(TP._response(_oracle(tmp_path, pool), CLIENT))
    lost = ["status"]

    def governed(kind, request):
        if lost and kind == lost[0]:
            lost.pop()
            raise httpx.ReadTimeout("lectura perdida", request=request)
    real = vh.VanHausClient
    mock, seen = transport_for(engine.handler, governed=governed)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: real(s, transport=mock))
    out = tmp_path / "catalog"
    with pytest.raises(CR.CatalogRemoteError):
        CR.regenerate(pool, out)
    assert len(vh.GovernedLedger.for_config().pending()) == 1
    CR.regenerate(pool, out)
    assert engine.calls == ["/api/v1/catalog"] and len(seen.events("consumed")) == 1 and vh.GovernedLedger.for_config().pending() == []


def test_incremental_manifest_rule_is_the_generators(remote, monkeypatch, tmp_path):
    """Misma regla de salto que ``generate_all``: un dominio EXPLÍCITO sin cambios no se regenera (sin solicitud); el 'General' segmentado por
    cubo, que el generador regenera siempre, tiene su propia regla en REMOTE (prueba siguiente)."""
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


def test_a_general_client_split_by_model_is_not_requested_again_until_something_changes(remote, monkeypatch, tmp_path):
    """Cada solicitud consume créditos: un «General» segmentado por cubo sin cambios no se solicita; evidencia, nombres gobernados o una salida
    faltante sí."""
    pool = TP._two_cubes(tmp_path / "pool")
    oracle = _oracle(tmp_path, pool)
    engine = Engine(TP._response(oracle, CLIENT))
    _install(monkeypatch, engine)
    out = tmp_path / "catalog"
    CR.regenerate(pool, out)
    CR.release_results()                                                                           # el llamador confirmó el Catálogo
    tree = _md_tree(out)
    summary = CR.regenerate(pool, out)
    assert len(engine.calls) == 1 and "0 flujo(s) REMOTE, 1 sin cambios" in summary and _md_tree(out) == tree
    assert _manifest_flows(out) == _manifest_flows(oracle)                                         # las entradas compartidas con el generador no cambian
    next(out.rglob("vistas/*.md")).unlink()                                                        # salida faltante
    CR.regenerate(pool, out)
    assert len(engine.calls) == 2 and _md_tree(out) == tree
    TP._w(pool / CLIENT / "views" / "1VR_VENTAS.txt", b"SELECT 1")                                  # evidencia
    CR.regenerate(pool, out)
    assert len(engine.calls) == 3
    from webapp.services import catalog_request_adapter as A
    run = out / A.LINEAGE_RUNS / CLIENT / "S" / "AM_VENTAS" / A.MANIFEST_NAME                      # nombres gobernados
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({"replaces": {"x": 1}, "objects": [{"technical_name": "AM_VENTAS", "object_type": "analytic-model", "sha256": "0" * 64}]}),
                   encoding="utf-8")
    CR.regenerate(pool, out)
    CR.regenerate(pool, out)
    assert len(engine.calls) == 4


def test_an_interrupted_regeneration_only_requests_the_pending_clients(remote, monkeypatch, tmp_path):
    """Si la corrida se corta en un cliente, la siguiente no vuelve a solicitar (ni a consumir) los que ya se construyeron."""
    pool = TP._single_cube(TP._single_cube(tmp_path / "pool", "Aa_Sint", "Uno"), "Zz_Sint", "Dos")
    oracle = _oracle(tmp_path, pool)
    asked, down = [], ["Zz_Sint"]

    def handler(request):
        [client] = json.loads(request.content)["context"]["only_clients"]
        asked.append(client)
        if client in down:
            return httpx.Response(403, json={"contract": "service-error/v1", "error": {"code": "NO_ENTITLEMENT"}})
        return httpx.Response(200, json={**TP._response(oracle, client), "execution_id": "exec-cat"})
    real = vh.VanHausClient
    mock, seen = transport_for(handler)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: real(s, transport=mock))
    out = tmp_path / "catalog"
    with pytest.raises(CR.CatalogRemoteError):
        CR.regenerate(pool, out)
    assert asked == ["Aa_Sint", "Zz_Sint"]
    down.clear()
    CR.regenerate(pool, out)
    assert asked == ["Aa_Sint", "Zz_Sint", "Zz_Sint"] and len(seen.events("consumed")) == 2
    assert _md_tree(out) == _md_tree(oracle) and _manifest_flows(out) == _manifest_flows(oracle)


def test_changing_the_retired_models_invalidates_the_skip(remote, monkeypatch, tmp_path):
    """Un retiro que el generador aplica cambia el Catálogo aunque la evidencia sea la misma: se vuelve a solicitar; después, se saltea otra vez."""
    from webapp.services import catalog_request_adapter as A
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(TP._response(_oracle(tmp_path, pool), CLIENT))
    _install(monkeypatch, engine)
    out = tmp_path / "catalog"
    CR.regenerate(pool, out)
    CR.regenerate(pool, out)
    assert len(engine.calls) == 1
    TP._w(out / A.RETIRED_DIR / "e1.json", json.dumps({"entry_id": "e1", "cliente": CLIENT.replace("_", " "), "terminal_am": "AM_STOCK",
                                                       "files_deleted": {"count": 3}}).encode())
    CR.regenerate(pool, out)
    CR.regenerate(pool, out)
    assert len(engine.calls) == 2


def test_a_restart_between_clients_recovers_the_consumed_result_without_a_new_execution(remote, monkeypatch, tmp_path):
    """Corrida del panel con persistencia remota (Spaces simulado): el primer cliente consume, el segundo falla y el Hub se reinicia con el disco perdido.
    El Catálogo parcial no se publicó; la corrida siguiente aplica el resultado guardado —aunque VanHaus ya no lo custodie— y solo pide el cliente pendiente."""
    from core import remote_store as rs
    from tests.test_catalog_regeneration_persistence import FakeS3
    from webapp.services import admin_tools
    pool = TP._single_cube(TP._single_cube(tmp_path / "pool", "Aa_Sint", "Uno"), "Zz_Sint", "Dos")
    oracle = _oracle(tmp_path, pool)
    base = tmp_path / "hub"
    catalog, s3 = base / "catalog_local", FakeS3()
    s3.delete_object = lambda Bucket, Key: s3.objects.pop(Key, None)
    monkeypatch.setenv("DANWOR_CATALOG_CSN_CACHE", str(pool))
    monkeypatch.setenv("DANWOR_CATALOG_DIR", str(catalog))
    for k, v in {"BASE_DIR": base, "PERSIST_PATHS": ["catalog_local", "vanhaus-governed"], "PERSIST_ENABLED": True, "SPACES_BUCKET": "b", "SPACES_PREFIX": ""}.items():
        monkeypatch.setattr(config, k, v, raising=False)
    monkeypatch.syspath_prepend(str(pathlib.Path(gc.__file__).parent))
    monkeypatch.setattr(admin_tools, "_reconciliation_line", lambda _o: "")
    monkeypatch.setattr(admin_tools, "_portability_line", lambda _o: "")

    def boot():
        monkeypatch.setattr(rs, "_client", s3, raising=False)
        for name in ("_pending_push", "_signatures", "_digests", "_held", "_withheld"):
            monkeypatch.setattr(rs, name, {}, raising=False)
        monkeypatch.setattr(rs, "_unreconciled", set(), raising=False)
        rs.restore()
        capture(pool, catalog)                                                 # captura CLI publicada antes (en la realidad, también en Spaces)
    asked, down = [], ["Zz_Sint"]

    def handler(request):
        [client] = json.loads(request.content)["context"]["only_clients"]
        asked.append(client)
        if client in down:
            return httpx.Response(403, json={"contract": "service-error/v1", "error": {"code": "NO_ENTITLEMENT"}})
        return httpx.Response(200, json={**TP._response(oracle, client), "execution_id": "exec-cat"})
    real = vh.VanHausClient
    mock, seen = transport_for(handler)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: real(s, transport=mock))
    boot()
    assert "NO_ENTITLEMENT" in admin_tools.run_catalog_generation()
    assert asked == ["Aa_Sint", "Zz_Sint"] and len(seen.events("consumed")) == 1
    [kept] = s3.objects                                                        # en Spaces: solo el resultado consumido, nada del Catálogo parcial
    doc = json.loads(s3.objects[kept])
    assert kept.startswith("vanhaus-governed/results/catalog_") and doc["execution_id"] == "exe_synth_1" and doc["idempotency_key"] and doc["request_digest"]
    assert VH_SECRET not in s3.objects[kept].decode()

    shutil.rmtree(base)                                                        # reinicio: disco efímero perdido
    seen.executions.clear()                                                    # y la custodia del resultado en VanHaus, vencida
    down.clear()
    boot()
    assert not (catalog / gc.CATALOG_MANIFEST).exists()
    text = admin_tools.run_catalog_generation()
    assert "recuperado sin consumir" in text and "[persistencia] Spaces" in text
    assert asked == ["Aa_Sint", "Zz_Sint", "Zz_Sint"] and len(seen.events("consumed")) == 2         # una ejecución consumida por cliente
    assert _md_tree(catalog) == _md_tree(oracle) and _manifest_flows(catalog) == _manifest_flows(oracle)
    assert not [k for k in s3.objects if k.startswith("vanhaus-governed/")] and "catalog_local/" + gc.CATALOG_MANIFEST in s3.objects
    shutil.rmtree(base)                                                        # otro reinicio, ya con el Catálogo confirmado: nada que pedir
    boot()
    admin_tools.run_catalog_generation()
    assert len(asked) == 3


@pytest.mark.parametrize("engine_kw,code", [
    ({"fail": lambda r: httpx.Response(504, text="x", headers={"Retry-After": "5"})}, "HTTP_ERROR:504:EXECUTION_PENDING"),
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
    set_integration(monkeypatch, key="")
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
    engine = Engine(None, fail=lambda r: httpx.Response(503, text="down"))   # borde caído al autorizar: resultado INCIERTO
    seen = _install(monkeypatch, engine)
    calls = _forbid_local_catalog(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR.regenerate(pool, out)
    assert e.value.code == "HTTP_ERROR:503:EXECUTION_PENDING" and engine.calls == ["/api/v1/catalog"] and not seen.caps and calls == []
    assert TP._snapshot(out) == before and seen.events("consumed") == []
    assert len(vh.GovernedLedger.for_config().pending()) == 1                 # la identidad queda para retomar, nunca para reenviar como nueva


def test_the_service_decides_the_limits_and_an_excess_is_not_started_without_consumption(remote, monkeypatch, tmp_path):
    # Los límites no se anuncian a la API Key: el consumidor no inventa uno y el servicio rechaza un exceso (413) ANTES de autorizar.
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(None, fail=lambda r: httpx.Response(413, json={"contract": "service-error/v1", "error": {"code": "REQUEST_TOO_LARGE"}}))
    seen = _install(monkeypatch, engine)
    _forbid_local_catalog(monkeypatch)
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR.regenerate(pool, tmp_path / "catalog")
    assert e.value.code == "NOT_STARTED:413" and engine.calls == ["/api/v1/catalog"] and seen.events("consumed") == []
    assert vh.GovernedLedger.for_config().pending() == []                     # rechazo definitivo: nada que retomar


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
    monkeypatch.setenv("DANWOR_CATALOG_CSN_CACHE", str(pool))
    capture(pool, out)
    monkeypatch.setenv("DANWOR_CATALOG_DIR", str(out))
    monkeypatch.setenv(publication_txn.LOCK_DIR_ENV, str(tmp_path / "locks"))
    monkeypatch.setattr(config, "BASE_DIR", real_base, raising=False)      # el panel importa tools/catalog desde el BASE_DIR real (código)
    ledger = tmp_path / "vanhaus-governed" / "pending"                         # el registro de ejecuciones en curso NUNCA bajo el repo real
    monkeypatch.setattr(vh.GovernedLedger, "for_config", classmethod(lambda cls: cls(ledger)))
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
