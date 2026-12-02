"""HCA-2C — runner Catalog SHADOW (``catalog_shadow``). Sin VanHaus ni red: el motor se simula con el ``VanHausClient`` REAL sobre un
``httpx.MockTransport`` cuya respuesta ``catalog-response/v1`` se arma a partir del Markdown del generador (helper de ``test_catalog_projection``).
La acreditación contra la operación directa de VanHaus vive bajo custodia (HCA-2C_work)."""
from __future__ import annotations

import copy
import json
import shutil
import tempfile
from pathlib import Path

import httpx
import pytest

import config
from tools.catalog import generate_catalog as gc
from webapp.services import assessment_service as asvc
from webapp.services import catalog_projection as P
from webapp.services import catalog_shadow as S
from webapp.services import vanhaus_client as vh

import test_catalog_projection as TP

SETTINGS = vh.Settings("https://engine.vanhaus.co", "danwor-hub-test", "synthetic-secret-NOT-REAL")
CLIENT = TP.CLIENT


class Engine:
    """Motor simulado detrás del cliente real: cuenta llamadas y devuelve la respuesta preparada (o un error HTTP)."""

    def __init__(self, response=None, *, status=200, headers=None, raw=None, exc=None):
        self.response, self.status, self.headers, self.raw, self.exc, self.calls = response, status, headers or {}, raw, exc, 0

    def handler(self, request):
        self.calls += 1
        if self.exc:
            raise self.exc
        assert request.url.path == "/api/v1/catalog" and request.headers["authorization"].startswith("Basic ")
        doc = {**self.response, "execution_id": "exec-sim"} if isinstance(self.response, dict) else self.response
        body = self.raw if self.raw is not None else json.dumps(doc, ensure_ascii=False).encode("utf-8")
        return httpx.Response(self.status, content=body, headers={"X-VanHaus-Execution-Id": "exec-sim", **self.headers})

    def client(self):
        return vh.VanHausClient(SETTINGS, transport=httpx.MockTransport(self.handler))


@pytest.fixture()
def shadow(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "VANHAUS_CATALOG_MODE", "SHADOW")
    monkeypatch.setattr(config, "VANHAUS_SHADOW_CLIENTS", f"{CLIENT};Cliente_Mig;Cliente_Col;Cliente_Esp")
    tel = tmp_path / "telemetry"
    monkeypatch.setattr(asvc, "cache_dir", lambda: tel)
    return tel / "vanhaus_shadow" / "catalog.jsonl"


def _records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _env(tmp_path, *, curated=True):
    pool = TP._two_cubes(tmp_path / "pool")
    cat = tmp_path / "catalog"
    gc.generate_all(pool, cat)
    if curated:
        fmd = next((cat / CLIENT).glob("*/flujo_*.md"))
        fmd.write_text(fmd.read_text(encoding="utf-8").replace("notas_senior: ''", "notas_senior: NOTA-INTERNA"), encoding="utf-8")
    fresh = tmp_path / "fresh"
    gc.generate_all(pool, fresh)
    return pool, cat, TP._response(fresh, CLIENT)


def _case(pool, cat, clients=(CLIENT,), **kw):
    return S.ShadowCase(pool_root=pool, catalog_root=cat, only_clients=tuple(clients), client_ref="hca2c-test", **kw)


def _flow(resp):
    return resp["operation"]["catalog"]["groups"][0]["flows"][0]


# ─────────────────────────── circuito integral ───────────────────────────
def test_integral_match_with_local_curation_and_no_effects(shadow, tmp_path):
    pool, cat, resp = _env(tmp_path)
    before = TP._snapshot(pool) | {f"cat/{k}": v for k, v in TP._snapshot(cat).items()}
    eng = Engine(resp)
    rep = S.run_catalog_shadow(_case(pool, cat), client=eng.client())
    assert rep["classification"] == S.MATCH and rep["technical_status"] == "PROJECTED" and eng.calls == 1
    assert set(rep["levels"].values()) == {"MATCH"} and rep["scope"]["projected"] == [CLIENT] and rep["scope"]["excluded"] == []
    assert rep["execution_id"] == "exec-sim" and rep["signatures"]["vanhaus"]["evidence"] == resp["operation"]["catalog"]["signatures"]["evidence"]
    assert rep["effects"] == {"sources_unchanged": True, "snapshot_unchanged": True, "temporaries_removed": True, "sandbox_violations": []}
    assert TP._snapshot(pool) | {f"cat/{k}": v for k, v in TP._snapshot(cat).items()} == before
    (rec,) = _records(shadow)
    assert rec["contract"] == "vanhaus-shadow-record/v2" and rec["capability"] == "catalog" and rec["comparison"] == S.MATCH
    text = json.dumps(rec, ensure_ascii=False)
    for secret in (CLIENT, "NOTA-INTERNA", "TA_VENTAS", "SELECT", "synthetic-secret", "Basic", "Ventas"):
        assert secret not in text, secret


def test_general_migration_proposals_and_curation(shadow, tmp_path):
    client = "Cliente_Mig"
    fresh, prev, _oracle = TP._migration_env(tmp_path, client, "Qx Zeta")
    rep = S.run_catalog_shadow(_case(tmp_path / "mpool", prev, (client,)), client=Engine(TP._response(fresh, client, obsolete=("General",))).client())
    assert rep["classification"] == S.MATCH and rep["counts"]["proposals"] == 1


def test_pool_client_with_spaces(shadow, tmp_path):
    pool = TP._single_cube(tmp_path / "pool", "Cliente Esp", "Qx Zeta")
    fresh = tmp_path / "fresh"
    gc.generate_all(pool, fresh)
    cat = tmp_path / "cat"
    cat.mkdir()
    rep = S.run_catalog_shadow(_case(pool, cat, ("Cliente_Esp",)), client=Engine(TP._response(fresh, "Cliente_Esp", pool_client="Cliente Esp")).client())
    assert rep["classification"] == S.MATCH and rep["scope"]["projected"] == ["Cliente_Esp"]


def test_identity_collision_is_partial_never_match(shadow, tmp_path):
    pool = TP._two_cubes(tmp_path / "pool")
    TP._single_cube(pool, "Cliente Col", "Qx Zeta")
    TP._single_cube(pool, "Cliente_Col", "Qy Theta")
    cat = tmp_path / "cat"
    cat.mkdir()
    fresh = tmp_path / "fresh"
    gc.generate_all(pool, fresh, only_clients={CLIENT})
    ok = TP._response(fresh, CLIENT)
    groups = []
    for physical in ("Cliente Col", "Cliente_Col"):
        sub = tmp_path / f"sub_{physical.replace(' ', '-')}"
        TP._single_cube(sub / "pool", "Cliente_Col", "Qx Zeta" if " " in physical else "Qy Theta")
        gc.generate_all(sub / "pool", sub / "cat")
        groups += TP._response(sub / "cat", "Cliente_Col", pool_client=physical)["operation"]["catalog"]["groups"]
    ok["operation"]["catalog"]["groups"] = groups + ok["operation"]["catalog"]["groups"]
    rep = S.run_catalog_shadow(_case(pool, cat, ("Cliente_Col", CLIENT)), client=Engine(ok).client())
    assert rep["classification"] == S.PARTIAL and rep["technical_status"] == P.PARTIALLY_PROJECTED
    assert rep["scope"]["requested"] == ["Cliente_Col", CLIENT] and rep["scope"]["projected"] == [CLIENT]
    assert rep["scope"]["excluded"] == [{"materialization_client": "Cliente_Col", "physical_clients": ["Cliente Col", "Cliente_Col"],
                                         "cause": P.CLIENT_IDENTITY_COLLISION}]
    assert all(st == "MATCH" for k, st in rep["levels"].items() if k != "technical") and rep["levels"]["technical"] == "PARTIAL"
    (rec,) = _records(shadow)
    assert rec["comparison"] == S.PARTIAL and rec["case"]["excluded"][0]["cause"] == P.CLIENT_IDENTITY_COLLISION
    assert "Cliente_Col" not in json.dumps(rec)


def test_portability_not_evaluated_is_partial_by_dimension(shadow, tmp_path):
    pool, cat, resp = _env(tmp_path)
    for f in resp["operation"]["catalog"]["groups"][0]["flows"]:
        del f["auto"]["portabilidad_bdc"]
        f["portability"] = {"status": "NOT_EVALUATED", "error_code": "PORTABILITY_POLICY_UNAVAILABLE"}
    rep = S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    assert rep["classification"] == S.PARTIAL and rep["code"] == "PORTABILITY_NOT_EVALUATED"
    assert rep["scope"]["excluded_dimensions"][0]["dimension"] == "portabilidad_bdc"


# ─────────────────────────── diferencias y clasificación ───────────────────────────
def test_methodological_and_contractual_differences_are_classified(shadow, tmp_path):
    pool, cat, resp = _env(tmp_path)
    r1 = copy.deepcopy(resp)
    _flow(r1)["auto"]["compliance"]["hallazgos"].append({"severidad": "nota", "titulo": "INVENTADO", "evidencia": "x"})
    assert S.run_catalog_shadow(_case(pool, cat), client=Engine(r1).client())["classification"] == S.MISMATCH
    r2 = copy.deepcopy(resp)
    comp = _flow(r2)["auto"]["compliance"]
    comp["fitness"] = next(c for c in P.fitness_table() if c != comp["fitness"])
    rep = S.run_catalog_shadow(_case(pool, cat), client=Engine(r2).client())
    assert rep["classification"] == S.CONTRACTUAL_DIFFERENCE and rep["levels"]["methodological"] == "MATCH"


def test_classification_never_turns_partial_or_technical_into_match():
    ok = {"technical": {"status": "MATCH"}, **{lvl: {"status": "MATCH"} for lvl in S.LEVELS}}
    assert S.classify("PROJECTED", ok) == S.MATCH
    assert S.classify("PARTIALLY_PROJECTED", ok) == S.PARTIAL
    assert S.classify("NOT_PROJECTABLE", None) == S.INTEGRATION_FAILURE
    for lvl, expected in (("methodological", S.MISMATCH), ("contractual", S.CONTRACTUAL_DIFFERENCE), ("curation", S.CURATION_DIFFERENCE),
                          ("presentation_markdown", S.PRESENTATION_DIFFERENCE), ("presentation_front_matter", S.PRESENTATION_DIFFERENCE)):
        assert S.classify("PROJECTED", {**ok, lvl: {"status": "DIFFERENT"}}) == expected


# ─────────────────────────── bloqueos, motor y transporte ───────────────────────────
def test_invalid_context_blocks_without_traffic(shadow, tmp_path):
    pool, cat, resp = _env(tmp_path)
    TP._w(cat / ".lineage_runs" / CLIENT / "r1" / "lineage-manifest.json", b"{no es json")
    eng = Engine(resp)
    rep = S.run_catalog_shadow(_case(pool, cat), client=eng.client())
    assert rep["classification"] == S.NOT_EVALUABLE and rep["code"].startswith("CONTEXT_BLOCKED:") and eng.calls == 0
    assert rep["effects"]["sources_unchanged"] and rep["effects"]["temporaries_removed"]


def test_invalid_local_curation_is_a_deliberate_fail_closed(shadow, tmp_path):
    pool, cat, resp = _env(tmp_path)
    next((cat / CLIENT).glob("*/flujo_*.md")).write_text("sin front-matter\n", encoding="utf-8")
    rep = S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    assert (rep["classification"], rep["deliberate_divergence"]) == (S.NOT_EVALUABLE, "LOCAL_CURATION_FAIL_CLOSED")


@pytest.mark.parametrize("status, expected", [("REJECTED", "RESULT_REJECTED"), ("FAILED", "RESULT_FAILED")])
def test_engine_rejected_or_failed_is_never_materialized(shadow, tmp_path, status, expected):
    pool, cat, resp = _env(tmp_path)
    op = resp["operation"]
    op["execution"] = {"status": status, "stage": "REQUEST", "error_code": "X", "error_detail": None}
    op["admissibility"] = {"status": "REJECTED" if status == "REJECTED" else "ADMITTED", "error_code": "X" if status == "REJECTED" else None}
    rep = S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    assert rep["classification"] == S.NOT_EVALUABLE and rep["code"].startswith(expected) and rep["levels"] == {}


@pytest.mark.parametrize("engine, code", [
    (lambda r: Engine(raw=json.dumps({"contract": "service-error/v1", "execution_id": "e", "error": {"code": "ENGINE_BUSY", "reason": "x"}}).encode(),
                      status=503, headers={"Retry-After": "5"}), "ENGINE_BUSY:503"),
    (lambda r: Engine(raw=b"<html>gateway</html>", status=504, headers={"Retry-After": "5"}), "HTTP_ERROR:504"),
    (lambda r: Engine(exc=httpx.ReadTimeout("t")), "TIMEOUT"),
    (lambda r: Engine(raw=b"no es json"), "RESPONSE_INVALID:200"),
    (lambda r: Engine({**r, "contract": "otro/v1"}), "RESPONSE_INVALID:200"),
    (lambda r: Engine({**r, "operation": {**r["operation"], "catalog_contract": "catalog-build/v1"}}), "RESPONSE_INVALID:200"),
])
def test_transport_failures_are_integration_failures_not_divergences(shadow, tmp_path, engine, code):
    pool, cat, resp = _env(tmp_path)
    eng = engine(resp)
    rep = S.run_catalog_shadow(_case(pool, cat), client=eng.client())
    assert rep["classification"] == S.INTEGRATION_FAILURE and rep["code"] == code and eng.calls == 1     # sin reintentos
    assert rep["levels"] == {} and rep["effects"]["temporaries_removed"]
    (rec,) = _records(shadow)
    assert rec["comparison"] == S.INTEGRATION_FAILURE and set(rec["error"]) <= {"code", "http_status", "service_code", "reason", "body_shape",
                                                                                "retry_after_present"}


# ─────────────────────────── modos y selección ───────────────────────────
@pytest.mark.parametrize("declared, code", [("", "MODE_LOCAL"), ("LOCAL", "MODE_LOCAL"), ("REMOTE", "MODE_LOCAL:REMOTE_NOT_AUTHORIZED")])
def test_outside_shadow_nothing_runs(shadow, tmp_path, monkeypatch, declared, code):
    monkeypatch.setattr(config, "VANHAUS_CATALOG_MODE", declared)
    monkeypatch.setattr(gc, "generate_all", lambda *a, **k: (_ for _ in ()).throw(AssertionError("generación redundante")))
    eng = Engine(exc=AssertionError("tráfico"))
    rep = S.run_catalog_shadow(_case(tmp_path / "no", tmp_path / "no"), client=eng.client())
    assert (rep["classification"], rep["code"]) == (S.NOT_EVALUABLE, code) and eng.calls == 0


def test_scope_outside_technical_selection_is_not_evaluated(shadow, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VANHAUS_SHADOW_CLIENTS", "Otro")
    eng = Engine(exc=AssertionError("tráfico"))
    rep = S.run_catalog_shadow(_case(tmp_path, tmp_path), client=eng.client())
    assert rep["code"] == "NOT_IN_TECHNICAL_SELECTION" and eng.calls == 0


def test_missing_configuration_is_an_integration_failure_without_traffic(shadow, tmp_path, monkeypatch):
    pool, cat, _resp = _env(tmp_path)
    for k in ("VANHAUS_API_BASE_URL", "VANHAUS_CLIENT_ID", "VANHAUS_CLIENT_SECRET"):
        monkeypatch.setattr(config, k, "")
    monkeypatch.setattr("socket.socket.connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("red")))
    rep = S.run_catalog_shadow(_case(pool, cat))
    assert (rep["classification"], rep["code"]) == (S.INTEGRATION_FAILURE, "CONFIG_INVALID:INCOMPLETE")


# ─────────────────────────── sandbox y limpieza ───────────────────────────
def test_reference_writes_outside_the_sandbox_are_blocked_and_detected(shadow, tmp_path, monkeypatch):
    pool, cat, resp = _env(tmp_path)
    outside = tmp_path / "fuera.txt"
    real = gc.generate_all

    def escaping(*a, **k):
        try:
            outside.write_text("x", encoding="utf-8")                      # el código legado podría capturar el error: igual se detecta
        except OSError:
            pass
        return real(*a, **k)
    monkeypatch.setattr(gc, "generate_all", escaping)
    eng = Engine(resp)
    rep = S.run_catalog_shadow(_case(pool, cat), client=eng.client())
    assert (rep["classification"], rep["code"]) == (S.INTEGRATION_FAILURE, "SANDBOX_VIOLATION") and not outside.exists() and eng.calls == 0
    assert rep["effects"]["sandbox_violations"] == ["open"]


def test_rmtree_inside_the_sandbox_is_never_a_violation(tmp_path):
    """En Linux ``shutil.rmtree`` borra con ``dir_fd`` y nombres RELATIVOS: el sandbox los resuelve contra ese directorio (no contra el cwd).
    Antes, la limpieza legítima del generador (migración «General», colisión de identidad) se marcaba como violación solo en Linux."""
    root = tmp_path / "oracle"
    (root / "Cli" / "Dom").mkdir(parents=True)
    (root / "Cli" / "Dom" / "flujo_dom.md").write_text("x", encoding="utf-8")
    with S._OracleSandbox(root) as box:
        shutil.rmtree(root / "Cli" / "Dom")
    assert box.violations == [] and not (root / "Cli" / "Dom").exists()


def test_dir_fd_relative_operations_fail_closed_when_the_directory_is_unknown(tmp_path):
    with S._OracleSandbox(tmp_path) as box:
        with pytest.raises(S.SandboxViolation):
            S._audit("os.remove", ("flujo.md", 10 ** 6))                  # descriptor inexistente: no se puede ubicar ⇒ violación
    assert box.violations == ["os.remove"]


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="dir_fd solo se resuelve vía /proc (Linux)")
def test_dir_fd_relative_operations_outside_the_root_are_violations(tmp_path):
    import os
    root, outside = tmp_path / "oracle", tmp_path / "fuera"
    root.mkdir()
    outside.mkdir()
    (outside / "x.md").write_text("x", encoding="utf-8")
    fd = os.open(outside, os.O_RDONLY)
    try:
        with S._OracleSandbox(root) as box:
            with pytest.raises(S.SandboxViolation):
                os.remove("x.md", dir_fd=fd)
    finally:
        os.close(fd)
    assert box.violations == ["os.remove"] and (outside / "x.md").exists()


def test_reference_network_is_blocked(shadow, tmp_path, monkeypatch):
    import socket
    pool, cat, resp = _env(tmp_path)

    def calling(*a, **k):
        try:
            socket.create_connection(("127.0.0.1", 9), timeout=0.1)
        except Exception:  # noqa: BLE001
            pass
    monkeypatch.setattr(gc, "generate_all", calling)
    rep = S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    assert rep["code"] == "SANDBOX_VIOLATION" and rep["effects"]["sandbox_violations"]


def test_temporaries_are_removed_on_success_and_error(shadow, tmp_path, monkeypatch):
    made = []
    real = tempfile.mkdtemp
    monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    pool, cat, resp = _env(tmp_path)
    S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    monkeypatch.setattr(P, "project_catalog", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    rep = S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    assert (rep["classification"], rep["code"]) == (S.INTEGRATION_FAILURE, "RUNNER_ERROR:RuntimeError")
    assert len(made) == 2 and not any(Path(p).exists() for p in made) and rep["effects"]["temporaries_removed"]


def test_runner_is_deterministic(shadow, tmp_path):
    pool, cat, resp = _env(tmp_path)
    a = S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    b = S.run_catalog_shadow(_case(pool, cat), client=Engine(resp).client())
    keys = ("classification", "levels", "scope", "signatures", "counts", "technical_status")
    assert {k: a[k] for k in keys} == {k: b[k] for k in keys}
