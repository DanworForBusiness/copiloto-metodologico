"""
admin_tools.py
==============
Capa fina para las "Herramientas de gestión" (Analítica interna) del panel
diagnóstico. Orquesta in-process — sin subprocess y sin BD — las utilidades que
en el Streamlit original vivían en ui/tools_panel.py.

Dos familias:

1. Export runtime — empaqueta los directorios efímeros (feedback_log, activity_log,
   case_library) en un ZIP descargable antes de un redeploy/reinicio en DO. Copia
   fiel de las funciones de legacy:ui/tools_panel.py.

2. Análisis / propuestas — reusa los scripts CLI de la raíz (analyze_cases.py,
   analyze_feedback.py, propose_tree_updates.py, propose_content_updates.py)
   ejecutando su main() in-process y capturando su salida (el mismo texto que el
   legacy mostraba al correrlos por subprocess). No se duplica lógica ni se tocan
   los scripts; los flags se pasan por argv.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path

from config import ACTIVITY_LOG_DIR, CASE_LIBRARY_DIR, FEEDBACK_LOG_DIR
from core import remote_store


# =========================================================
# 1. Export runtime  (copia fiel de legacy:ui/tools_panel.py)
# =========================================================

_RUNTIME_EXPORT_DIRS = (
    ("feedback_log", FEEDBACK_LOG_DIR),
    ("activity_log", ACTIVITY_LOG_DIR),
    ("case_library", CASE_LIBRARY_DIR),
)


def _format_bytes(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{num_bytes} B"


def _iter_runtime_files(root: Path) -> list[Path]:
    if not root.exists() or not root.is_dir():
        return []
    return sorted(
        p for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )


def runtime_inventory() -> tuple[list[dict], int, int, float | None]:
    """Inventario por carpeta: filas + totales + mtime más reciente."""
    rows: list[dict] = []
    total_files = 0
    total_size = 0
    latest_mtime: float | None = None

    for label, root in _RUNTIME_EXPORT_DIRS:
        files = _iter_runtime_files(root)
        size = sum(p.stat().st_size for p in files)
        mtimes = [p.stat().st_mtime for p in files]
        latest = max(mtimes) if mtimes else None
        rows.append({
            "carpeta": label,
            "path": str(root),
            "archivos": len(files),
            "tamano": _format_bytes(size),
            "ultimo_cambio": (
                datetime.fromtimestamp(latest).strftime("%Y-%m-%d %H:%M:%S")
                if latest else "-"
            ),
        })
        total_files += len(files)
        total_size += size
        if latest is not None:
            latest_mtime = latest if latest_mtime is None else max(latest_mtime, latest)

    return rows, total_files, total_size, latest_mtime


def runtime_export_zip() -> bytes:
    """ZIP en memoria con manifest.json + los archivos de cada carpeta runtime."""
    rows, total_files, total_size, latest_mtime = runtime_inventory()
    generated_at = datetime.now().isoformat(timespec="seconds")
    manifest = {
        "generated_at": generated_at,
        "total_files": total_files,
        "total_size_bytes": total_size,
        "latest_mtime": latest_mtime,
        "folders": rows,
        "note": "Export manual de archivos runtime locales/efimeros antes de redeploy o reinicio.",
    }

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for label, root in _RUNTIME_EXPORT_DIRS:
            for path in _iter_runtime_files(root):
                zf.write(path, arcname=str(Path(label) / path.relative_to(root)))
    return buffer.getvalue()


def runtime_export_filename() -> str:
    return f"danwor-runtime-export-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"


# ── Borrado selectivo por rango de fechas ─────────────────────────────────
# Los tres directorios usan timestamps en el nombre (feedback_YYYYMMDD_HHMMSS_*,
# case_YYYYMMDD_*, activity_YYYYMMDD.jsonl); el rango se resuelve contra esa
# fecha (fallback: mtime del archivo). Flujo seguro: preview (dry-run) → delete.

_PURGE_DATE_RE = re.compile(r"(\d{8})")
_PURGE_LIST_LIMIT = 25
# feedback_log son 1 YAML por evento con `user: <email>` al tope: lo leemos con un regex liviano (sin parsear
# todo el YAML). activity_log es JSONL por día (`user` por línea). case_library NO tiene usuario (artefacto).
_FEEDBACK_USER_RE = re.compile(r"^\s*user:\s*(\S+)\s*$", re.M)


def _file_date(path: Path) -> str:
    match = _PURGE_DATE_RE.search(path.name)
    if match:
        return match.group(1)
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d")


def _feedback_user(path: Path) -> str:
    """Email del autor de un archivo de feedback_log (campo `user:`), o "" si no se puede leer."""
    try:
        match = _FEEDBACK_USER_RE.search(path.read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        return ""
    return (match.group(1).strip().strip("'\"") if match else "")


def runtime_users() -> list[str]:
    """Emails distintos presentes en el runtime (feedback_log + activity_log), ordenados. Es la FUENTE del
    dropdown de usuario del Borrado selectivo: el identificador estable es el email (igual que en Métricas)."""
    users: set[str] = set()
    for path in _iter_runtime_files(FEEDBACK_LOG_DIR):
        user = _feedback_user(path)
        if user:
            users.add(user)
    for path in _iter_runtime_files(ACTIVITY_LOG_DIR):
        if path.suffix != ".jsonl":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                user = str(json.loads(line).get("user") or "").strip()
            except (json.JSONDecodeError, ValueError):
                continue
            if user:
                users.add(user)
    return sorted(users, key=str.lower)


def _purge_activity_by_user(path: Path, user: str, dry_run: bool) -> tuple[int, bool]:
    """Quita del archivo de día SOLO los eventos de `user` (reescritura por línea). Devuelve (eventos quitados,
    archivo vaciado). Las líneas no parseables se CONSERVAN. Con `dry_run` no escribe nada."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return 0, False
    kept: list[str] = []
    removed = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            is_user = str(json.loads(stripped).get("user") or "").strip() == user
        except (json.JSONDecodeError, ValueError):
            is_user = False                                  # línea corrupta: se conserva, nunca se asume del usuario
        if is_user:
            removed += 1
        else:
            kept.append(line)
    if removed and not dry_run:
        if kept:
            new_text = "\n".join(kept) + "\n"
            path.write_text(new_text, encoding="utf-8")
            try:
                remote_store.write_through(path, new_text)   # re-sincroniza el archivo recortado (si no, restore lo repondría)
            except Exception:                                # noqa: BLE001 — el recorte local es válido; el push es best-effort
                pass
        else:
            try:
                path.unlink()
                remote_store.delete_path(path)
            except OSError:
                pass
    return removed, (removed > 0 and not kept)


def runtime_purge(folders: list[str], date_from: str, date_to: str, dry_run: bool = True, user: str = "") -> str:
    """Elimina (o previsualiza) runtime en el rango, opcionalmente acotado a un `user` (email).

    `date_from`/`date_to` en YYYY-MM-DD (inclusivos; vacíos = sin límite). `user` vacío = «Todos» (conducta
    histórica, por archivo). Con `user`: feedback_log por archivo (su `user`), activity_log por LÍNEA (solo los
    eventos de ese usuario, conservando a los demás), case_library no aplica (0). Preview y Delete usan los
    MISMOS filtros. Devuelve un reporte en texto plano."""
    valid = {label for label, _ in _RUNTIME_EXPORT_DIRS}
    chosen = [folder for folder in folders if folder in valid]
    if not chosen:
        return "Elegí al menos una carpeta (feedback_log, activity_log o case_library)."

    low = (date_from or "").replace("-", "").strip() or "00000000"
    high = (date_to or "").replace("-", "").strip() or "99999999"
    if not (low.isdigit() and high.isdigit() and len(low) == 8 and len(high) == 8):
        return "Fechas inválidas: usá el formato YYYY-MM-DD."
    if low > high:
        return "El rango está invertido: 'Desde' es posterior a 'Hasta'."
    user = (user or "").strip()

    lines: list[str] = []
    total_files = 0
    total_size = 0
    total_events = 0
    remote_deleted = 0
    for label, root in _RUNTIME_EXPORT_DIRS:
        if label not in chosen:
            continue
        in_range = [p for p in _iter_runtime_files(root) if low <= _file_date(p) <= high]

        if user and label == "case_library":                # los casos no tienen usuario: el filtro no aplica
            lines.append(f"\n{label}: 0 (sin usuario asociado — el filtro por usuario no aplica a los casos)")
            continue

        if user and label == "activity_log":                # reescritura por LÍNEA: solo los eventos del usuario
            events = touched = emptied = 0
            for path in in_range:
                if path.suffix != ".jsonl":
                    continue
                removed, was_emptied = _purge_activity_by_user(path, user, dry_run)
                if removed:
                    events += removed
                    touched += 1
                    if was_emptied:
                        emptied += 1
                        remote_deleted += 1
            total_events += events
            detail = f" ({emptied} archivo(s) vaciado(s))" if emptied else ""
            lines.append(f"\n{label}: {events} evento(s) de {user} en {touched} archivo(s) de día{detail}")
            continue

        if user and label == "feedback_log":                # por ARCHIVO: solo los de ese usuario
            hits = [p for p in in_range if _feedback_user(p) == user]
        else:                                               # «Todos»: conducta histórica (por archivo)
            hits = in_range

        size = sum(p.stat().st_size for p in hits)
        suffix = f" de {user}" if user else ""
        lines.append(f"\n{label}: {len(hits)} archivo(s){suffix} · {_format_bytes(size)}")
        for path in hits[:_PURGE_LIST_LIMIT]:
            lines.append(f"  - {path.name}")
        if len(hits) > _PURGE_LIST_LIMIT:
            lines.append(f"  … y {len(hits) - _PURGE_LIST_LIMIT} más")
        if not dry_run:
            for path in hits:
                try:
                    path.unlink()
                except OSError:
                    lines.append(f"  [ERROR] no se pudo eliminar {path.name}")
                    continue
                # Reflejar el borrado en el bucket para que la limpieza sea
                # consistente (si no, restore() los repondría en el próximo deploy).
                if remote_store.delete_path(path):
                    remote_deleted += 1
        total_files += len(hits)
        total_size += size

    span = f"{date_from or 'inicio'} → {date_to or 'hoy'}"
    scope = f" · usuario: {user}" if user else ""
    events_note = f" y {total_events} evento(s) de activity_log" if total_events else ""
    if dry_run:
        header = (f"PREVISUALIZACIÓN — {span}{scope}\n"
                  f"Se eliminarían {total_files} archivo(s){events_note} ({_format_bytes(total_size)}). "
                  "Nada fue borrado todavía.")
        footer = "\n\nSi está OK, ejecutá 'Eliminar' (conviene bajar el Export ZIP antes)."
    else:
        remote_note = f" · {remote_deleted} en el bucket" if remote_store.enabled() else ""
        header = (f"BORRADO EJECUTADO — {span}{scope}\n"
                  f"Eliminados {total_files} archivo(s){events_note} ({_format_bytes(total_size)}){remote_note}.")
        footer = ""
    return header + "".join(f"\n{line}" if not line.startswith("\n") else line for line in lines) + footer


# =========================================================
# 2. Análisis / propuestas  (reusan los scripts CLI in-process)
# =========================================================

# Los scripts parsean sys.argv y escriben por stdout. Parcheamos argv y
# capturamos stdout para correr su main() exacta sin tocarlos ni duplicar lógica.
# Un lock evita pisar sys.argv entre requests concurrentes (uso admin, baja
# concurrencia, pero el lock lo deja determinístico).
_RUN_LOCK = threading.Lock()


def _capture_main(module, argv: list[str]) -> str:
    buffer = io.StringIO()
    with _RUN_LOCK:
        original_argv = sys.argv
        sys.argv = [getattr(module, "__name__", "script"), *argv]
        try:
            with contextlib.redirect_stdout(buffer):
                try:
                    module.main()
                except SystemExit:
                    # Los scripts hacen sys.exit(0) cuando no hay datos.
                    pass
                except Exception as exc:  # noqa: BLE001 — se reporta al panel
                    buffer.write(f"\n[ERROR] {type(exc).__name__}: {exc}\n")
        finally:
            sys.argv = original_argv
    return buffer.getvalue().strip() or "(sin salida)"


def run_cases_analysis(use_llm: bool = False) -> str:
    import analyze_cases
    return _capture_main(analyze_cases, ["--llm"] if use_llm else [])


def run_reconciliation_analysis() -> str:
    """Bucle diagnóstico ⇄ automatización (epic B 1.2): reconcilia el veredicto auto
    del catálogo con el criterio del árbol de extracción + lecciones de campo + el
    override del senior. Determinístico (sin LLM). Escribe reports/reconciliation*."""
    import analyze_reconciliation
    return _capture_main(analyze_reconciliation, [])


def run_feedback_analysis(kind: str = "all") -> str:
    import analyze_feedback
    if kind not in {"ia", "modulos", "secciones", "academy", "all"}:
        kind = "all"
    return _capture_main(analyze_feedback, ["--type", kind])


def run_copilot_reactions_backfill(apply: bool = False) -> str:
    """HISTORICAL BACKFILL corrective (owner ticket "REACCIONES — COMPLETE
    COPILOT COVERAGE + HISTORY" §8): dry-run por default, MISMO patrón
    `apply`-flag que `run_tree_proposals`/`run_content_proposals` — nunca
    corre solo, siempre disparado explícitamente desde acá o la CLI directa
    (`backfill_copilot_reactions.py`)."""
    import backfill_copilot_reactions
    return _capture_main(backfill_copilot_reactions, ["--apply"] if apply else [])


def run_tree_proposals(apply: bool = False) -> str:
    import propose_tree_updates
    return _capture_main(propose_tree_updates, ["--apply"] if apply else [])


def run_content_proposals(use_llm: bool = False) -> str:
    import propose_content_updates
    return _capture_main(propose_content_updates, ["--llm"] if use_llm else [])


# Regeneración self-service: un lock NO bloqueante evita que dos colaboradores
# regeneren a la vez (se pisarían sobre catalog_local). Si está tomado, avisamos en
# vez de encolar o correr en paralelo.
_CATALOG_REGEN_LOCK = threading.Lock()


def _reconciliation_line(out_dir: str) -> str:
    """Corre la reconciliación sobre el catálogo recién generado y devuelve una línea
    de estado para el output de la regeneración. Determinístico; nunca bloquea."""
    try:
        import os as _os
        import analyze_reconciliation as recon
        pack = _os.getenv("DANWOR_CONTENT_PACK", "").strip() or "datasphere_core"
        report, _ = recon.run(pack, Path(out_dir))
        if not report.get("flows"):
            return "[reconciliación] sin flujos para reconciliar."
        divs = report.get("senior_divergences") or []
        if divs:
            det = "; ".join(f"{d['flow']} (auto={d['auto']} vs senior={d['senior']})" for d in divs)
            return (f"[reconciliación] ATENCIÓN: {len(divs)} divergencia(s) auto↔senior a "
                    f"resolver → {det}")
        return (f"[reconciliación] OK: criterio espejado — 0 divergencias auto↔senior en "
                f"{report['flows']} flujo(s).")
    except Exception as exc:  # noqa: BLE001 — la reconciliación nunca debe romper la regeneración
        return f"[reconciliación] no ejecutada: {type(exc).__name__}: {exc}"


def _portability_line(out_dir: str) -> str:
    """Agrega la telemetría de Portabilidad BDC del catálogo recién generado y devuelve
    una línea de estado. Determinístico; nunca bloquea la regeneración."""
    try:
        import sys as _sys
        from config import BASE_DIR as _BD
        _tc = str(_BD / "tools" / "catalog")
        if _tc not in _sys.path:
            _sys.path.insert(0, _tc)
        import portability_telemetry as tele
        _report, line = tele.run(Path(out_dir))
        return line
    except Exception as exc:  # noqa: BLE001
        return f"[portabilidad BDC] no ejecutada: {type(exc).__name__}: {exc}"


def run_catalog_generation_locked(graph_token: str = "") -> tuple[bool, str]:
    """Como run_catalog_generation pero serializado. Devuelve (corrió, mensaje):
    corrió=False si ya había una regeneración en curso (no corre ni espera)."""
    if not _CATALOG_REGEN_LOCK.acquire(blocking=False):
        return False, "Ya hay una regeneración en curso. Esperá unos segundos y volvé a intentar."
    try:
        from tools.catalog import publication_txn as _txn
        try:
            with _txn.external_writer_guard(0):          # mismo candado ENTRE PROCESOS que la publicación
                return True, run_catalog_generation(graph_token=graph_token)
        except _txn.CatalogBusyError:
            return False, "Hay una publicación o sincronización del Catálogo en curso (otro proceso). Esperá unos segundos y volvé a intentar."
    finally:
        _CATALOG_REGEN_LOCK.release()


# Directorios persistidos que toca una regeneración (el catálogo y los reportes derivados que escribe la reconciliación/telemetría) y marcador de completitud.
_CATALOG_PERSIST_NAMES = ("catalog_local", "reports")
_CATALOG_COMPLETION_MARKERS = (".catalog_manifest.json",)


def _catalog_persistence_line(incidents: list[str], hold=None) -> str:
    """Persistencia EXPLÍCITA al completarse «Generar catálogo» (sin depender del ciclo de ``mirror_up``): sube a Spaces solo lo que cambió y deja el manifest al final.
    Una regeneración incompleta (algún generador falló) NO se publica. Devuelve la línea de estado para el panel ('' si la persistencia remota no está autorizada)."""
    from webapp.services import catalog_remote
    if not remote_store.write_enabled():
        if not incidents:
            catalog_remote.release_results()                    # persistencia local: el Catálogo completo ya está firme
        return ""
    if incidents:
        if hold is not None:
            hold.fail()
        return (f"\n[persistencia] NO publicado en Spaces: la regeneración quedó incompleta ({len(incidents)} incidente(s)); un resultado parcial no se confirma como "
                "regeneración completa y tampoco lo sube el ciclo periódico (queda retenido hasta la próxima regeneración completa o un reinicio). Corregí el origen y volvé a generar.")
    try:
        out = remote_store.persist_changed(_CATALOG_PERSIST_NAMES, last=_CATALOG_COMPLETION_MARKERS)
    except Exception as exc:  # noqa: BLE001 — la persistencia nunca rompe la regeneración
        if hold is not None:
            hold.fail()
        return f"\n[persistencia] ATENCIÓN: no se pudo confirmar en Spaces ({type(exc).__name__}: {exc}); el resultado local es válido y no se publica a medias."
    if out["status"] != "remote" and hold is not None:
        hold.fail()                                             # estado incompleto en Spaces: el ciclo periódico no debe completarlo por su cuenta
    status = out["status"]
    if status == "remote":
        catalog_remote.release_results()                        # Catálogo completo confirmado: ya no hace falta recuperar resultados
        return (f"\n[persistencia] Spaces: {out['uploaded']} archivo(s) modificado(s) confirmado(s) (manifest al final)." if out["uploaded"]
                else "\n[persistencia] Spaces: sin archivos modificados por confirmar.")
    if status == "blocked":
        return f"\n[persistencia] ATENCIÓN: no se publicó en Spaces ({out['reason']}); el resultado local es válido."
    if status == "failed":
        return f"\n[persistencia] ATENCIÓN: no se pudo confirmar en Spaces ({out['reason']}); el resultado local es válido."
    withheld = " El manifest NO se publicó: Spaces no refleja una regeneración completa." if out["marker_withheld"] else ""
    return (f"\n[persistencia] ATENCIÓN: {out['uploaded']} de {out['changed']} archivo(s) confirmado(s) en Spaces "
            f"({len(out['failed'])} sin confirmar, {out['skipped_unreconciled']} sin reconciliar).{withheld} "
            "El resultado local es válido; el ciclo periódico NO lo completa por su cuenta (queda retenido): lo pendiente se confirma en la próxima regeneración completa.")


def run_catalog_generation(graph_token: str = "") -> str:
    """Regenera el catálogo y, si terminó COMPLETA, lo persiste explícitamente en Spaces (ver ``_catalog_persistence_line``). Mismo texto que antes + la línea de persistencia."""
    with remote_store.hold_publication(("catalog_local",)) as hold:       # el ciclo periódico no publica catalog_local a medias mientras se regenera
        text, incidents = _run_catalog_generation(graph_token=graph_token)
        line = _catalog_persistence_line(incidents, hold)
    return text + line


def _run_catalog_generation(graph_token: str = "") -> tuple[str, list[str]]:
    """PILOTO (no productivo): regenera el catálogo CDS desde los JSON crudos.
    Dispara el botón del panel diagnóstico. Devuelve (texto, incidentes): un incidente es un fallo que deja la regeneración incompleta. Fuente de los JSON crudos:
    - Si hay token de sesión + SHAREPOINT_CATALOG_CSN_URL → lee la carpeta CSN
      de SharePoint (Graph, token delegado) a un temp y genera desde ahí.
    - Si no → carpeta local catalog_inbound (stand-in de desarrollo).
    Escribe en catalog_local (DANWOR_CATALOG_DIR) y preserva el bloque `manual:`."""
    import os
    import shutil
    import tempfile
    import traceback
    from config import (
        BASE_DIR,
        SHAREPOINT_CATALOG_CSN_URL,
        SHAREPOINT_SECURITY_ROLE_MATRIX_CLIENT,
        SHAREPOINT_SECURITY_ROLE_MATRIX_URL,
    )
    out = os.getenv("DANWOR_CATALOG_DIR", "").strip() or str(BASE_DIR / "catalog_local")
    incidents: list[str] = []
    csn_url = (SHAREPOINT_CATALOG_CSN_URL or "").strip()
    svc_dir = str(BASE_DIR / "tools" / "catalog")
    if svc_dir not in sys.path:
        sys.path.insert(0, svc_dir)
    try:
        import importlib
        import generate_catalog as gen
        import generate_space_catalog as space_gen
        import generate_security_catalog as security_gen
        import generate_data_products_catalog as data_products_gen
        gen = importlib.reload(gen)
        space_gen = importlib.reload(space_gen)
        security_gen = importlib.reload(security_gen)
        data_products_gen = importlib.reload(data_products_gen)

        def _run_generators(src_dir: str) -> str:
            from webapp.services import catalog_remote      # CIS-01: ejecutor REMOTE ⇒ el servicio construye el Catálogo; LOCAL ⇒ el generador de siempre
            from webapp.services import vanhaus_adoption as adoption
            if catalog_remote.applies(Path(src_dir), None):
                from webapp.services import vanhaus_observability as OBS
                with adoption.operation_scope(), OBS.collecting():   # un único ejecutor y plan para toda la regeneración; OBS-01 B3
                    try:
                        parts = [catalog_remote.regenerate(src_dir, out)]
                    finally:
                        stats = OBS.drain()
                parts += [chr(10).join(stats)] if stats else []
            else:
                parts = [gen.generate_all(src_dir, out)]
            try:
                parts.append(space_gen.generate_all(src_dir, out))
            except Exception as space_exc:  # noqa: BLE001 — no debe bloquear los demás catálogos
                incidents.append("espacios/conexiones")
                parts.append(f"[WARN] Catálogo de espacios/conexiones no generado: {type(space_exc).__name__}: {space_exc}")
            try:
                parts.append(security_gen.generate_all(src_dir, out))
            except Exception as security_exc:  # noqa: BLE001 — no debe bloquear los demás catálogos
                incidents.append("seguridad/DAC")
                parts.append(f"[WARN] Catálogo de seguridad/DAC no generado: {type(security_exc).__name__}: {security_exc}")
            try:
                parts.append(data_products_gen.generate_all(src_dir, out))
            except Exception as dp_exc:  # noqa: BLE001 — no debe bloquear los demás catálogos
                incidents.append("data products")
                parts.append(f"[WARN] Catálogo de Data Products no generado: {type(dp_exc).__name__}: {dp_exc}")
            # Reconciliación diagnóstico ⇄ automatización AUTOMÁTICA tras regenerar: el
            # criterio se re-espeja solo (ya no es un botón manual). Marca fuerte si hay
            # divergencia auto↔senior. Nunca bloquea la regeneración.
            parts.append(_reconciliation_line(out))
            parts.append(_portability_line(out))
            return "\n".join(parts)

        if graph_token and csn_url:
            # Caché PERSISTENTE de crudos (no un temp efímero): así la descarga es
            # incremental (solo baja lo que cambió por cTag/eTag). Vive dentro de
            # catalog_local (runtime, no se commitea).
            cache = os.getenv("DANWOR_CATALOG_CSN_CACHE", "").strip() or str(Path(out) / ".csn_cache")
            Path(cache).mkdir(parents=True, exist_ok=True)
            # Conexiones aprobadas desde el «+» del Catálogo de conexiones: SharePoint no las sobrescribe ni las poda (`skip_rels`, mecanismo existente).
            from webapp.services import connectivity_catalog_update as _cup
            protected = _cup.protected_rels(cache)
            messages = [gen.fetch_csn_folder(csn_url, graph_token, cache, skip_rels=protected)]
            if protected:
                messages.append(f"[conexiones] {len(protected)} archivo(s) publicados desde el «+» protegidos: SharePoint no los reemplaza ni los elimina.")
            role_matrix_url = (SHAREPOINT_SECURITY_ROLE_MATRIX_URL or "").strip()
            role_matrix_client = (SHAREPOINT_SECURITY_ROLE_MATRIX_CLIENT or "Danone").strip() or "Danone"
            if role_matrix_url:
                role_dest = os.path.join(cache, role_matrix_client, "Seguridad")
                messages.append(gen.fetch_shared_file(
                    role_matrix_url,
                    graph_token,
                    role_dest,
                    fallback_name="DSP_Matriz_Seguridad_Template.xlsx",
                    cache_root=cache,
                ))
            messages.append(_run_generators(cache))
            return "\n".join(messages), incidents
        inbound = os.getenv("DANWOR_CATALOG_INBOUND_DIR", "").strip() or str(BASE_DIR / "catalog_inbound")
        return _run_generators(inbound), incidents
    except Exception as exc:  # noqa: BLE001 — se reporta al panel
        incidents.append(type(exc).__name__)
        if str(getattr(exc, "code", "")).startswith("RESULT_UNAVAILABLE"):
            return f"[DETENIDO] {exc}", incidents                # no es un fallo técnico: exige una decisión (sin traza)
        return f"[ERROR] {type(exc).__name__}: {exc}\n" + traceback.format_exc(limit=8), incidents


# =========================================================
# 3. SharePoint — seed semántico de casos SAP (Fase 2)
# =========================================================

# El seed generado se retiene en memoria por dueño para ofrecer la descarga
# como un GET separado (el JSON no viaja en el HTML del preview).
_LAST_SEED: dict[str, str] = {}


def sharepoint_refresh_cache(graph_token: str) -> str:
    """Limpia el cache local y vuelve a leer los casos desde Microsoft Graph."""
    if not graph_token:
        return ("No hay token de Microsoft Graph en la sesión. Cerrá sesión y "
                "volvé a ingresar para habilitar el acceso a SharePoint.")
    from core import sharepoint_cases as sp
    cases = sp.fetch_sap_cases(graph_token, force_refresh=True)
    if not cases:
        return ("No se obtuvieron casos: el token pudo expirar, falta el permiso "
                "Sites.Read.All, o la lista está vacía. Reingresá e intentá de nuevo.")
    return f"Cache refrescado. {len(cases)} caso(s) leído(s) desde SharePoint."


def run_sharepoint_seed(graph_token: str, owner_key: str) -> tuple[str, int]:
    """Genera el seed semántico. Devuelve (preview_o_mensaje, cantidad_de_casos)."""
    if not graph_token:
        return ("No hay token de Microsoft Graph en la sesión. Cerrá sesión y "
                "volvé a ingresar para habilitar el acceso a SharePoint.", 0)
    from core import sharepoint_cases as sp
    cases = sp.fetch_sap_cases(graph_token, force_refresh=False)
    if not cases:
        return ("No se obtuvieron casos: el token pudo expirar, falta el permiso "
                "Sites.Read.All, o la lista está vacía. Reingresá e intentá de nuevo.", 0)
    seed = sp.build_cases_semantic_seed(cases)
    payload = json.dumps(seed, ensure_ascii=False, indent=2)
    _LAST_SEED[owner_key or "anon"] = payload
    return payload, len(seed)


def last_seed(owner_key: str) -> str | None:
    return _LAST_SEED.get(owner_key or "anon")
