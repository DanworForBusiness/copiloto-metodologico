"""Catalog REMOTE (HCA-4/6B): VanHaus es el EJECUTOR de la construcción metodológica del Catálogo de Dominios; el Hub conserva gobierno, curaduría,
presentación, manifiesto incremental, poda, APIs y persistencia.

Sustituye a ``generate_catalog.generate_all`` (congelado: NO se modifica ni se invoca para los clientes REMOTE) con la MISMA firma y la misma orquestación
institucional, y la usa SOLO para los clientes que no están autorizados (siguen LOCAL):
  1. Agrupación por ``(cliente, dominio)`` idéntica a ``generate_all`` (mismas primitivas: ``_client_domain_for``, ``CATALOG_IGNORED_DIRS``, ``DP_*``).
  2. Manifiesto incremental (``.catalog_manifest.json``): mismas entradas ``{cliente, dominio, signature}`` (``_files_signature``) y la misma regla de salto
     (firma igual + salidas existentes + generador igual). Un cliente sin cambios NO genera solicitud.
  3. Por cliente que cambió: ``catalog_request_adapter.build_catalog_request`` (HCA-2A, OMIT, contexto institucional) → ``VanHausClient.build_catalog``
     (una solicitud, sin reintentos) → ``catalog_projection.project_catalog`` (HCA-2B: Markdown institucional + fusión LOCAL de la curaduría). Solo un
     resultado ``PROJECTED`` se acepta (nunca parcial) → materialización en STAGING → escritura atómica de cada ``.md`` → propuestas ``obsolete_outputs`` del
     motor aplicadas como lo hacía el generador (``rmtree`` de dominios superados con ``flujo_*.md``) → poda institucional (``_prune_stale_domain_outputs``).
  4. ``_sync_apis`` y guardado del manifiesto, igual que el generador.
Cualquier fallo de un cliente ANTES de escribir ⇒ ``CatalogRemoteError`` (el llamador —unidad de publicación o administración— no escribe nada de ese
cliente: se conservan los activos válidos). ``VANHAUS_REMOTE_FALLBACK=LOCAL`` (explícito) ⇒ ese cliente se regenera con ``generate_all`` y queda trazado.
Concurrencia: corre dentro del ``writer_lock`` que ya retienen los llamadores (publicación / administración), igual que ``generate_all``.
"""
from __future__ import annotations

import logging
import shutil
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

log = logging.getLogger(__name__)

EXECUTOR_REMOTE, EXECUTOR_LOCAL_FALLBACK = "VANHAUS_REMOTE", "LOCAL_FALLBACK"


class CatalogRemoteError(RuntimeError):
    """VanHaus no construyó satisfactoriamente el Catálogo de un cliente; nada de ese cliente se escribió. ``code`` estable (sin datos sensibles)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _gc():
    from tools.catalog import generate_catalog as gc
    return gc


def remote_clients(client_keys: set[str]) -> set[str]:
    """Clientes (``client_dir`` del generador) para los que el Catálogo es REMOTE: modo efectivo + autorización expresa por cliente."""
    from webapp.services import vanhaus_adoption as adoption
    if not adoption.catalog_remote_effective():
        return set()
    allowed = adoption.remote_authorized_clients()
    return {c for c in client_keys if c in allowed or c.replace("_", " ") in allowed}


def _groups(inbound_root: Path) -> dict[tuple[str, str], dict]:
    """Misma agrupación que ``generate_all`` (gc:1876-1894)."""
    gc = _gc()

    def eligible(parts) -> bool:
        return (not any(gc._catalog_dir_kind(part) in gc.CATALOG_IGNORED_DIRS for part in parts[:-1])
                and not (parts and parts[0].upper().startswith("DP_")))
    groups: dict[tuple[str, str], dict] = {}
    for p in inbound_root.rglob("*.json"):
        parts = p.relative_to(inbound_root).parts
        if eligible(parts) and (cd := gc._client_domain_for(parts)) is not None:
            groups.setdefault(cd, {"jsons": [], "txts": []})["jsons"].append(p)
    for p in inbound_root.rglob("*.txt"):
        parts = p.relative_to(inbound_root).parts
        if eligible(parts) and (cd := gc._client_domain_for(parts)) is not None and cd in groups:
            groups[cd]["txts"].append(p)
    return groups


def applies(inbound_root: Path, only_clients: set[str] | None) -> bool:
    """¿Algún cliente del alcance va por REMOTE? (sin I/O de red)."""
    from webapp.services import vanhaus_adoption as adoption
    if not adoption.catalog_remote_effective():
        return False
    keys = {c.replace(" ", "_") for c, _d in _groups(Path(inbound_root))}
    if only_clients is not None:
        keys &= set(only_clients)
    return bool(remote_clients(keys))


def _record(rec: dict) -> None:
    try:
        from webapp.services import vanhaus_telemetry as TL
        TL.write("catalog", None, rec)
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_remote catalog registro omitido: %s", type(exc).__name__)


def _remote_client(inbound_root: Path, out_root: Path, client: str, reactivate: set[str] | None, *, transport: Any = None) -> tuple[Any, dict]:
    """(``ProjectionResult`` PROJECTED, registro) de UN cliente. No escribe. Lanza ``CatalogRemoteError``."""
    from webapp.services import catalog_projection as CP
    from webapp.services import catalog_request_adapter as A
    from webapp.services import vanhaus_client as vh
    from webapp.services import vanhaus_observability as OBS
    t0 = time.perf_counter()
    ref = uuid.uuid4().hex
    op_body: Any = None                                                   # OBS-01: operación del motor (para el diagnóstico de un fallo)
    rec: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "path": None, "executor": EXECUTOR_REMOTE, "client_ref": ref,
                           "case": {"client_dir": client}, "ruleset": None, "execution_id": None, "comparison": None, "error_code": None, "error": None,
                           "signatures": {}, "diff_paths": [], "durations_s": {}, "sizes": {}}
    try:
        settings, why = vh.settings_from_config()
        if settings is None:
            raise CatalogRemoteError(f"CONFIG_INVALID:{why}")
        vclient = vh.VanHausClient(settings, transport=transport)
        try:
            plan = vclient.transport_plan()                               # CAP-01.B: representación y límites ANTES de construir
        except vh.VanHausError as exc:
            rec["error"] = exc.as_record()
            raise CatalogRemoteError("CAPABILITIES:" + (exc.code if exc.http_status is None else f"{exc.code}:{exc.http_status}")) from None
        rec["transport"] = plan.record()
        try:
            build = A.build_catalog_request(pool_root=inbound_root, catalog_root=out_root, only_clients=[client], reactivate=sorted(reactivate or ()),
                                            client_ref=ref, max_body_bytes=plan.max_decoded_bytes)
        except A.CatalogRequestError as exc:
            raise CatalogRemoteError(f"REQUEST:{exc.code}" + (f":{exc.reason}" if exc.reason else "")) from None
        rec["sizes"] = {"files": build.counters["files"], "file_bytes": build.counters["file_bytes"], "body_bytes": build.counters["body_bytes"]}
        try:
            resp = vclient.build_catalog(build.body, plan=plan, shape_checked=True)   # el adaptador ya verificó la forma de ESTE cuerpo
        except vh.VanHausError as exc:
            rec["error"] = exc.as_record()
            rec["transport"] = {**rec["transport"], **(vclient.last_transport or {})}
            if exc.code == vh.LIMIT_EXCEEDED:
                raise CatalogRemoteError(f"REQUEST:{A.LIMIT_EXCEEDED}:{exc.reason}") from None
            raise CatalogRemoteError(exc.code if exc.http_status is None else f"{exc.code}:{exc.http_status}") from None
        rec["transport"] = {**rec["transport"], **(resp.transport or {})}
        rec["execution_id"] = resp.execution_id
        rec["durations_s"]["rtt"] = round(resp.rtt_s, 3)
        rec["sizes"]["response_bytes"] = resp.response_bytes
        op_body = resp.body.get("operation") if isinstance(resp.body, dict) else None
        rec["resources"] = OBS.resources_summary(resp.body)               # OBS-01: execution-resources/v1 de VanHaus (fuera de firmas)
        proj = CP.project_catalog(resp.body, catalog_root=out_root, request_digest=build.digest, execution_id=resp.execution_id)
        if proj.status != CP.PROJECTED:                                  # nunca una proyección parcial como sustitución de un Catálogo íntegro
            raise CatalogRemoteError(f"PROJECTION:{proj.status}:{proj.code}")
        rec["signatures"] = {k: v for k, v in (proj.provenance.get("vanhaus_signatures") or {}).items() if k in ("evidence", "result", "context", "policy")}
        return proj, rec
    except CatalogRemoteError as exc:
        rec["error_code"] = exc.code
        rec["diagnostic"] = OBS.diagnostic(code=exc.code, execution_id=rec["execution_id"], operation=op_body)   # OBS-01 B2: no se pierde
        raise
    finally:
        rec["durations_s"]["total"] = round(time.perf_counter() - t0, 3)
        _record(rec)
        OBS.record("catalog", execution_id=rec["execution_id"], status=((op_body or {}).get("execution") or {}).get("status") or "NOT_EXECUTED",
                   diag=rec.get("diagnostic"), resources=rec.get("resources"),
                   hub={"total_s": rec["durations_s"].get("total"), "rtt_s": rec["durations_s"].get("rtt"),
                        "response_bytes": rec["sizes"].get("response_bytes"), "body_bytes": rec["sizes"].get("body_bytes")})


def _write_text_atomic(path: Path, text: str) -> None:
    try:
        from core import atomic_io
        atomic_io.write_text(path, text)
    except ImportError:  # pragma: no cover
        path.write_text(text, encoding="utf-8")


def _apply(out_root: Path, client: str, proj: Any) -> dict:
    """Escribe los outputs ya materializados en STAGING (verificados) y aplica las propuestas de outputs superados. Devuelve conteos."""
    from webapp.services import catalog_projection as CP
    staging = Path(tempfile.mkdtemp(prefix="vh-catalog-stage-"))
    try:
        written = CP.materialize(proj, staging, forbidden_roots=(out_root,))
        for rel in written:                                               # todo se valida antes; luego escritura atómica archivo por archivo
            target = out_root.joinpath(*PurePosixPath(rel).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_text_atomic(target, staging.joinpath(*PurePosixPath(rel).parts).read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    superseded = 0
    produced = {PurePosixPath(r).parts[1] for r in written if PurePosixPath(r).parts[0] == client}
    for p in proj.proposals:                                              # = rmtree de dominios superados del generador (solo carpetas con flujo_*.md)
        if p.get("client_dir", "").replace(" ", "_") != client or p.get("domain_dir") in produced:
            continue
        d = out_root / client / p["domain_dir"]
        if d.is_dir() and not d.is_symlink() and any(d.glob("flujo_*.md")):
            shutil.rmtree(d, ignore_errors=True)
            superseded += 1
    return {"written": len(written), "superseded": superseded, "produced_domains": sorted(produced)}


def regenerate(inbound_root, out_root, *, only_clients: set[str] | None = None, reactivate: set[str] | None = None, transport: Any = None) -> str:
    """Misma firma y semántica institucional que ``generate_all``; clientes autorizados por VanHaus, el resto LOCAL. Lanza ``CatalogRemoteError``."""
    from webapp.services import vanhaus_adoption as adoption
    gc = _gc()
    inbound_root, out_root = Path(inbound_root), Path(out_root)
    groups = _groups(inbound_root)
    if not groups:
        return f"Sin .json bajo {inbound_root}. Nada que generar."
    all_keys = {c.replace(" ", "_") for c, _d in groups}
    scope = all_keys if only_clients is None else all_keys & set(only_clients)
    remote = remote_clients(scope)
    local = scope - remote
    lines: list[str] = []
    if local:                                                             # clientes no autorizados: el generador institucional de siempre
        lines.append(str(gc.generate_all(inbound_root, out_root, only_clients=local, reactivate=reactivate)))
    generator_sig = gc._catalog_generator_signature()
    manifest = gc._load_catalog_manifest(out_root)
    force_all = manifest.get("generator_sha256") != generator_sig
    entries = dict(manifest.get("flows", {})) if not force_all else {}
    expected_dirs, explicit_client_dirs, current_client_dirs = set(), set(), set()
    for (cliente_dir, dominio_dir) in groups:
        key = cliente_dir.replace(" ", "_")
        current_client_dirs.add(key)
        if dominio_dir.replace("_", " ") != "General":
            explicit_client_dirs.add(key)
            expected_dirs.add((key, dominio_dir.replace("_", " ").replace(" ", "_")))
    generated = skipped = 0
    for client in sorted(remote):
        cgroups = {k: g for k, g in groups.items() if k[0].replace(" ", "_") == client}
        sigs = {f"{c}/{d}": gc._files_signature(g["jsons"] + g["txts"], inbound_root) for (c, d), g in cgroups.items()}
        unchanged = all(entries.get(k, {}).get("signature") == s and gc._catalog_outputs_exist(out_root, k.split("/")[0].replace("_", " "),
                                                                                             k.split("/")[1].replace("_", " "))
                        for k, s in sigs.items())
        if unchanged and not reactivate:
            skipped += len(sigs)
            lines.append(f"[OK] {client}: sin cambios (REMOTE no solicitado; manifiesto incremental)")
            continue
        try:
            proj, rec = _remote_client(inbound_root, out_root, client, reactivate, transport=transport)
        except CatalogRemoteError as exc:
            if adoption.remote_fallback() == "LOCAL":                       # fallback EXPLÍCITO (HCA-D23: nunca automático en producción)
                lines.append(f"[LOCAL_FALLBACK] {client}: el motor metodológico no ejecutó ({exc.code}); generador LOCAL")
                lines.append(str(gc.generate_all(inbound_root, out_root, only_clients={client}, reactivate=reactivate)))
                manifest = gc._load_catalog_manifest(out_root)
                entries.update({k: v for k, v in manifest.get("flows", {}).items() if k.split("/")[0].replace(" ", "_") == client})
                continue
            raise
        counts = _apply(out_root, client, proj)
        for (c, d) in cgroups:
            entries[f"{c}/{d}"] = {"cliente": c.replace("_", " "), "dominio": d.replace("_", " "), "signature": sigs[f"{c}/{d}"]}
        generated += len(cgroups)
        lines.append(f"[OK] {client}: Catálogo REMOTE (motor metodológico, exec {rec.get('execution_id')}): {counts['written']} archivo(s), "
                     f"{len(counts['produced_domains'])} dominio(s), {counts['superseded']} dominio(s) superado(s)")
    pruned = gc._prune_stale_domain_outputs(out_root, expected_dirs, explicit_client_dirs, current_client_dirs, remote if only_clients is not None else None) \
        if remote else 0
    apis = gc._sync_apis(inbound_root, out_root) if remote else 0
    if remote:
        current = gc._load_catalog_manifest(out_root)                     # conserva entradas que el pase LOCAL haya escrito
        merged = {**current.get("flows", {}), **{k: v for k, v in entries.items() if k.split("/")[0].replace(" ", "_") in remote}}
        gc._save_catalog_manifest(out_root, {**current, "generator_sha256": generator_sig, "flows": merged})
    summary = f"Catálogo regenerado ({generated} flujo(s) REMOTE, {skipped} sin cambios):"
    tail = (f"\n[limpieza] {pruned} salida(s) de dominio obsoleta(s) removida(s)." if pruned else "") + (f"\n+ {apis} código(s) CDS (APIs/) sincronizado(s)." if apis else "")
    return summary + "\n" + "\n".join(lines) + tail
