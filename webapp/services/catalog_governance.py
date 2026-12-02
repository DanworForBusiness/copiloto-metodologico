"""
catalog_governance.py — procedencia de publicación y RETIRO lógico de tiles del Catálogo, con la política de permisos del owner.

PROBLEMA (diagnóstico): hoy NADA prueba quién subió o actualizó un catálogo. El flujo ``flujo_*.md`` no lleva autor; el manifiesto de linaje (v2) no registra actor; el assessment gobernado
tampoco; solo existe ``activity_log`` (``datasphere_publication_run``), que es opcional (``LOG_ACTIVITY``), se escribe al terminar (una caída no deja ni el intento) y se enlaza al tile por
(cliente, space, raíz), no por ``entry_id``. Por eso la regla «quien lo subió o actualizó» no se puede aplicar sobre lo que ya está publicado.

AJUSTE MÍNIMO: al publicar con éxito, ``datasphere_publication_service.run`` registra la PROCEDENCIA de cada tile resultante en un sidecar propio
(``<catalog_local>/.publication_actors/<entry_id>.json``: primer publicador, ÚLTIMO publicador, instantes y operación). Es aditivo, está dentro de lo que ya se persiste y no altera el flujo, el pool ni los
manifiestos. Los tiles publicados ANTES de este cambio no tienen procedencia: solo el dueño puede retirarlos (falla cerrado; nunca se infiere un autor).

REGLA (decisión del owner, base = ÚLTIMO PUBLICADOR): APP_OWNER retira cualquier tile; un usuario con perfil completo solo retira el tile cuyo ÚLTIMO publicador es él (el actor más reciente, que es el dato que el
sistema registra de forma fiable); cualquier otro caso: no ve el ícono y el endpoint responde 403. Si el owner prefiere «autor original o cualquier actualizador», el sidecar ya guarda ambos extremos.

RETIRO LÓGICO (no borrado físico): un tombstone ``<catalog_local>/.retired/<entry_id>.json`` hace que ``visible_entries`` (Catálogo y asistente) deje de devolver el tile; el cargador ``catalog_service`` NO se toca.
No se borra el flujo, el pool, los manifiestos, el assessment ni nada en Spaces: hoy el borrado físico NO es seguro (el generador regenera el flujo desde el pool, los objetos del pool pueden ser compartidos entre
raíces, los borrados no se propagan a Spaces —H2— y un restore los resucitaría). Volver a publicar el modelo levanta el retiro (la publicación es la intención contraria). Reversible por diseño.

ELIMINAR TAMBIÉN SUS ARCHIVOS (opcional, casilla DESMARCADA por defecto; mismo patrón que «eliminar también los documentos» en la baja de un candidato de CCHH): además del retiro, ``purge_files`` borra la CARPETA PROPIA del
tile (``<cliente>/<carpeta>/``: su ``flujo_*.md`` y sus ``vistas/``) en disco y en Spaces. Es irreversible (incluye el bloque ``manual:`` curado), por eso: solo se borra una carpeta que contiene ESE único flujo y cuelga
exactamente dos niveles bajo la raíz del catálogo (jamás un enlace simbólico ni nada fuera de ella); el tombstone se escribe ANTES y se conserva (evita que una regeneración desde el pool resucite el tile); los objetos
remotos se borran primero y, si alguno falla, NO se toca el disco (falla cerrado: el tile queda retirado con sus archivos). El pool, los manifiestos, el assessment y los objetos compartidos NO se tocan.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import config
from core import remote_store

log = logging.getLogger("danwor.catalog_governance")

SCHEMA = 1
PROVENANCE_DIR = ".publication_actors"
RETIRED_DIR = ".retired"
RETIREMENT_HISTORY_DIR = ".retired_history"          # D-LC-01: constancia de cada retiro LEVANTADO (reactivación trazable)
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,200}$")


class GovernanceStorageError(Exception):
    """No se pudo escribir (o confirmar) el registro: la operación no se da por hecha."""


def catalog_root() -> Path:
    return Path(os.getenv("DANWOR_CATALOG_DIR", "").strip() or str(config.BASE_DIR / "catalog_local")).resolve()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def valid_entry_id(entry_id: str) -> bool:
    return bool(_ID_RE.match(entry_id or ""))


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, payload: dict) -> None:
    """Escritura atómica + persistencia explícita; fail-closed salvo modo local (como la auditoría de CCHH)."""
    try:
        outcome = remote_store.write_through(path, json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=1))
    except OSError as exc:
        raise GovernanceStorageError("no se pudo escribir el registro") from exc
    if outcome != remote_store.DURABLE_REMOTE and not remote_store.local_only():
        raise GovernanceStorageError("registro no confirmado en Spaces")


# ───────────────────────── procedencia ─────────────────────────
def provenance(entry_id: str) -> dict | None:
    if not valid_entry_id(entry_id):
        return None
    data = _read(catalog_root() / PROVENANCE_DIR / f"{entry_id}.json")
    return data if data and data.get("last_publisher") else None


def record_publication(entries, actor: str, operation_id: str = "", confirmed_at: str | None = None) -> list[str]:
    """Registra al ``actor`` como ÚLTIMO publicador (y como primero si el tile no tenía procedencia) de cada tile en ``entries``. Devuelve los ``entry_id`` registrados. Sin actor no se registra nada.

    HCA-4/6D C4 — ``last_published_at`` conserva su significado (instante en que se REGISTRÓ la procedencia, también ante una publicación parcial). ``last_confirmed_at`` es la fecha VISIBLE:
    el ``activated_at`` del ledger de una publicación CONFIRMADA (``confirmed_at``). Sin confirmación se conserva la fecha confirmada previa; un registro previo a este campo (histórico) conserva
    como fecha efectiva su ``last_published_at`` (la que ya mostraba); un tile nuevo sin confirmación queda SIN fecha. Nunca se inventa ni se toma de mtime."""
    actor = (actor or "").strip().lower()
    if not actor:
        return []
    done: list[str] = []
    for entry in entries:
        entry_id = str(getattr(entry, "entry_id", "") or "")
        if not valid_entry_id(entry_id):
            continue
        path = catalog_root() / PROVENANCE_DIR / f"{entry_id}.json"
        previous = _read(path) or {}
        now = _now()
        confirmed = confirmed_at or (previous.get("last_confirmed_at") if "last_confirmed_at" in previous else previous.get("last_published_at"))
        payload = {"schema": SCHEMA, "entry_id": entry_id, "cliente": getattr(entry, "cliente", ""), "dominio": getattr(entry, "dominio", ""),
                   "first_publisher": previous.get("first_publisher") or actor, "first_published_at": previous.get("first_published_at") or now,
                   "last_publisher": actor, "last_published_at": now, "last_confirmed_at": confirmed or None,
                   "operation_id": operation_id, "publications": int(previous.get("publications") or 0) + 1}
        if confirmed_at:
            payload["confirmed_operation_id"] = operation_id
        elif previous.get("confirmed_operation_id"):
            payload["confirmed_operation_id"] = previous["confirmed_operation_id"]
        _write(path, payload)
        done.append(entry_id)
    return done


# ───────────────────────── retiro lógico ─────────────────────────
def is_retired(entry_id: str) -> bool:
    return valid_entry_id(entry_id) and (catalog_root() / RETIRED_DIR / f"{entry_id}.json").is_file()


def _catalog_dir_of(entry) -> str | None:
    """``<cliente>/<carpeta>`` del flujo del tile, relativo a la raíz del Catálogo (None si el flujo no cuelga de ella)."""
    try:
        rel = Path(str(getattr(entry, "path", "") or "")).resolve().relative_to(catalog_root())
    except (OSError, ValueError):
        return None
    return Path(*rel.parts[:-1]).as_posix() if len(rel.parts) >= 2 else None


def retire(entry, actor: str, *, terminal_am: str | None = None) -> dict:
    """Retira (lógicamente) el tile. Idempotente: un tile ya retirado conserva su registro original.

    D-LC-01 (aditivo): el registro ancla además la IDENTIDAD del modelo retirado — el AM terminal que el resolvedor canónico de Assessments asocia al tile
    (``terminal_am``) y su carpeta en el Catálogo (``catalog_dir``) — para que el retiro lógico del Assessment (``model_lifecycle``) y el generador del Catálogo
    no dependan del nombre del archivo. Los registros anteriores (sin estos campos) se resuelven por ``entry_id`` en ``model_lifecycle``."""
    entry_id = str(entry.entry_id)
    path = catalog_root() / RETIRED_DIR / f"{entry_id}.json"
    existing = _read(path)
    if existing:
        return existing
    record = {"schema": SCHEMA, "entry_id": entry_id, "cliente": entry.cliente, "dominio": entry.dominio, "retired_by": (actor or "").strip().lower(), "retired_at": _now(),
              "provenance_at_retirement": provenance(entry_id)}
    if terminal_am:
        record["terminal_am"] = str(terminal_am)
    folder = _catalog_dir_of(entry)
    if folder:
        record["catalog_dir"] = folder
    _write(path, record)
    return record


def retirement(entry_id: str) -> dict | None:
    """El registro de retiro vigente del tile (solo lectura) o None."""
    return _read(catalog_root() / RETIRED_DIR / f"{entry_id}.json") if valid_entry_id(entry_id) else None


def retirement_history(entry_id: str | None = None) -> list[dict]:
    """Retiros LEVANTADOS (reactivaciones), del más antiguo al más reciente. Solo lectura; sin directorio ⇒ lista vacía."""
    base = catalog_root() / RETIREMENT_HISTORY_DIR
    try:
        files = sorted(base.glob(f"{entry_id}__*.json" if entry_id else "*.json"))
    except OSError:
        return []
    out = [r for r in (_read(p) for p in files) if r]
    return sorted(out, key=lambda r: (str(r.get("lifted_at") or ""), str(r.get("entry_id") or "")))


def entry_directory(entry) -> Path | None:
    """La carpeta PROPIA del tile (``<cliente>/<carpeta>/``) si es seguro borrarla entera; ``None`` ante cualquier duda (ruta fuera de la raíz o de profundidad inesperada, enlaces simbólicos, otro flujo en la carpeta)."""
    root = catalog_root()
    flow = Path(str(getattr(entry, "path", "") or ""))
    try:
        flow = flow.resolve(strict=True)
        rel = flow.relative_to(root)
    except (OSError, ValueError):
        return None
    folder = flow.parent
    if len(rel.parts) != 3 or not (flow.name.startswith("flujo_") and flow.name.endswith(".md")):
        return None
    if folder.is_symlink() or any(p.is_symlink() for p in folder.rglob("*")):
        return None
    if [p for p in folder.glob("flujo_*.md") if p != flow]:
        return None
    return folder


def purge_files(entry) -> dict:
    """Borra la carpeta propia del tile (disco + Spaces). Devuelve ``{"deleted": n, "dir": "<cliente>/<carpeta>"}``; ``GovernanceStorageError`` si no es seguro o no se pudo confirmar (disco intacto en ese caso)."""
    folder = entry_directory(entry)
    if folder is None:
        raise GovernanceStorageError("la carpeta del tile no se puede borrar de forma segura")
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    if remote_store.write_enabled():
        failed = [p for p in files if not remote_store.delete_path(p)]
        if failed:
            raise GovernanceStorageError("no se pudieron borrar los objetos remotos")                  # el disco queda intacto: el tile está retirado, sus archivos se conservan
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        raise GovernanceStorageError("no se pudo borrar la carpeta") from exc
    rel = folder.relative_to(catalog_root()).as_posix()
    path = catalog_root() / RETIRED_DIR / f"{entry.entry_id}.json"
    record = _read(path)
    if record is not None:
        record["files_deleted"] = {"dir": rel, "count": len(files), "at": _now()}
        try:
            _write(path, record)
        except GovernanceStorageError:
            log.warning("catalog_governance: archivos borrados pero no se pudo anotar en el tombstone")
    return {"deleted": len(files), "dir": rel}


def retired_ids(root: str | Path | None = None) -> set[str]:
    """``entry_id`` de los tiles retirados (solo lectura; sin directorio ⇒ ninguno)."""
    base = Path(root) if root else catalog_root()
    try:
        return {p.stem for p in (base / RETIRED_DIR).glob("*.json")}
    except OSError:
        return set()


def visible_entries(entries, root: str | Path | None = None) -> list:
    """Los tiles del catálogo SIN los retirados lógicamente. ÚNICO punto de filtrado: lo usan el Catálogo (``catalog_reads``) y el asistente. ``catalog_service`` (el cargador del piloto y del scoring legacy) NO se toca:
    sigue devolviendo todo lo que hay en disco."""
    gone = retired_ids(root)
    return [e for e in entries if e.entry_id not in gone] if gone else list(entries)


def lift_retirement(entry_ids, *, actor: str = "", operation_id: str = "") -> list[str]:
    """Levanta el retiro de los tiles que se acaban de VOLVER A PUBLICAR. Best-effort: nunca rompe la publicación.

    D-LC-01: la reactivación es TRAZABLE — antes de quitar el registro vigente se deja su copia íntegra en ``.retired_history/<entry_id>__<instante>.json``
    con quién y en qué operación se levantó. Si esa constancia no se puede escribir, el retiro NO se levanta (el tile sigue retirado y se reintenta en la
    próxima publicación): nunca se pierde el rastro del retiro."""
    lifted: list[str] = []
    for entry_id in entry_ids:
        path = catalog_root() / RETIRED_DIR / f"{entry_id}.json"
        if not valid_entry_id(entry_id) or not path.is_file():
            continue
        record = _read(path) or {"entry_id": entry_id, "unreadable_record": True}
        stamp = _now()
        try:
            _write(catalog_root() / RETIREMENT_HISTORY_DIR / f"{entry_id}__{re.sub(r'[^0-9T]', '', stamp)}.json",
                   {**record, "lifted_at": stamp, "lifted_by": (actor or "").strip().lower(), "lift_operation_id": operation_id or "", "lift_cause": "REPUBLISHED"})
        except GovernanceStorageError:
            log.warning("catalog_governance: no se pudo dejar constancia del retiro levantado; el tile sigue retirado")
            continue
        try:
            path.unlink()
            remote_store.delete_path(path)
            lifted.append(entry_id)
        except OSError:
            log.warning("catalog_governance: no se pudo levantar el retiro de un tile republicado")
    return lifted


# ───────────────────────── permisos ─────────────────────────
def can_retire(user: dict | None, entry_id: str) -> bool:
    """La política exacta del owner. ``user`` = claims de sesión (o None). Falla cerrado ante cualquier duda."""
    from webapp import access
    from webapp.services import auth_service
    if not user or not valid_entry_id(entry_id):
        return False
    if access.is_owner_user(user):
        return True
    sub = str(user.get("sub") or "").strip().lower()
    if not sub or auth_service.user_tier(sub) != "full":
        return False                                                    # solo lectura / fuera de la allowlist: jamás
    record = provenance(entry_id)
    return bool(record and str(record.get("last_publisher") or "").strip().lower() == sub)


try:                                                                              # fecha de NEGOCIO: misma zona que el resto del Hub
    from zoneinfo import ZoneInfo
    _BUSINESS_TZ = ZoneInfo("America/Argentina/Buenos_Aires")
except Exception:                                                                 # noqa: BLE001 — sin base tz: UTC−3 fijo
    from datetime import timedelta
    _BUSINESS_TZ = timezone(timedelta(hours=-3))


def business_datetime_label(raw) -> str:
    """Formateador institucional del Hub para fechas de negocio: ISO (UTC u offset explícito) → «dd/mm/aaaa HH:MM» en hora de Argentina. Vacío o ilegible ⇒ '' (nunca se inventa)."""
    raw = str(raw or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_BUSINESS_TZ).strftime("%d/%m/%Y %H:%M")


def published_label(record: dict | None) -> str:
    """«dd/mm/aaaa HH:MM» (hora de Argentina) de la última publicación CONFIRMADA del tile (HCA-4/6D C4: ``last_confirmed_at`` = ``activated_at`` del ledger). Un registro histórico sin
    ese campo conserva su fecha efectiva (``last_published_at``). Sin registro, sin fecha confirmada o ilegible ⇒ ''."""
    record = record or {}
    return business_datetime_label(record.get("last_confirmed_at") if "last_confirmed_at" in record else record.get("last_published_at"))


def published_labels(flows) -> dict[str, str]:
    """``entry_id → fecha`` de la última publicación de cada tile que TIENE registro (las que no, quedan fuera: la tarjeta omite el dato)."""
    out = {}
    for f in flows:
        label = published_label(provenance(str(getattr(f, "entry_id", "") or "")))
        if label:
            out[f.entry_id] = label
    return out


def deletable_ids(user: dict | None, flows) -> set[str]:
    """Los ``entry_id`` de ``flows`` que ESTE usuario puede retirar (alimenta el ícono de cada tile: la UI y el endpoint usan el MISMO predicado)."""
    return {f.entry_id for f in flows if can_retire(user, f.entry_id)}
