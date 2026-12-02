"""VanHaus Assessment SHADOW (API-3.1): comparación EXCLUSIVAMENTE comparativa del camino AD_HOC con el motor autónomo VanHaus.

Principios (GO API-3.1): LOCAL es autoritativo y por defecto; SHADOW solo compara y JAMÁS altera el resultado, la persistencia, la limpieza ni la
experiencia del Hub; REMOTE no está autorizado. GOVERNED (HCA-3.1): ver la sección «SHADOW GOVERNED» al final del módulo.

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
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import config

log = logging.getLogger(__name__)

MODE_SHADOW = "SHADOW"
PATH_AD_HOC = "AD_HOC"
PATH_GOVERNED = "GOVERNED"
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


def pool_files(pool: Path, client_dir: str, domain: str = DOMAIN) -> tuple[list[Path], list[Path]]:
    """(archivos metodológicos del grupo que selecciona el motor del Hub, fichas de conexión del cliente). Solo listados (sin leer contenido).
    ``domain``: ``General`` en AD_HOC; el ``domain_dir`` de la resolución en GOVERNED."""
    from tools.catalog.modeling_assessment import shadow as ma_shadow
    _key, group = ma_shadow.select_pool(pool, client_dir, domain)
    files = sorted({*group["jsons"], *group["txts"]}, key=lambda p: p.relative_to(pool).as_posix())
    conn_base = pool / client_dir / CONEXIONES_DIR
    conns = sorted(conn_base.glob(CONN_GLOB)) if conn_base.is_dir() else []
    return files, conns


def build_request(pool: Path, client_dir: str, *, root_object: str, root_type: str | None, evidence_scope: dict | None, ruleset: str,
                  client_ref: str | None = None, max_body_bytes: int | None = None) -> tuple[bytes, dict]:
    """(cuerpo JSON ``assessment-request/v1``, tamaños). Límites: pre-chequeo por ``stat`` ANTES de leer; post-chequeo del cuerpo serializado. Lanza ``_Limit``.
    ``max_body_bytes`` (CAP-01.B): límite del cuerpo JSON DECODIFICADO; por defecto el histórico (SHADOW, identity). REMOTE pasa el del plan de transporte."""
    files, conns = pool_files(pool, client_dir)
    max_body_bytes = MAX_BODY_BYTES if max_body_bytes is None else max_body_bytes      # None = límite histórico, leído en cada llamada
    entries, sizes = _encode_files(pool, files, conns, max_body_bytes)
    pool_doc: dict[str, Any] = {"client": client_dir, "domain": DOMAIN, "root_object": root_object, "generic_root": True, "files": entries}
    if root_type is not None:
        pool_doc["root_type"] = root_type
    if evidence_scope:
        pool_doc["evidence_scope"] = evidence_scope
    req: dict[str, Any] = {"contract": "assessment-request/v1", "mode": PARITY_MODE, "path": PATH_AD_HOC, "ruleset": ruleset, "pool": pool_doc}
    if client_ref:
        req["client_ref"] = client_ref
    body = json.dumps(req, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(body) > max_body_bytes:
        raise _Limit("BODY_TOO_LARGE")
    return body, {**sizes, "body_bytes": len(body)}


def _encode_files(pool: Path, files: list[Path], conns: list[Path], max_body_bytes: int | None = None) -> tuple[list[dict], dict]:
    """(entradas ``{path, content_b64}``, tamaños). Bytes EXACTOS del grupo + fichas en proyección mínima (API-D07). Lanza ``_Limit`` antes de leer."""
    max_body_bytes = MAX_BODY_BYTES if max_body_bytes is None else max_body_bytes
    if len(files) + len(conns) > MAX_FILES:
        raise _Limit("TOO_MANY_FILES")
    sizes = [p.stat().st_size for p in files]
    conn_sizes = [p.stat().st_size for p in conns]
    if any(s > MAX_FILE_BYTES for s in sizes):
        raise _Limit("FILE_TOO_LARGE")
    if sum(_b64_len(s) for s in sizes) + sum(_b64_len(s) for s in conn_sizes) > max_body_bytes:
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
    return entries, {"files": len(files), "connection_files": len(conns), "file_bytes": file_bytes}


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


# ═══════════════════════════ SHADOW GOVERNED (HCA-3.1) ═══════════════════════════
# Decisiones ratificadas (GO HCA-3.1):
#  · HCA-D10 (A3): ``ratified_contracts`` = ``judgment_decisions.consumed(<Juicio LOCAL persistido>)``: el registro de ENTRADA de la única resolución que hizo el
#    Hub en esta operación (``decision_inputs``), reinyectado SIN PÉRDIDA. Nunca se relee el registro de decisiones ni se resuelve nada de nuevo. Antes de enviar se
#    verifica la idempotencia (``decision_inputs(consumed(j)) == j.decision_inputs``); si no se cumple: NOT_EVALUABLE sin tráfico.
#  · HCA-D11: hook POSTERIOR a la persistencia del sobre; ejecución SINCRÓNICA en el hilo del llamador, con el single-flight ya liberado y sin ningún lock de
#    escritura retenido (si el hilo retiene el ``writer_lock`` del Catálogo: NOT_EVALUABLE:WRITE_LOCK_HELD sin tráfico). Sin worker, sin cola, sin reintentos.
#  · HCA-D12: ``governed_names`` = los EFECTIVOS que recibió el motor LOCAL (``_engine_assess(inputs_out=…)``), no una segunda resolución.
#  · HCA-D13: cubre todo llamador de ``assessment_service.generate`` (A: Catálogo; E: backfill reassess; B: regeneración masiva, que invoca la MISMA función con
#    los mismos argumentos). Fuera de alcance: publicación (``prepare_regeneration``), actualización gobernada y vista previa (``_regenerate_core``) y toda
#    reconstrucción con ``connection_spaces`` fijado.
#  · HCA-D14: U3-D08 con alcance ESTRICTO (``_u3d08``).
#  · HCA-D15: homologación solo con evidencia sintética y transporte simulado.
# El sidecar estructural NO viaja: VanHaus lo reconstruye y se compara contra el sidecar persistido por LOCAL.
RATIFIED_GOVERNED = "U3-D08"
WRITE_LOCK_HELD, PUBLICATION_IN_PROGRESS, POOL_DRIFT = "WRITE_LOCK_HELD", "PUBLICATION_IN_PROGRESS", "POOL_DRIFT"
CONTEXT_EXCLUDED, RATIFIED_REPLAY_NOT_LOSSLESS = "CONTEXT_EXCLUDED", "RATIFIED_REPLAY_NOT_LOSSLESS"
CONNECTION_CONTEXT_DRIFT, CONNECTION_CONTEXT_UNVERIFIABLE = "CONNECTION_CONTEXT_DRIFT", "CONNECTION_CONTEXT_UNVERIFIABLE"
LOCAL_STRUCTURAL_EVIDENCE_ERROR, REMOTE_STRUCTURAL_REPORT_INVALID = "LOCAL_STRUCTURAL_EVIDENCE_ERROR", "REMOTE_STRUCTURAL_REPORT_INVALID"
_STRUCTURAL_STAGE, _STRUCTURAL_ERROR = "STRUCTURAL_EVIDENCE", "STRUCTURAL_EVIDENCE_ERROR"


def governed_requested() -> bool:
    from webapp.services import vanhaus_adoption as adoption
    return adoption.assessment_path_shadow(PATH_GOVERNED) and bool(_allowlist())


def _projected_digest(pairs: Iterable[tuple[str, bytes]]) -> str:
    h = hashlib.sha256()
    for rel, projected in sorted(pairs):
        h.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(projected).hexdigest().encode("ascii") + b"\n")
    return h.hexdigest()


def connection_context_digest(pool: Path, client_dir: str) -> str:
    """Digest INTERNO (no público, no persistido, no transmitido) del contexto de conexiones que consume el Assessment: ruta + proyección API-D07
    (``name``/``typeId`` y forma del documento) de CADA ficha ``Conexiones/conn_space_*.json`` del cliente. Lo mismo que lee ``connection_types``."""
    conn_base = pool / client_dir / CONEXIONES_DIR
    conns = sorted(conn_base.glob(CONN_GLOB)) if conn_base.is_dir() else []
    return _projected_digest((p.relative_to(pool).as_posix(), project_connection_file(p.read_bytes())) for p in conns)


def governed_probe(client: str, client_dir: str, *, connection_spaces: Any = None, pool_root: Path | None = None) -> dict | None:
    """Contenedor de captura si SHADOW GOVERNED aplica a (cliente) en este contexto; ``None`` en LOCAL (sin I/O). Con ``connection_spaces`` fijado
    (actualización gobernada D) no aplica: fuera de alcance (HCA-D13). Solo si aplica (HCA-3.1a): lee el contexto de conexiones ANTES de que corra el
    motor LOCAL, para verificar después que el request transporta EXACTAMENTE ese contexto (las fichas no entran en ``pool_signature``)."""
    if not governed_requested() or not selected(client_dir, client) or connection_spaces is not None:
        return None
    probe: dict[str, Any] = {"engine": {}, "structural": {}, "client": client, "connections": {"digest": None, "error": None}}
    try:
        probe["connections"]["digest"] = connection_context_digest(Path(pool_root), client_dir) if pool_root is not None else None
    except Exception as exc:  # noqa: BLE001 — no verificable ⇒ la sombra no se envía (nunca afecta a LOCAL)
        probe["connections"]["error"] = type(exc).__name__
    return probe


def ratified_for(judgment: dict | None) -> tuple[list[dict], bool]:
    """(``ratified_contracts`` a enviar, ¿replay sin pérdida verificado?). HCA-D10: proyección de ``decision_inputs`` del Juicio LOCAL; sin
    ``decision_inputs`` (ruleset < v3) la entrada LOCAL fue vacía."""
    from tools.catalog.methodological_judgment.engine import decision_inputs
    from webapp.services import judgment_decisions as jd
    ratified = jd.consumed(judgment)
    di = (judgment or {}).get("decision_inputs")
    if di is None:
        return ratified, not ratified
    return ratified, decision_inputs(ratified) == di


def build_request_governed(pool: Path, client_dir: str, domain_dir: str, *, terminal_am: str, ruleset: str, ratified: list[dict],
                           governed_names: dict | None, client_ref: str | None = None,
                           connection_spaces: list[str] | None = None, max_body_bytes: int | None = None) -> tuple[bytes, dict, list[Path], str]:
    """(cuerpo ``assessment-request/v1`` GOVERNED, tamaños, archivos metodológicos, digest del contexto de conexiones EFECTIVAMENTE codificado). AM terminal:
    sin ``generic_root``/``root_type``/``evidence_scope``; sin ``connection_spaces`` (fuera de alcance) y SIN sidecar (lo reconstruye VanHaus). Lanza ``_Limit``."""
    files, conns = pool_files(pool, client_dir, domain_dir)
    max_body_bytes = MAX_BODY_BYTES if max_body_bytes is None else max_body_bytes      # None = límite histórico, leído en cada llamada
    entries, sizes = _encode_files(pool, files, conns, max_body_bytes)
    conn_rels = {p.relative_to(pool).as_posix() for p in conns}
    sent_digest = _projected_digest((e["path"], base64.b64decode(e["content_b64"])) for e in entries if e["path"] in conn_rels)
    pool_doc: dict[str, Any] = {"client": client_dir, "domain": domain_dir, "root_object": terminal_am, "files": entries}
    if governed_names:
        pool_doc["governed_names"] = governed_names
    if connection_spaces is not None:                             # HCA-4/6B (REMOTE, actualización gobernada): Spaces del origen autorizado; SHADOW nunca lo pasa
        pool_doc["connection_spaces"] = list(connection_spaces)
    req: dict[str, Any] = {"contract": "assessment-request/v1", "mode": PARITY_MODE, "path": PATH_GOVERNED, "ruleset": ruleset,
                           "ratified_contracts": ratified, "pool": pool_doc}
    if client_ref:
        req["client_ref"] = client_ref
    body = json.dumps(req, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(body) > max_body_bytes:
        raise _Limit("BODY_TOO_LARGE")
    return body, {**sizes, "body_bytes": len(body)}, files, sent_digest


def _remote_parts(operation: dict) -> tuple[dict | None, dict, dict, dict | None, dict | None]:
    assessed = operation.get("assessment") or {}
    r_meta = assessed.get("meta") or {}
    jo = operation.get("judgment") or {}
    r_judgment = jo.get("judgment") if (jo.get("execution") or {}).get("status") == "SUCCEEDED" else None
    r_sidecar = (operation.get("structural_evidence") or {}).get("sidecar")
    return assessed.get("assessment"), r_meta, r_meta.get("evidence_extensions") or {}, r_judgment, r_sidecar


def _u3d08(local_structural_error: str | None, ex: dict, diffs_assessment: list) -> bool:
    """U3-D08 con alcance ESTRICTO (HCA-D14): solo si LOCAL registró una EXCEPCIÓN al construir el sidecar (no una ausencia legítima) Y el remoto respondió
    exactamente FAILED / STRUCTURAL_EVIDENCE / STRUCTURAL_EVIDENCE_ERROR Y la evaluación (perfil, extensiones, pool) es idéntica. Cualquier otra combinación no lo es."""
    return (bool(local_structural_error) and ex.get("status") == "FAILED" and ex.get("stage") == _STRUCTURAL_STAGE
            and ex.get("error_code") == _STRUCTURAL_ERROR and not diffs_assessment)


def _structural_report_coherent(report: Any) -> bool:
    """Reporte estructural remoto de un GOVERNED SUCCEEDED (``operation._governed_structural``): ``BUILT`` con sidecar o ``NOT_BUILT`` sin él."""
    if not isinstance(report, dict):
        return False
    status, sidecar = report.get("status"), report.get("sidecar")
    return (status == "BUILT" and isinstance(sidecar, dict)) or (status == "NOT_BUILT" and sidecar is None)


def compare_governed(*, local_profile: dict, local_extensions: dict, local_pool_signature: str | None, local_sidecar: dict | None,
                     local_structural_error: str | None, local_judgment: dict | None, operation: dict) -> dict:
    """Clases: MATCH · MISMATCH · ADDITIVE_DIFFERENCE · RATIFIED_TECHNICAL_DIVERGENCE (solo U3-D08 estricto) · NOT_EVALUABLE. Rutas sin valores.

    Semántica estructural (HCA-3.1a):
      A. ausencia legítima en ambos lados (LOCAL sin excepción + remoto ``NOT_BUILT``) ⇒ parte del MATCH;
      B. sidecars válidos y equivalentes ⇒ parte del MATCH;
      C. sidecar presente en un solo lado (sin fallo técnico) ⇒ MISMATCH (``structural_sidecar…``);
      D. fallo técnico no ratificado (excepción LOCAL con remoto SUCCEEDED; remoto FAILED en otra etapa/código; reporte remoto incoherente) ⇒ NOT_EVALUABLE;
      E. U3-D08 (excepción LOCAL + remoto FAILED/STRUCTURAL_EVIDENCE/STRUCTURAL_EVIDENCE_ERROR + evaluación idéntica) ⇒ RATIFIED_TECHNICAL_DIVERGENCE."""
    from webapp.services import assessment_service as asvc
    out: dict[str, Any] = {"signatures": {}, "diff_paths": []}
    ex = operation.get("execution") or {}
    if operation.get("path") != PATH_GOVERNED:
        return {**out, "comparison": NOT_EVALUABLE, "error_code": "REMOTE_PATH_MISMATCH"}
    r_profile, r_meta, r_ext, r_judgment, r_sidecar = _remote_parts(operation)
    sig = out["signatures"]
    sig["pool_signature"] = {"local": local_pool_signature, "remote": r_meta.get("pool_signature")}
    sig["artifact_signature"] = {"local": asvc._artifact_signature(local_profile),
                                 "remote": asvc._artifact_signature(r_profile) if isinstance(r_profile, dict) else None}
    assessment_diffs = [(f"profile{p}", k) for p, k in _diff_paths(local_profile, r_profile)]
    assessment_diffs += [(f"evidence_extensions{p}", k) for p, k in _diff_paths(local_extensions or {}, r_ext)]
    if sig["pool_signature"]["local"] != sig["pool_signature"]["remote"]:
        assessment_diffs.append(("pool_signature", "changed"))
    if ex.get("status") != "SUCCEEDED":
        if _u3d08(local_structural_error, ex, assessment_diffs):
            return {**out, "comparison": RATIFIED_TECHNICAL_DIVERGENCE, "error_code": RATIFIED_GOVERNED}
        return {**out, "comparison": NOT_EVALUABLE, "error_code": f"REMOTE_{ex.get('status') or 'UNKNOWN'}:{ex.get('stage')}:{ex.get('error_code')}"}
    # HCA-3.1a — semántica estructural: una excepción LOCAL al construir el sidecar es un FALLO TÉCNICO, no una ausencia legítima. Fuera de U3-D08 (arriba)
    # nunca se compara como si el sidecar «faltara en ambos lados»: no es evaluable. Y la ausencia remota solo es legítima con un reporte coherente (NOT_BUILT).
    if local_structural_error:                                          # las diferencias de evaluación (si las hay) quedan como diagnóstico, sin clasificar
        return {**out, "comparison": NOT_EVALUABLE, "error_code": f"{LOCAL_STRUCTURAL_EVIDENCE_ERROR}:{local_structural_error}",
                "diff_paths": [f"{p}:{k}" for p, k in assessment_diffs][:100]}
    if not assessment_diffs and not _structural_report_coherent(operation.get("structural_evidence")):
        return {**out, "comparison": NOT_EVALUABLE, "error_code": REMOTE_STRUCTURAL_REPORT_INVALID}
    lj, rj = local_judgment or {}, r_judgment or {}
    sig["output_signature"] = {"local": lj.get("output_signature"), "remote": rj.get("output_signature")}
    sig["decision_inputs_signature"] = {"local": (lj.get("decision_inputs") or {}).get("signature"), "remote": (rj.get("decision_inputs") or {}).get("signature")}
    sig["structural_evidence_digest"] = {"local": (lj.get("structural_evidence") or {}).get("digest"), "remote": (rj.get("structural_evidence") or {}).get("digest")}
    diffs = list(assessment_diffs)
    diffs += [(f"structural_sidecar{p}", k) for p, k in _diff_paths(local_sidecar, r_sidecar)]
    diffs += [(f"judgment{p}", k) for p, k in _diff_paths(local_judgment, r_judgment)]
    if (local_judgment is None) != (r_judgment is None):
        diffs.append(("judgment_presence", "changed"))
    out["diff_paths"] = [f"{p}:{k}" for p, k in diffs][:100]
    if not diffs:
        out["comparison"] = MATCH
    elif all(k == "added" for _p, k in diffs):
        out["comparison"] = ADDITIVE_DIFFERENCE
    else:
        out["comparison"] = MISMATCH
    return out


def _write_lock_held() -> bool:
    from tools.catalog import publication_txn
    return getattr(publication_txn._state, "depth", 0) > 0


def after_governed(capture: dict, transport: Any = None) -> dict | None:
    """Compara el Assessment GOVERNED LOCAL (YA persistido) con VanHaus. NUNCA lanza ni modifica LOCAL; registra en ``governed.jsonl`` (v2) y devuelve el registro."""
    import uuid
    t0 = time.perf_counter()
    rec: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "path": PATH_GOVERNED, "client_ref": uuid.uuid4().hex,
                           "case": {"client_dir": capture.get("client_dir"), "terminal_am": capture.get("terminal_am"), "generated_at": capture.get("generated_at")},
                           "ruleset": None, "execution_id": None, "comparison": None, "error_code": None, "error": None,
                           "signatures": {}, "diff_paths": [], "durations_s": {}, "sizes": {}}
    try:
        judgment = capture.get("judgment")
        rs = (judgment or {}).get("ruleset_version")
        rec["ruleset"] = rs
        if _write_lock_held():                                          # HCA-D11: jamás con un lock de escritura retenido
            rec.update(comparison=NOT_EVALUABLE, error_code=WRITE_LOCK_HELD)
            return rec
        if (capture.get("engine") or {}).get("connection_spaces") is not None:
            rec.update(comparison=NOT_EVALUABLE, error_code=CONTEXT_EXCLUDED)
            return rec
        if not rs:
            rec.update(comparison=NOT_EVALUABLE, error_code="LOCAL_JUDGMENT_ABSENT")
            return rec
        ratified, lossless = ratified_for(judgment)
        rec["sizes"]["ratified_contracts"] = len(ratified)
        if not lossless:
            rec.update(comparison=NOT_EVALUABLE, error_code=RATIFIED_REPLAY_NOT_LOSSLESS)
            return rec
        from core import publication_gate
        from tools.catalog.modeling_assessment import shadow as ma_shadow
        from webapp.services import assessment_service as asvc
        from webapp.services import vanhaus_client as vh
        settings, why = vh.settings_from_config()
        if settings is None:
            rec.update(comparison=INTEGRATION_FAILURE, error_code=f"{CONFIG_INVALID}:{why}")
            return rec
        pool = Path(capture["pool_root"])
        governed_names = (capture.get("engine") or {}).get("governed_names")
        rec["sizes"]["governed_names"] = len(governed_names or {})
        try:
            publication_gate.check(asvc.catalog_dir(), wait=0)          # una publicación en activación: no se lee el pool (sin espera)
        except Exception as exc:  # noqa: BLE001
            rec.update(comparison=NOT_EVALUABLE, error_code=f"{PUBLICATION_IN_PROGRESS}:{type(exc).__name__}")
            return rec
        try:
            tb = time.perf_counter()
            body, sizes, files, sent_conn_digest = build_request_governed(pool, capture["client_dir"], capture["domain_dir"], terminal_am=capture["terminal_am"],
                                                                          ruleset=rs, ratified=ratified, governed_names=governed_names, client_ref=rec["client_ref"])
            read_sig = ma_shadow.pool_signature(pool, files)
            rec["sizes"].update(sizes)
            rec["durations_s"]["build"] = round(time.perf_counter() - tb, 3)
        except _Limit as exc:
            rec.update(comparison=NOT_EVALUABLE, error_code=f"{LIMIT_EXCEEDED}:{exc.reason}")
            return rec
        except Exception as exc:  # noqa: BLE001 — pool no seleccionable/legible ⇒ no evaluable, nunca ND
            rec.update(comparison=NOT_EVALUABLE, error_code=f"{POOL_UNAVAILABLE}:{type(exc).__name__}")
            return rec
        if read_sig != capture.get("pool_signature"):                   # el pool canónico cambió después de LOCAL: otra operación, no se compara
            rec.update(comparison=NOT_EVALUABLE, error_code=POOL_DRIFT)
            return rec
        conn_ctx = capture.get("connections") or {}                     # HCA-3.1a: el contexto de conexiones enviado debe ser EXACTAMENTE el leído antes de LOCAL
        if conn_ctx.get("digest") is None:
            rec.update(comparison=NOT_EVALUABLE, error_code=f"{CONNECTION_CONTEXT_UNVERIFIABLE}:{conn_ctx.get('error') or 'ABSENT'}")
            return rec
        if sent_conn_digest != conn_ctx["digest"]:
            rec.update(comparison=NOT_EVALUABLE, error_code=CONNECTION_CONTEXT_DRIFT)
            return rec
        try:
            resp = vh.VanHausClient(settings, transport=transport).assess(body)
        except vh.VanHausError as exc:
            rec.update(comparison=INTEGRATION_FAILURE, error_code=exc.code if exc.http_status is None else f"{exc.code}:{exc.http_status}",
                       error=exc.as_record(), execution_id=getattr(exc, "execution_id", None))
            return rec
        rec["execution_id"] = resp.execution_id or (resp.body.get("execution_id") if isinstance(resp.body, dict) else None)
        rec["durations_s"]["rtt"] = round(resp.rtt_s, 3)
        rec["sizes"]["response_bytes"] = resp.response_bytes
        tc = time.perf_counter()
        try:
            cmp = compare_governed(local_profile=capture["profile"], local_extensions=capture.get("extensions") or {},
                                   local_pool_signature=capture.get("pool_signature"), local_sidecar=capture.get("sidecar"),
                                   local_structural_error=(capture.get("structural") or {}).get("error"), local_judgment=judgment,
                                   operation=resp.body.get("operation") or {})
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
        try:
            from webapp.services import vanhaus_telemetry as telemetry
            telemetry.write("assessment", PATH_GOVERNED, rec)
        except Exception as exc:  # noqa: BLE001
            log.warning("vanhaus_shadow registro omitido: %s", type(exc).__name__)
        log.info("vanhaus_shadow governed ref=%s comparison=%s code=%s", rec.get("client_ref"), rec.get("comparison"), rec.get("error_code"))
