"""Catalog REMOTE (HCA-4/6B): VanHaus es el EJECUTOR de la construcción metodológica del Catálogo de Dominios; el Hub conserva gobierno, curaduría,
presentación, manifiesto incremental, poda, APIs y persistencia.

Sustituye a ``generate_catalog.generate_all`` (congelado: NO se modifica ni se invoca con el ejecutor REMOTE) con la MISMA firma y la misma orquestación
institucional. Ejecutor (CIS-01, ``vanhaus_adoption.resolve``): REMOTE ⇒ todos los clientes del alcance; LOCAL ⇒ este módulo no aplica (generador de
siempre); configuración inválida ⇒ ``CatalogRemoteError(CONFIG_INVALID:<motivo>)`` sin escribir nada.
  1. Agrupación por ``(cliente, dominio)`` idéntica a ``generate_all`` (mismas primitivas: ``_client_domain_for``, ``CATALOG_IGNORED_DIRS``, ``DP_*``).
  2. Manifiesto incremental (``.catalog_manifest.json``): mismas entradas ``{cliente, dominio, signature}`` (``_files_signature``) y la misma regla de salto
     (firma igual + salidas existentes + generador igual). Un cliente sin cambios NO genera solicitud (cada una consume créditos). Esa regla no
     reconoce un «General» segmentado por modelo; para ese caso se guarda, en la clave PROPIA ``remote`` del manifiesto, la huella de lo que define el
     resultado (evidencia, nombres gobernados y retiros) y las salidas escritas: si todo sigue igual y en disco, tampoco se solicita. El manifiesto se
     guarda al terminar CADA cliente: si la corrida se corta, la siguiente no vuelve a solicitar los ya construidos.
     REINICIO: un Catálogo parcial no se publica, así que ese avance local puede perderse. El resultado consumido de cada cliente queda en
     ``vanhaus-governed/results/`` (identidad + respuesta) hasta que el Catálogo esté confirmado (``release_results``): la corrida siguiente lo
     vuelve a aplicar sin solicitar ni consumir.
  3. Por cliente que cambió: ``catalog_request_adapter.build_catalog_request`` (HCA-2A, OMIT, contexto institucional) → ``VanHausClient.build_catalog``
     (una solicitud, sin reintentos) → ``catalog_projection.project_catalog`` (HCA-2B: Markdown institucional + fusión LOCAL de la curaduría). Solo un
     resultado ``PROJECTED`` se acepta (nunca parcial) → materialización en STAGING → escritura atómica de cada ``.md`` → propuestas ``obsolete_outputs`` del
     motor aplicadas como lo hacía el generador (``rmtree`` de dominios superados con ``flujo_*.md``) → poda institucional (``_prune_stale_domain_outputs``).
  4. ``_sync_apis`` y guardado del manifiesto, igual que el generador.
Cualquier fallo de un cliente ANTES de escribir ⇒ ``CatalogRemoteError`` (el llamador —unidad de publicación o administración— no escribe nada de ese
cliente: se conservan los activos válidos). Nunca hay fallback LOCAL.
Concurrencia: corre dentro del ``writer_lock`` que ya retienen los llamadores (publicación / administración), igual que ``generate_all``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

log = logging.getLogger(__name__)

EXECUTOR_REMOTE = "VANHAUS_REMOTE"
REMOTE_STATE = "remote"                                                # clave propia del manifiesto: {cliente: {"fingerprint", "outputs"}}


class CatalogRemoteError(RuntimeError):
    """VanHaus no construyó satisfactoriamente el Catálogo de un cliente; nada de ese cliente se escribió. ``code`` estable (sin datos sensibles)."""

    def __init__(self, code: str):
        self.code = code
        text = code
        if code.startswith("RESULT_UNAVAILABLE"):                          # único desenlace que pide una decisión: el motivo viaja en el mensaje
            from webapp.services import assessment_remote as RM
            text = RM.failure_message(code)
        super().__init__(text)


def _gc():
    from tools.catalog import generate_catalog as gc
    return gc


def remote_clients(client_keys: set[str]) -> set[str]:
    """Clientes (``client_dir`` del generador) cuyo Catálogo construye el servicio: TODOS los del alcance con un ejecutor no LOCAL (REMOTE o configuración
    inválida, que falla de forma explícita); ninguno con LOCAL. Sin allowlists: la autorización es la institucional existente."""
    from webapp.services import vanhaus_adoption as adoption
    return set() if adoption.resolve().local else set(client_keys)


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
    if adoption.resolve().local:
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


def _ref(client: str) -> str:
    from webapp.services import vanhaus_client as vh
    return vh.operation_ref("catalog", client)                            # estable entre reintentos (identidad gobernada)


def _remote_client(inbound_root: Path, out_root: Path, client: str, reactivate: set[str] | None, *, operation: str | None = None,
                   transport: Any = None) -> tuple[Any, dict]:
    """(``ProjectionResult`` PROJECTED, registro) de UN cliente. No escribe. Lanza ``CatalogRemoteError``."""
    from webapp.services import catalog_projection as CP
    from webapp.services import catalog_request_adapter as A
    from webapp.services import vanhaus_client as vh
    from webapp.services import vanhaus_observability as OBS
    t0 = time.perf_counter()
    ref = _ref(client)
    op_body: Any = None                                                   # OBS-01: operación del motor (para el diagnóstico de un fallo)
    rec: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "path": None, "executor": EXECUTOR_REMOTE, "client_ref": ref,
                           "case": {"client_dir": client}, "ruleset": None, "execution_id": None, "comparison": None, "error_code": None, "error": None,
                           "signatures": {}, "diff_paths": [], "durations_s": {}, "sizes": {}}
    from webapp.services import vanhaus_adoption as adoption
    try:
        executor = adoption.resolve()
        if executor.error_code:
            raise CatalogRemoteError(executor.error_code)
        settings, why = vh.settings_from_config()
        if settings is None:
            raise CatalogRemoteError(f"CONFIG_INVALID:{why}")
        ledger = vh.GovernedLedger.for_config()

        def keep(entry: dict, data: bytes) -> bool:
            return ledger.keep_result(entry, ref, operation, data)
        try:
            kept = ledger.kept_result("catalog", ref, operation) if operation else None
        except vh.VanHausError as exc:
            rec["error"] = exc.as_record()
            raise CatalogRemoteError(vh.failure_code(exc)) from None
        if kept:                                                          # consumido en una corrida que no quedó firme: se aplica, no se vuelve a pedir
            doc, entry = vh._json(kept["data"]), kept["entry"]
            xid = entry.get("execution_id")
            rec["transport"] = {"mode": "GOVERNED", "recovered": True, "governed_execution_id": xid}
            resp = vh.Response(status=200, body=doc, execution_id=(doc.get("execution_id") if isinstance(doc, dict) else None) or xid,
                               response_bytes=len(kept["data"]), rtt_s=0.0)
            digest = entry.get("request_digest")
        else:
            vclient = vh.VanHausClient(settings, transport=transport)
            try:
                plan = adoption.transport_plan(transport=transport)            # CIS-01: el plan negociado de la operación (sin consulta redundante)
            except adoption.PreflightError as exc:
                rec["error"] = exc.error
                raise CatalogRemoteError(exc.code) from None
            rec["transport"] = plan.record()
            limits = {"max_body_bytes": plan.max_decoded_bytes, "max_files": plan.max_files, "max_file_bytes": plan.max_file_bytes}
            try:
                build = A.build_catalog_request(pool_root=inbound_root, catalog_root=out_root, only_clients=[client], reactivate=sorted(reactivate or ()),
                                                client_ref=ref, **limits)
            except A.CatalogRequestError as exc:
                raise CatalogRemoteError(f"REQUEST:{exc.code}" + (f":{exc.reason}" if exc.reason else "")) from None
            rec["sizes"] = {"files": build.counters["files"], "file_bytes": build.counters["file_bytes"], "body_bytes": build.counters["body_bytes"]}
            try:
                resp = vclient.build_catalog(build.body, plan=plan, shape_checked=True,   # el adaptador ya verificó la forma de ESTE cuerpo
                                             keep=keep if operation else None, client_ref=ref, label=client)
            except vh.VanHausError as exc:
                rec["error"] = exc.as_record()
                rec["transport"] = {**rec["transport"], **(vclient.last_transport or {})}
                if exc.code == vh.LIMIT_EXCEEDED:
                    raise CatalogRemoteError(f"REQUEST:{A.LIMIT_EXCEEDED}:{exc.reason}") from None
                raise CatalogRemoteError(vh.failure_code(exc)) from None
            digest = build.digest
        rec["transport"] = {**rec["transport"], **(resp.transport or {})}
        rec["execution_id"] = resp.execution_id
        rec["durations_s"]["rtt"] = round(resp.rtt_s, 3)
        rec["sizes"]["response_bytes"] = resp.response_bytes
        op_body = resp.body.get("operation") if isinstance(resp.body, dict) else None
        rec["resources"] = OBS.resources_summary(resp.body)               # OBS-01: execution-resources/v1 de VanHaus (fuera de firmas)
        proj = CP.project_catalog(resp.body, catalog_root=out_root, request_digest=digest, execution_id=resp.execution_id)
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


def _fingerprint(out_root: Path, client: str, sigs: dict) -> str | None:
    """Huella de TODO lo que define el Catálogo de un cliente: evidencia (firmas), nombres gobernados y retiros aplicables. ``None`` si el contexto no puede
    leerse: no se saltea y la construcción de la solicitud informa el motivo."""
    from webapp.services import catalog_request_adapter as A
    try:
        context = [sigs, A.governed_names(out_root, client), A.retired_context(out_root, frozenset({client}))[0]]
    except A.CatalogRequestError:
        return None
    return hashlib.sha256(json.dumps(context, ensure_ascii=True, sort_keys=True).encode("ascii")).hexdigest()


def _already_built(out_root: Path, state: Any, fingerprint: str | None) -> bool:
    if not (isinstance(state, dict) and fingerprint and state.get("fingerprint") == fingerprint):
        return False
    outputs = state.get("outputs")
    return isinstance(outputs, list) and bool(outputs) and all(out_root.joinpath(*PurePosixPath(str(o)).parts).is_file() for o in outputs)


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
    return {"written": len(written), "superseded": superseded, "produced_domains": sorted(produced), "outputs": sorted(str(r) for r in written)}


def release_results(client: str | None = None) -> None:
    """El Catálogo (todo, o el de ``client``) quedó confirmado en la persistencia: los resultados guardados para recuperarlo ya no hacen falta."""
    from webapp.services import vanhaus_client as vh
    try:
        vh.GovernedLedger.for_config().release_results("catalog", None if client is None else [_ref(client)])
    except Exception as exc:  # noqa: BLE001 — limpieza: nunca rompe un Catálogo ya firme
        log.warning("vanhaus_remote catalog: no se pudieron descartar los resultados guardados: %s", type(exc).__name__)


def regenerate(inbound_root, out_root, *, only_clients: set[str] | None = None, reactivate: set[str] | None = None, transport: Any = None) -> str:
    """Misma firma y semántica institucional que ``generate_all``, con el servicio metodológico como ejecutor. Lanza ``CatalogRemoteError``."""
    gc = _gc()
    inbound_root, out_root = Path(inbound_root), Path(out_root)
    groups = _groups(inbound_root)
    if not groups:
        return f"Sin .json bajo {inbound_root}. Nada que generar."
    all_keys = {c.replace(" ", "_") for c, _d in groups}
    scope = all_keys if only_clients is None else all_keys & set(only_clients)
    remote = remote_clients(scope)
    lines: list[str] = []
    generator_sig = gc._catalog_generator_signature()
    manifest = gc._load_catalog_manifest(out_root)
    force_all = manifest.get("generator_sha256") != generator_sig
    entries = dict(manifest.get("flows", {})) if not force_all else {}
    states = dict(manifest.get(REMOTE_STATE) or {}) if not force_all else {}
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
        fingerprint = _fingerprint(out_root, client, sigs)
        if not unchanged:
            unchanged = (all(entries.get(k, {}).get("signature") == s for k, s in sigs.items())
                         and _already_built(out_root, states.get(client), fingerprint))
        if unchanged and not reactivate:
            skipped += len(sigs)
            lines.append(f"[OK] {client}: sin cambios (REMOTE no solicitado; manifiesto incremental)")
            continue
        operation = hashlib.sha256(json.dumps([fingerprint, sorted(reactivate or ()), generator_sig]).encode("ascii")).hexdigest() if fingerprint else None
        proj, rec = _remote_client(inbound_root, out_root, client, reactivate, operation=operation, transport=transport)
        counts = _apply(out_root, client, proj)
        for (c, d) in cgroups:
            entries[f"{c}/{d}"] = {"cliente": c.replace("_", " "), "dominio": d.replace("_", " "), "signature": sigs[f"{c}/{d}"]}
        states[client] = {"fingerprint": fingerprint, "outputs": counts["outputs"]}
        # Avance durable por cliente: los del alcance aún no construidos con este generador quedan fuera (se solicitan en la próxima corrida).
        current = gc._load_catalog_manifest(out_root)
        others = {k: v for k, v in current.get("flows", {}).items() if k.split("/")[0].replace(" ", "_") not in remote}
        gc._save_catalog_manifest(out_root, {**current, "generator_sha256": generator_sig, REMOTE_STATE: states,
                                             "flows": {**others, **{k: v for k, v in entries.items() if k.split("/")[0].replace(" ", "_") in remote}}})
        generated += len(cgroups)
        lines.append(f"[OK] {client}: Catálogo REMOTE (motor metodológico, exec {rec.get('execution_id')}): {counts['written']} archivo(s), "
                     f"{len(counts['produced_domains'])} dominio(s), {counts['superseded']} dominio(s) superado(s)"
                     + (" · recuperado sin consumir" if rec["transport"].get("recovered") else ""))
    pruned = gc._prune_stale_domain_outputs(out_root, expected_dirs, explicit_client_dirs, current_client_dirs, remote if only_clients is not None else None) \
        if remote else 0
    apis = gc._sync_apis(inbound_root, out_root) if remote else 0
    if remote:
        current = gc._load_catalog_manifest(out_root)                     # conserva las entradas de clientes fuera del alcance
        merged = {**current.get("flows", {}), **{k: v for k, v in entries.items() if k.split("/")[0].replace(" ", "_") in remote}}
        gc._save_catalog_manifest(out_root, {**current, "generator_sha256": generator_sig, "flows": merged, REMOTE_STATE: states})
    summary = f"Catálogo regenerado ({generated} flujo(s) REMOTE, {skipped} sin cambios):"
    tail = (f"\n[limpieza] {pruned} salida(s) de dominio obsoleta(s) removida(s)." if pruned else "") + (f"\n+ {apis} código(s) CDS (APIs/) sincronizado(s)." if apis else "")
    return summary + "\n" + "\n".join(lines) + tail
