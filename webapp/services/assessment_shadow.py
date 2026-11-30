"""VanHaus Assessment SHADOW (API-3.1): comparación EXCLUSIVAMENTE comparativa del camino AD_HOC con el motor autónomo VanHaus.

Principios (GO API-3.1): LOCAL es autoritativo y por defecto; SHADOW solo compara y JAMÁS altera el resultado, la persistencia, la limpieza ni la
experiencia del Hub; REMOTE no está autorizado; GOVERNED no se implementa.

* Modo: ``VANHAUS_ASSESSMENT_MODE=SHADOW`` + allowlist NO vacía ``VANHAUS_SHADOW_CLIENTS``. La allowlist es un control de SELECCIÓN TÉCNICA de casos
  para comparar: NO constituye ni se interpreta como autorización de transferencia de datos reales (esa autorización es institucional y explícita).
  Cualquier otro modo (vacío, LOCAL, REMOTE, inválido) ⇒ LOCAL: el hook no lee archivos, no construye payloads, no abre conexiones ni registra nada.
* Petición ``assessment-request/v1`` AD_HOC con el contexto REAL del camino AD_HOC del Hub (``assess_evidence_root``): cliente, dominio ``General``,
  objeto raíz, ``generic_root=True``, ``root_type`` del extractor, ``evidence_scope`` real y el ruleset vigente CAPTURADO (``active_ruleset()``). Sin
  ``governed_names`` (solo aplica al pool del Catálogo), sin ``connection_spaces`` (contextvar de reconstrucción gobernada, None en AD_HOC), sin
  ratificaciones ni sidecar. Archivos: los del grupo que el motor del Hub selecciona (``shadow.select_pool``), con bytes EXACTOS y rutas relativas, más
  las fichas ``<cliente>/Conexiones/conn_space_*.json`` en su PROYECCIÓN MÍNIMA (API-D07).
* API-D07 (``project_connection_file``): el único consumidor de las fichas en el Assessment es ``connection_catalog.connection_types`` (+ ``spaces_of``),
  que usa el nombre de archivo, la forma del documento (lista = índice del Space) y ``name``/``typeId`` de cada ítem. La proyección conserva exactamente
  eso y nada más; los archivos originales del workspace no se modifican.
* Juicio comparativo: se calcula con el mecanismo existente del Hub (``_derive_judgment``) y el ruleset capturado, SOLO para comparar. No se persiste,
  no cambia el momento en que el Hub calcula el juicio que presenta (al abrir el informe) y no es EB-10.
* Comparación: perfil (bytes canónicos), pool_signature, artifact_signature, evidence_extensions, judgment/v1 y output_signature, ausencia correcta de
  juicio y resultado consumido por el Hub (perfil + extensiones). La meta completa NO se compara: el camino AD_HOC institucional no la devuelve.
  Clases: MATCH · MISMATCH · ADDITIVE_DIFFERENCE · RATIFIED_TECHNICAL_DIVERGENCE (registro explícito; vacío para AD_HOC) · NOT_EVALUABLE ·
  INTEGRATION_FAILURE. Un fallo técnico nunca es MATCH ni se convierte en ND.
* Registro: una línea JSONL mínima en ``<ASSESSMENT_CACHE_DIR>/vanhaus_shadow/ad_hoc.jsonl`` (custodia institucional, fuera del repo y de rutas públicas;
  ``_dirs()`` no lo borra). Sin perfiles, pools, secretos, headers ni cuerpos HTTP. Si ``cache_dir()`` es None no se registra.
"""
from __future__ import annotations

import base64
import copy
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

MODE_SHADOW = "SHADOW"
PATH_AD_HOC = "AD_HOC"
PARITY_MODE = "BASELINE_PARITY"
DOMAIN = "General"
CONEXIONES_DIR, CONN_GLOB = "Conexiones", "conn_space_*.json"
LOG_CONTRACT = "vanhaus-shadow-record/v1"

MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_FILES = 5000
MAX_FILE_BYTES = 8 * 1024 * 1024

MATCH, MISMATCH, ADDITIVE_DIFFERENCE = "MATCH", "MISMATCH", "ADDITIVE_DIFFERENCE"
RATIFIED_TECHNICAL_DIVERGENCE, NOT_EVALUABLE, INTEGRATION_FAILURE = "RATIFIED_TECHNICAL_DIVERGENCE", "NOT_EVALUABLE", "INTEGRATION_FAILURE"
LIMIT_EXCEEDED, CONFIG_INVALID, POOL_UNAVAILABLE, COMPARISON_ERROR = "LIMIT_EXCEEDED", "CONFIG_INVALID", "POOL_UNAVAILABLE", "COMPARISON_ERROR"
# Divergencias técnicas RATIFICADAS aplicables al camino AD_HOC: ninguna (U3-D07/U3-D08 corresponden a GOVERNED / sidecar estructural).
RATIFIED_AD_HOC: frozenset[str] = frozenset()


# ─────────────────────────── modo y selección ───────────────────────────
def _allowlist() -> frozenset[str]:
    from webapp.services import vanhaus_adoption as adoption
    return adoption.technical_selection()


def shadow_requested() -> bool:
    """¿SHADOW AD_HOC habilitado explícitamente con allowlist no vacía? Solo lee configuración en memoria (sin I/O). HCA-1: el modo se resuelve
    por capacidad (``vanhaus_adoption``): REMOTE / inválido ⇒ LOCAL con WARNING único; ``VANHAUS_ASSESSMENT_PATHS`` vacío = AD_HOC."""
    from webapp.services import vanhaus_adoption as adoption
    return adoption.assessment_path_shadow(PATH_AD_HOC) and bool(_allowlist())


def selected(*names: str) -> bool:
    """Selección TÉCNICA del caso (cliente exacto). No es autorización de transferencia de datos reales."""
    allow = _allowlist()
    return any(n and n in allow for n in names)


# ─────────────────────────── API-D07: proyección mínima de fichas ───────────────────────────
def _project_item(it: Any) -> Any:
    return {k: it[k] for k in ("name", "typeId") if k in it} if isinstance(it, dict) else None


def project_connection_file(raw: bytes) -> bytes:
    """Proyección mínima de UNA ficha ``conn_space_*.json`` para TRANSPORTE: lista → lista de ``{name,typeId}`` (no-dict → null); dict → ``{name,typeId}``
    (solo claves presentes); ilegible / escalar → ``null``. Preserva lo único que consume el Assessment (``connection_types`` / ``spaces_of``)."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if isinstance(doc, list):
        out: Any = [_project_item(it) for it in doc]
    elif isinstance(doc, dict):
        out = _project_item(doc)
    else:
        out = None
    return json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ─────────────────────────── construcción de la petición ───────────────────────────
class _Limit(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _b64_len(n: int) -> int:
    return 4 * ((n + 2) // 3)


def pool_files(pool: Path, client_dir: str) -> tuple[list[Path], list[Path]]:
    """(archivos metodológicos del grupo que selecciona el motor del Hub, fichas de conexión del cliente). Solo listados (sin leer contenido)."""
    from tools.catalog.modeling_assessment import shadow as ma_shadow
    _key, group = ma_shadow.select_pool(pool, client_dir, DOMAIN)
    files = sorted({*group["jsons"], *group["txts"]}, key=lambda p: p.relative_to(pool).as_posix())
    conn_base = pool / client_dir / CONEXIONES_DIR
    conns = sorted(conn_base.glob(CONN_GLOB)) if conn_base.is_dir() else []
    return files, conns


def build_request(pool: Path, client_dir: str, *, root_object: str, root_type: str | None, evidence_scope: dict | None, ruleset: str,
                  client_ref: str | None = None) -> tuple[bytes, dict]:
    """(cuerpo JSON ``assessment-request/v1``, tamaños). Límites: pre-chequeo por ``stat`` ANTES de leer; post-chequeo del cuerpo serializado. Lanza ``_Limit``."""
    files, conns = pool_files(pool, client_dir)
    if len(files) + len(conns) > MAX_FILES:
        raise _Limit("TOO_MANY_FILES")
    sizes = [p.stat().st_size for p in files]
    conn_sizes = [p.stat().st_size for p in conns]
    if any(s > MAX_FILE_BYTES for s in sizes):
        raise _Limit("FILE_TOO_LARGE")
    if sum(_b64_len(s) for s in sizes) + sum(_b64_len(s) for s in conn_sizes) > MAX_BODY_BYTES:
        raise _Limit("BODY_TOO_LARGE_ESTIMATED")
    entries, file_bytes = [], 0
    for p in files:
        raw = p.read_bytes()                                       # bytes EXACTOS: nunca se normalizan
        if len(raw) > MAX_FILE_BYTES:
            raise _Limit("FILE_TOO_LARGE")
        entries.append({"path": p.relative_to(pool).as_posix(), "content_b64": base64.b64encode(raw).decode("ascii")})
        file_bytes += len(raw)
    for p in conns:
        raw = project_connection_file(p.read_bytes())               # solo el transporte se minimiza; el archivo del workspace no se toca
        entries.append({"path": p.relative_to(pool).as_posix(), "content_b64": base64.b64encode(raw).decode("ascii")})
        file_bytes += len(raw)
    pool_doc: dict[str, Any] = {"client": client_dir, "domain": DOMAIN, "root_object": root_object, "generic_root": True, "files": entries}
    if root_type is not None:
        pool_doc["root_type"] = root_type
    if evidence_scope:
        pool_doc["evidence_scope"] = evidence_scope
    req: dict[str, Any] = {"contract": "assessment-request/v1", "mode": PARITY_MODE, "path": PATH_AD_HOC, "ruleset": ruleset, "pool": pool_doc}
    if client_ref:
        req["client_ref"] = client_ref
    body = json.dumps(req, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(body) > MAX_BODY_BYTES:
        raise _Limit("BODY_TOO_LARGE")
    return body, {"files": len(files), "connection_files": len(conns), "file_bytes": file_bytes, "body_bytes": len(body)}


# ─────────────────────────── comparación ───────────────────────────
def _diff_paths(a: Any, b: Any, path: str = "") -> list[tuple[str, str]]:
    """[(ruta, tipo)] sin valores. tipo: added (solo remoto) | removed (solo local) | changed."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b), key=str):
            p = f"{path}/{k}"
            if k not in a:
                out.append((p, "added"))
            elif k not in b:
                out.append((p, "removed"))
            else:
                out.extend(_diff_paths(a[k], b[k], p))
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [(f"{path}/#len", "changed")]
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in _diff_paths(x, y, f"{path}/{i}")]
    return [] if (type(a) is type(b) and a == b) else [(path or "/", "changed")]


def compare(*, local_profile: dict, local_extensions: dict, local_pool_signature: str, local_judgment: dict | None, operation: dict) -> dict:
    from webapp.services import assessment_service as asvc
    out: dict[str, Any] = {"signatures": {}, "diff_paths": []}
    ex = operation.get("execution") or {}
    if operation.get("path") != PATH_AD_HOC or ex.get("status") != "SUCCEEDED":
        return {**out, "comparison": NOT_EVALUABLE, "error_code": f"REMOTE_{ex.get('status') or 'UNKNOWN'}:{ex.get('stage')}:{ex.get('error_code')}"}
    assessed = operation.get("assessment") or {}
    r_profile = assessed.get("assessment")
    r_meta = assessed.get("meta") or {}
    r_ext = r_meta.get("evidence_extensions") or {}
    r_judgment = ((operation.get("judgment") or {}).get("judgment") if ((operation.get("judgment") or {}).get("execution") or {}).get("status") == "SUCCEEDED"
                  else None)
    sig = out["signatures"]
    sig["pool_signature"] = {"local": local_pool_signature, "remote": r_meta.get("pool_signature")}
    sig["artifact_signature"] = {"local": asvc._artifact_signature(local_profile),
                                 "remote": asvc._artifact_signature(r_profile) if isinstance(r_profile, dict) else None}
    sig["output_signature"] = {"local": (local_judgment or {}).get("output_signature"), "remote": (r_judgment or {}).get("output_signature")}
    diffs = []
    diffs += [(f"profile{p}", k) for p, k in _diff_paths(local_profile, r_profile)]
    diffs += [(f"evidence_extensions{p}", k) for p, k in _diff_paths(local_extensions or {}, r_ext)]
    diffs += [(f"judgment{p}", k) for p, k in _diff_paths(local_judgment, r_judgment)]
    if sig["pool_signature"]["local"] != sig["pool_signature"]["remote"]:
        diffs.append(("pool_signature", "changed"))
    if (local_judgment is None) != (r_judgment is None):
        diffs.append(("judgment_presence", "changed"))
    out["diff_paths"] = [f"{p}:{k}" for p, k in diffs][:100]
    if not diffs:
        out["comparison"] = MATCH
    elif all(k == "added" for _p, k in diffs):
        out["comparison"] = ADDITIVE_DIFFERENCE
    elif {p for p, _k in diffs} <= RATIFIED_AD_HOC:
        out["comparison"] = RATIFIED_TECHNICAL_DIVERGENCE
    else:
        out["comparison"] = MISMATCH
    return out


# ─────────────────────────── registro institucional ───────────────────────────
def record_path() -> Path | None:
    from webapp.services import vanhaus_telemetry as telemetry
    return telemetry.record_path("assessment", PATH_AD_HOC)


def _record(rec: dict) -> None:
    """Una línea JSONL (esquema v1 CONGELADO: infraestructura compartida ``vanhaus_telemetry``). Un fallo del registro se reporta solo con su tipo y
    JAMÁS afecta a LOCAL."""
    try:
        from webapp.services import vanhaus_telemetry as telemetry
        telemetry.append(record_path(), telemetry.sanitize(rec, version=telemetry.RECORD_V1))
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_shadow registro omitido: %s", type(exc).__name__)


# ─────────────────────────── hook AD_HOC ───────────────────────────
def after_adhoc(*, pool: Path, client_dir: str, client_display: str, root_object: str, root_type: str | None, evidence_scope: dict | None,
                local_profile: dict, local_extensions: dict | None, result_id: str | None, operation_id: str, transport: Any = None) -> dict | None:
    """Compara el resultado AD_HOC LOCAL (ya persistido) con VanHaus. NUNCA lanza ni modifica el resultado LOCAL; devuelve el registro (o None si no aplica).
    Debe invocarse con el pool del workspace aún vivo (antes de la limpieza)."""
    if not shadow_requested() or not selected(client_dir, client_display):
        return None
    t0 = time.perf_counter()
    rec: dict[str, Any] = {"contract": LOG_CONTRACT, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "case": {"client_dir": client_dir, "root_object": root_object, "result_id": result_id, "operation_id": operation_id},
                           "path": PATH_AD_HOC, "ruleset": None, "execution_id": None, "comparison": None, "error_code": None,
                           "signatures": {}, "diff_paths": [], "durations_s": {}, "sizes": {}}
    try:
        from webapp.services import assessment_service as asvc
        from webapp.services import vanhaus_client as vh
        settings, why = vh.settings_from_config()
        if settings is None:
            rec.update(comparison=INTEGRATION_FAILURE, error_code=f"{CONFIG_INVALID}:{why}")
            return rec
        rs = asvc.active_ruleset()                                   # ruleset CAPTURADO: el mismo para la ejecución local comparativa y la remota
        rec["ruleset"] = rs
        try:
            tb = time.perf_counter()
            body, sizes = build_request(pool, client_dir, root_object=root_object, root_type=root_type, evidence_scope=evidence_scope,
                                        ruleset=rs, client_ref=operation_id)
            rec["sizes"] = sizes
            rec["durations_s"]["build"] = round(time.perf_counter() - tb, 3)
        except _Limit as exc:
            rec.update(comparison=NOT_EVALUABLE, error_code=f"{LIMIT_EXCEEDED}:{exc.reason}")
            return rec
        except Exception as exc:  # noqa: BLE001 — pool no seleccionable/legible ⇒ no evaluable, nunca ND
            rec.update(comparison=NOT_EVALUABLE, error_code=f"{POOL_UNAVAILABLE}:{type(exc).__name__}")
            return rec
        try:
            resp = vh.VanHausClient(settings, transport=transport).assess(body)
        except vh.VanHausError as exc:
            rec.update(comparison=INTEGRATION_FAILURE, error_code=exc.code if exc.http_status is None else f"{exc.code}:{exc.http_status}")
            return rec
        rec["execution_id"] = resp.execution_id or (resp.body.get("execution_id") if isinstance(resp.body, dict) else None)
        rec["durations_s"]["rtt"] = round(resp.rtt_s, 3)
        rec["sizes"]["response_bytes"] = resp.response_bytes
        tc = time.perf_counter()
        try:
            from tools.catalog.modeling_assessment import shadow as ma_shadow
            files, _conns = pool_files(pool, client_dir)
            local_sig = ma_shadow.pool_signature(pool, files)
            local_judgment = asvc._derive_judgment(copy.deepcopy(local_profile), ruleset=rs)       # SOLO comparación: no se persiste
            cmp = compare(local_profile=local_profile, local_extensions=dict(local_extensions or {}), local_pool_signature=local_sig,
                          local_judgment=local_judgment, operation=resp.body.get("operation") or {})
        except Exception as exc:  # noqa: BLE001
            rec.update(comparison=INTEGRATION_FAILURE, error_code=f"{COMPARISON_ERROR}:{type(exc).__name__}")
            return rec
        rec["durations_s"]["compare"] = round(time.perf_counter() - tc, 3)
        rec.update(comparison=cmp["comparison"], error_code=cmp.get("error_code"), signatures=cmp["signatures"], diff_paths=cmp["diff_paths"])
        return rec
    except Exception as exc:  # noqa: BLE001 — aislamiento total respecto de LOCAL
        rec.update(comparison=INTEGRATION_FAILURE, error_code=f"SHADOW_ERROR:{type(exc).__name__}")
        return rec
    finally:
        rec["durations_s"]["total"] = round(time.perf_counter() - t0, 3)
        _record(rec)
        log.info("vanhaus_shadow op=%s comparison=%s code=%s", operation_id, rec.get("comparison"), rec.get("error_code"))
