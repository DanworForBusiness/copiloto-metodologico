"""Runner Catalog SHADOW del consumidor (HCA-2C). Runner de HOMOLOGACIÓN invocado explícitamente: NO es un hook de producción.

Circuito integral (una solicitud, sin reintentos): snapshot inicial ÚNICO → ``catalog-request/v1`` (adaptador HCA-2A, OMIT) → referencia institucional
(``generate_all`` como ORÁCULO local en un sandbox confinado) → ``catalog-response/v1`` por la fachada compartida ``VanHausClient.build_catalog``
(HCA-1; en pruebas, el mismo cliente con un transporte simulado) → proyección (HCA-2B) → comparación por niveles (HCA-2B) → clasificación global →
telemetría segura (``vanhaus_telemetry.write("catalog", …)``) → limpieza. No duplica el constructor de requests, el cliente, el renderer ni el comparador.

Garantías:
* Ambos circuitos parten del MISMO estado: el pool y el Catálogo del alcance se copian una vez a un snapshot temporal. El adaptador y la proyección leen
  el snapshot; el oráculo trabaja sobre OTRA copia, así que su generación no altera el contexto de los demás. Los orígenes solo se leen.
* Sandbox del oráculo: un audit hook de Python, inerte fuera de su ámbito, BLOQUEA y REGISTRA cualquier escritura, borrado, renombrado o creación de
  directorios fuera de la raíz del oráculo, y toda conexión de red o subproceso. Una violación es un fallo técnico, nunca un resultado.
* Modos (``vanhaus_adoption.catalog_mode``): fuera de SHADOW (LOCAL o REMOTE no autorizado) no hace NADA: ni snapshot, ni generación, ni tráfico.
  La selección técnica (``VANHAUS_SHADOW_CLIENTS``) restringe el alcance; no es autorización de transferencia de datos reales.
* HCA-D04: un contexto inválido bloquea la operación SHADOW (``NOT_EVALUABLE``) y no toca el estado institucional.
* HCA-D09: un resultado ``PARTIALLY_PROJECTED`` se clasifica ``PARTIAL`` y nunca MATCH; se informan alcance solicitado, proyectado, excluido y causas.
* Nada se publica, ni se poda, ni se escribe en el Catálogo; los temporales se eliminan siempre. El runner nunca lanza.
"""
from __future__ import annotations

import contextvars
import hashlib
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from webapp.services import vanhaus_adoption as AD
from webapp.services.assessment_shadow import INTEGRATION_FAILURE, MATCH, MISMATCH, NOT_EVALUABLE

RUNNER_VERSION = "catalog-shadow-runner/v1"
REPORT_CONTRACT = "catalog-shadow-report/v1"
INVOCATION = "HOMOLOGATION"
# Clasificación global: la taxonomía de HCA-1 (MATCH, MISMATCH, NOT_EVALUABLE, INTEGRATION_FAILURE) + las diferencias por nivel y la parcialidad.
CONTRACTUAL_DIFFERENCE, PRESENTATION_DIFFERENCE, CURATION_DIFFERENCE, PARTIAL = (
    "CONTRACTUAL_DIFFERENCE", "PRESENTATION_DIFFERENCE", "CURATION_DIFFERENCE", "PARTIAL")
CLASSIFICATIONS = (MATCH, MISMATCH, CONTRACTUAL_DIFFERENCE, PRESENTATION_DIFFERENCE, CURATION_DIFFERENCE, PARTIAL, NOT_EVALUABLE, INTEGRATION_FAILURE)
LEVELS = ("methodological", "contractual", "presentation_markdown", "presentation_front_matter", "curation")
_CURATION_CODES = frozenset({"CURATION_INVALID", "CURATION_UNREADABLE"})


@dataclass(frozen=True)
class ShadowCase:
    """Evidencia y contexto EXPLÍCITOS. ``only_clients`` en forma de clave del generador (como el adaptador HCA-2A)."""
    pool_root: Path
    catalog_root: Path
    only_clients: tuple[str, ...]
    reactivate: tuple[str, ...] = ()
    client_ref: str | None = None


class SandboxViolation(PermissionError):
    pass


# ─────────────────────────── sandbox del oráculo ───────────────────────────
_SCOPE: contextvars.ContextVar = contextvars.ContextVar("vh_catalog_oracle_sandbox", default=None)
_HOOK = {"installed": False}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_TARGET_EVENTS = {"os.mkdir": (0,), "os.remove": (0,), "os.rmdir": (0,), "shutil.rmtree": (0,), "os.rename": (0, 1), "os.truncate": (0,),
                  "os.chmod": (0,), "os.symlink": (1,), "os.link": (1,), "shutil.copyfile": (1,), "shutil.copytree": (1,), "shutil.move": (0, 1),
                  "os.utime": (0,)}
# Posición del ``dir_fd`` que acompaña a cada ruta en los eventos de auditoría (``None`` = sin ``dir_fd``). En Linux, ``shutil.rmtree`` usa la variante
# segura por descriptor y emite ``os.remove``/``os.rmdir`` con nombres RELATIVOS a ``dir_fd``: se resuelven contra ese directorio, no contra el cwd.
_DIR_FD_ARG = {"os.mkdir": {0: 2}, "os.remove": {0: 1}, "os.rmdir": {0: 1}, "os.rename": {0: 2, 1: 3}, "os.chmod": {0: 2}, "os.symlink": {1: 2},
               "os.link": {0: 2, 1: 3}, "os.utime": {0: 3}}
_FORBIDDEN_EVENTS = frozenset({"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.startfile"})


def _within(path: Any, roots: tuple[str, ...]) -> bool:
    if isinstance(path, int):
        return True                                                        # descriptor ya abierto
    try:
        p = os.path.normcase(os.path.abspath(os.fsdecode(path)))
    except (TypeError, ValueError):
        return False
    return any(p == r or p.startswith(r + os.sep) for r in roots)


def _resolve_dir_fd(path: Any, dir_fd: Any) -> Any:
    """Ruta efectiva de una operación relativa a ``dir_fd``. Si no se puede determinar el directorio del descriptor, ``None`` (fail closed)."""
    if not isinstance(dir_fd, int) or isinstance(path, int):
        return path
    try:
        if os.path.isabs(os.fsdecode(path)):
            return path
        return os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), os.fsdecode(path))
    except (OSError, TypeError, ValueError):
        return None


def _audit(event: str, args: tuple) -> None:
    state = _SCOPE.get()
    if state is None:
        return
    roots, violations = state
    bad = None
    if event in _FORBIDDEN_EVENTS:
        bad = event
    elif event == "open":
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (mode is None and isinstance(flags, int) and flags & _WRITE_FLAGS)
        if writing and not _within(path, roots):
            bad = event
    elif event in _TARGET_EVENTS:
        fds = _DIR_FD_ARG.get(event, {})
        for i in _TARGET_EVENTS[event]:
            if i >= len(args) or args[i] is None:
                continue
            j = fds.get(i)
            target = _resolve_dir_fd(args[i], args[j] if j is not None and j < len(args) else None)
            if target is None or not _within(target, roots):
                bad = event
                break
    if bad:
        violations.append(bad)
        raise SandboxViolation(f"sandbox del oráculo: {bad}")


class _OracleSandbox:
    """Ámbito confinado: solo ``root`` es escribible. Registra violaciones aunque el código legado las capture."""

    def __init__(self, root: Path):
        # La ruta real también: ``/proc/self/fd`` devuelve el destino sin enlaces simbólicos (ver ``_resolve_dir_fd``).
        self.roots = tuple(dict.fromkeys(os.path.normcase(f(root)) for f in (os.path.abspath, os.path.realpath)))
        self.violations: list[str] = []

    def __enter__(self):
        if not _HOOK["installed"]:
            sys.addaudithook(_audit)                                         # permanente pero INERTE fuera de un ámbito activo
            _HOOK["installed"] = True
        self._token = _SCOPE.set((self.roots, self.violations))
        return self

    def __exit__(self, *exc):
        _SCOPE.reset(self._token)
        return False


# ─────────────────────────── utilidades ───────────────────────────
def _sid(text: str) -> str:
    """Identificador SEGURO para telemetría (sin nombres de clientes)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _tree_digest(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for root in paths:
        if not root.exists():
            h.update(f"<absent:{root.name}>".encode())
            continue
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for p in files:
            h.update(p.relative_to(root.parent).as_posix().encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def _in_scope(name: str, keys: frozenset[str]) -> bool:
    from webapp.services import catalog_request_adapter as A
    return A._norm_client(name) in keys


def _source_paths(case: ShadowCase, keys: frozenset[str]) -> list[Path]:
    pool, cat = Path(case.pool_root), Path(case.catalog_root)
    out = [p for p in sorted(pool.iterdir()) if p.is_dir() and _in_scope(p.name, keys)] if pool.is_dir() else []
    if cat.is_dir():
        out += [p for p in sorted(cat.iterdir()) if p.is_dir() and not p.name.startswith(".") and _in_scope(p.name, keys)]
        runs = cat / ".lineage_runs"
        out += [p for p in sorted(runs.iterdir()) if p.is_dir() and _in_scope(p.name, keys)] if runs.is_dir() else []
        out += [cat / ".retired", cat / ".catalog_manifest.json"]
    return out


def _snapshot(case: ShadowCase, keys: frozenset[str], root: Path) -> tuple[Path, Path]:
    """Copia ÚNICA del estado previo del alcance: pool (clientes en alcance), Catálogo (clientes en alcance, ``.lineage_runs`` del alcance, ``.retired``
    y manifiesto). ``symlinks=True``: un enlace se copia como enlace, para que el adaptador lo rechace igual que sobre el original."""
    pool, cat = root / "snapshot" / "pool", root / "snapshot" / "catalog"
    pool.mkdir(parents=True)
    cat.mkdir(parents=True)
    src_pool, src_cat = Path(case.pool_root), Path(case.catalog_root)
    for d in sorted(src_pool.iterdir()) if src_pool.is_dir() else []:
        if d.is_dir() and _in_scope(d.name, keys):
            shutil.copytree(d, pool / d.name, symlinks=True)
    if src_cat.is_dir():
        for d in sorted(src_cat.iterdir()):
            if d.is_dir() and not d.name.startswith(".") and _in_scope(d.name, keys):
                shutil.copytree(d, cat / d.name, symlinks=True)
        runs = src_cat / ".lineage_runs"
        for d in sorted(runs.iterdir()) if runs.is_dir() else []:
            if d.is_dir() and _in_scope(d.name, keys):
                shutil.copytree(d, cat / ".lineage_runs" / d.name, symlinks=True)
        if (src_cat / ".retired").is_dir():
            shutil.copytree(src_cat / ".retired", cat / ".retired", symlinks=True)
        if (src_cat / ".catalog_manifest.json").is_file():
            shutil.copy2(src_cat / ".catalog_manifest.json", cat / ".catalog_manifest.json")
    return pool, cat


def _md_state(cat: Path, keys: frozenset[str]) -> dict[str, str]:
    out = {}
    for d in sorted(cat.iterdir()) if cat.is_dir() else []:
        if d.is_dir() and not d.name.startswith(".") and _in_scope(d.name, keys):
            out.update({p.relative_to(cat).as_posix(): p.read_text(encoding="utf-8") for p in sorted(d.rglob("*.md")) if p.is_file()})
    return out


def _domains(md: dict) -> set[tuple[str, str]]:
    return {tuple(p.split("/")[:2]) for p in md if p.count("/") == 2 and p.split("/")[2].startswith("flujo_")}


def classify(projection_status: str, comparison: dict | None) -> str:
    """Clasificación global. PARTIAL nunca es MATCH; un fallo técnico nunca es divergencia metodológica."""
    if projection_status == "PARTIALLY_PROJECTED":
        return PARTIAL
    if projection_status != "PROJECTED" or not comparison or comparison.get("technical", {}).get("status") != "MATCH":
        return INTEGRATION_FAILURE
    st = {lvl: comparison.get(lvl, {}).get("status") for lvl in LEVELS}
    if st["methodological"] != "MATCH":
        return MISMATCH
    if st["contractual"] != "MATCH":
        return CONTRACTUAL_DIFFERENCE
    if st["curation"] != "MATCH":
        return CURATION_DIFFERENCE
    if st["presentation_markdown"] != "MATCH" or st["presentation_front_matter"] != "MATCH":
        return PRESENTATION_DIFFERENCE
    return MATCH


def _only_portability_gap(cmp_: dict, flows: set[str]) -> bool:
    """¿Las ÚNICAS diferencias son la ausencia de ``portabilidad_bdc`` en flujos con portabilidad NOT_EVALUATED? (rutas de flujo de esos flujos)."""
    if cmp_.get("technical", {}).get("status") not in ("MATCH", "PARTIAL"):
        return False
    meth = cmp_.get("methodological", {}).get("differences", [])
    in_flows = lambda path: any(path.startswith(f + "/flujo_") for f in flows)
    if not meth or any(not (isinstance(d, dict) and in_flows(d.get("path", "")) and d.get("keys") == ["portabilidad_bdc"]) for d in meth):
        return False
    pres = cmp_.get("presentation_markdown", {}).get("differences", []) + cmp_.get("presentation_front_matter", {}).get("differences", [])
    return (all(in_flows(p) for p in pres) and cmp_.get("contractual", {}).get("status") == "MATCH"
            and cmp_.get("curation", {}).get("status") == "MATCH")


# ─────────────────────────── runner ───────────────────────────
def run_catalog_shadow(case: ShadowCase, *, client: Any = None, telemetry: bool = True) -> dict:
    """Ejecuta el circuito y devuelve el reporte ``catalog-shadow-report/v1``. ``client``: objeto con ``build_catalog(body) -> Response`` (por
    defecto, ``VanHausClient`` con la configuración: la futura homologación HTTPS). Nunca lanza; nunca modifica el pool ni el Catálogo."""
    t0 = time.perf_counter()
    times: dict[str, float] = {}
    mode = AD.catalog_mode()
    report: dict[str, Any] = {"contract": REPORT_CONTRACT, "runner_version": RUNNER_VERSION, "invocation": INVOCATION,
                              "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "client_ref": case.client_ref,
                              "mode": {"declared": mode.declared, "effective": mode.effective, "problem": mode.problem},
                              "classification": None, "code": None, "deliberate_divergence": None, "technical_status": None, "execution_id": None,
                              "levels": {}, "scope": {"requested": sorted(case.only_clients), "projected": [], "excluded": []},
                              "signatures": {}, "counts": {}, "durations_s": times, "diagnostics": [], "error": None,
                              "effects": {"sources_unchanged": None, "snapshot_unchanged": None, "temporaries_removed": None, "sandbox_violations": []}}

    def finish(classification: str, code: str | None = None) -> dict:
        report["classification"], report["code"] = classification, code
        return report

    if mode.effective != AD.SHADOW:                                        # LOCAL: nada (sin snapshot, sin generación, sin tráfico)
        report["effects"].update(sources_unchanged=True, temporaries_removed=True)
        return _emit(finish(NOT_EVALUABLE, f"MODE_{mode.effective}" + (f":{mode.problem}" if mode.problem else "")), telemetry)
    from webapp.services import catalog_request_adapter as A
    keys = frozenset(A._norm_client(c) for c in case.only_clients)
    selection = frozenset(A._norm_client(c) for c in AD.technical_selection())
    if not keys or not keys <= selection:
        report["effects"].update(sources_unchanged=True, temporaries_removed=True)
        return _emit(finish(NOT_EVALUABLE, "NOT_IN_TECHNICAL_SELECTION"), telemetry)

    tmp = Path(tempfile.mkdtemp(prefix="vh-catalog-shadow-"))
    sources = _source_paths(case, keys)
    before_sources = _tree_digest(sources)
    try:
        snap_pool, snap_cat = _snapshot(case, keys, tmp)
        snap_digest = _tree_digest([snap_pool, snap_cat])
        times["snapshot"] = round(time.perf_counter() - t0, 3)
        # 1. request (HCA-2A, OMIT)
        try:
            build = A.build_catalog_request(pool_root=snap_pool, catalog_root=snap_cat, only_clients=list(case.only_clients),
                                            reactivate=list(case.reactivate), client_ref=case.client_ref)
        except A.CatalogRequestError as exc:                               # HCA-D04: contexto inválido ⇒ SHADOW bloqueado
            report["diagnostics"].append({"code": "CONTEXT_BLOCKED", "reason": exc.code})
            return finish(NOT_EVALUABLE, f"CONTEXT_BLOCKED:{exc.code}")
        report["signatures"]["request_digest"] = build.digest
        report["counts"]["request"] = {k: build.counters.get(k) for k in ("files", "file_bytes", "body_bytes")}
        # 2. referencia institucional en sandbox (oráculo)
        gc = _preload_reference_modules()
        oracle_cat = tmp / "oracle" / "catalog"
        shutil.copytree(snap_cat, oracle_cat, symlinks=True)
        before_md = _md_state(oracle_cat, keys)
        t = time.perf_counter()
        with _OracleSandbox(oracle_cat) as box:
            try:
                gc.generate_all(snap_pool, oracle_cat, only_clients=set(case.only_clients), reactivate=set(case.reactivate) or None)
                oracle_error = None
            except Exception as exc:  # noqa: BLE001
                oracle_error = type(exc).__name__
        times["reference"] = round(time.perf_counter() - t, 3)
        report["effects"]["sandbox_violations"] = list(box.violations)
        if box.violations:
            return finish(INTEGRATION_FAILURE, "SANDBOX_VIOLATION")
        if oracle_error:
            return finish(NOT_EVALUABLE, f"REFERENCE_FAILED:{oracle_error}")
        oracle_md = _md_state(oracle_cat, keys)
        removed = sorted(_domains(before_md) - _domains(oracle_md))
        report["counts"]["reference_outputs"] = len(oracle_md)
        # 3. VanHaus (fachada compartida; sin reintentos)
        from webapp.services import vanhaus_client as vh
        if client is None:
            settings, why = vh.settings_from_config()
            if settings is None:
                report["error"] = {"code": vh.CONFIG_INVALID, "reason": why}
                return finish(INTEGRATION_FAILURE, f"{vh.CONFIG_INVALID}:{why}")
            client = vh.VanHausClient(settings)
        t = time.perf_counter()
        try:
            resp = client.build_catalog(build.body)
        except vh.VanHausError as exc:
            report["error"] = exc.as_record()
            report["execution_id"] = exc.execution_id
            return finish(INTEGRATION_FAILURE, exc.code if exc.http_status is None else f"{exc.code}:{exc.http_status}")
        times["engine_rtt"] = round(resp.rtt_s, 3)
        times["engine_call"] = round(time.perf_counter() - t, 3)
        report["execution_id"] = resp.execution_id
        report["counts"]["response_bytes"] = resp.response_bytes
        # 4. proyección (HCA-2B) desde el MISMO snapshot
        from webapp.services import catalog_projection as P
        from webapp.services import catalog_projection_compare as K
        t = time.perf_counter()
        pr = P.project_catalog(resp.body, catalog_root=snap_cat, request_digest=build.digest, execution_id=resp.execution_id)
        times["projection"] = round(time.perf_counter() - t, 3)
        report["technical_status"] = pr.status
        report["signatures"].update({"vanhaus": {k: (pr.provenance.get("vanhaus_signatures") or {}).get(k) for k in ("evidence", "result", "context", "policy")},
                                     "representation_digest": pr.representation_digest})
        report["diagnostics"] += [{k: v for k, v in d.items() if k in ("code", "error_code", "materialization_client", "physical_clients")}
                                  for d in pr.diagnostics]
        if pr.status == P.NOT_PROJECTABLE:
            ops = (resp.body or {}).get("operation") or {}
            report["engine"] = {"execution": (ops.get("execution") or {}).get("status"), "admissibility": (ops.get("admissibility") or {}).get("status")}
            if pr.code in (P.RESULT_REJECTED, P.RESULT_FAILED):          # resultado estructurado del motor: no se materializa, no es divergencia
                return finish(NOT_EVALUABLE, f"{pr.code}:{pr.reason}")
            if pr.code in _CURATION_CODES:                                # HCA-D04: fail closed deliberado frente al generador (que lo ignora)
                report["deliberate_divergence"] = "LOCAL_CURATION_FAIL_CLOSED"
                return finish(NOT_EVALUABLE, f"{pr.code}:{pr.reason}")
            return finish(INTEGRATION_FAILURE, f"{pr.code}:{pr.reason}")
        # 5. comparación por niveles (subconjunto válido si es parcial)
        excluded = {d["materialization_client"].casefold(): d for d in pr.diagnostics if d.get("code") == P.CLIENT_IDENTITY_COLLISION}
        keep = lambda path: path.split("/")[0].casefold() not in excluded
        oracle_sub = {p: v for p, v in oracle_md.items() if keep(p)}
        removed_sub = [r for r in removed if r[0].casefold() not in excluded]
        cmp_ = K.compare_projection(status=pr.status, outputs=pr.outputs, oracle=oracle_sub, proposals=pr.proposals, oracle_removed=removed_sub)
        report["levels"] = {lvl: cmp_.get(lvl, {}).get("status") for lvl in LEVELS}
        report["levels"]["technical"] = cmp_.get("technical", {}).get("status")
        report["counts"].update({"projected_outputs": len(pr.outputs), "compared_paths": cmp_.get("compared_paths"), "proposals": len(pr.proposals),
                                 "retired": len(pr.retired)})
        projected = sorted({p.split("/")[0] for p in pr.outputs})
        report["scope"]["projected"] = projected
        report["scope"]["excluded"] = [{"materialization_client": d["materialization_client"], "physical_clients": d["physical_clients"],
                                        "cause": P.CLIENT_IDENTITY_COLLISION} for d in excluded.values()]
        report["effects"]["snapshot_unchanged"] = _tree_digest([snap_pool, snap_cat]) == snap_digest
        not_evaluated = {d["flow"] for d in pr.diagnostics if d.get("code") == "PORTABILITY_NOT_EVALUATED"}
        if not_evaluated and _only_portability_gap(cmp_, not_evaluated):
            # Impedimento TÉCNICO del motor (política ausente o inválida): la dimensión queda fuera, el resto coincide. Nunca MATCH ni MISMATCH.
            report["scope"]["excluded_dimensions"] = [{"dimension": "portabilidad_bdc", "cause": "PORTABILITY_NOT_EVALUATED", "flows": len(not_evaluated)}]
            return finish(PARTIAL, "PORTABILITY_NOT_EVALUATED")
        return finish(classify(pr.status, cmp_))
    except Exception as exc:  # noqa: BLE001 - el runner nunca lanza ni afecta al resultado local
        return finish(INTEGRATION_FAILURE, f"RUNNER_ERROR:{type(exc).__name__}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        report["effects"]["temporaries_removed"] = not tmp.exists()
        report["effects"]["sources_unchanged"] = _tree_digest(sources) == before_sources
        times["total"] = round(time.perf_counter() - t0, 3)
        _emit(report, telemetry)


def _emit(report: dict, telemetry: bool) -> dict:
    """Telemetría v2 de la capacidad ``catalog`` (solo metadatos operacionales; sin pools, CSN, SQL, curaduría, notas ni respuestas). Una vez por
    ejecución: en el camino principal la emite el ``finally``; los caminos que terminan antes del snapshot la emiten directamente."""
    if telemetry:
        from webapp.services import vanhaus_telemetry as T
        T.write("catalog", None, {
            "ts": report["ts"], "client_ref": report["client_ref"], "execution_id": report["execution_id"],
            "comparison": report["classification"], "error_code": report["code"], "error": report["error"],
            "case": {"scope": [_sid(c) for c in report["scope"]["requested"]], "projected": [_sid(c) for c in report["scope"]["projected"]],
                     "excluded": [{"client": _sid(x["materialization_client"]), "cause": x["cause"]} for x in report["scope"]["excluded"]],
                     "technical_status": report["technical_status"], "mode": report["mode"]["effective"], "invocation": INVOCATION},
            "levels": dict(report["levels"]), "diff_paths": [lvl for lvl, st in report["levels"].items() if st not in (None, "MATCH")],
            "signatures": dict(report["signatures"]), "durations_s": dict(report["durations_s"]), "sizes": dict(report["counts"])})
    return report


def _preload_reference_modules():
    """Importa ANTES del sandbox lo que el generador importa de forma perezosa (un ``.pyc`` escrito dentro del ámbito sería una violación)."""
    from tools.catalog import generate_catalog as gc
    for name in ("core.atomic_io", "tools.catalog.publication_txn", "tools.catalog.catalog_service", "tools.catalog.catalog_retirement",
                 "tools.catalog.portability_bdc"):
        try:
            __import__(name)
        except Exception:  # noqa: BLE001 - si no existe, el generador usará su propio camino (y el sandbox lo vigila)
            pass
    return gc
