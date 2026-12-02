"""Construcción de ``assessment-request/v1`` (AD_HOC y GOVERNED) para el servicio metodológico externo (CIS-01).

Piezas homologadas (API-3.1, HCA-3.1, HCA-4/6B) que antes vivían en el módulo de comparación SHADOW (retirado en CIS-01), sin cambio de contenido:
* AD_HOC: contexto REAL del camino AD_HOC del Hub (``assess_evidence_root``): cliente, dominio ``General``, objeto raíz, ``generic_root=True``,
  ``root_type`` del extractor, ``evidence_scope`` real y el ruleset vigente. Archivos: los del grupo que el motor del Hub selecciona
  (``shadow.select_pool``) con bytes EXACTOS y rutas relativas, más las fichas ``<cliente>/Conexiones/conn_space_*.json`` en su PROYECCIÓN MÍNIMA.
* GOVERNED: AM terminal, ``governed_names``, ``ratified_contracts`` (decisiones consumidas del Juicio vigente), ``connection_spaces`` si la reconstrucción
  gobernada lo fija; sin sidecar (lo reconstruye el servicio).
* API-D07 (``project_connection_file``): el único consumidor de las fichas en el Assessment es ``connection_catalog.connection_types`` (+ ``spaces_of``),
  que usa el nombre de archivo, la forma del documento y ``name``/``typeId`` de cada ítem. La proyección conserva exactamente eso.

Límites (CIS-01): los ANUNCIADOS por el servicio en el plan de transporte negociado (``vanhaus_client.TransportPlan``): cuerpo decodificado, cantidad y
tamaño de archivos. ``None`` = el servicio no anunció ese límite (el consumidor no inventa uno). Pre-chequeo por ``stat`` ANTES de leer y post-chequeo del
cuerpo serializado: un exceso es ``RequestLimit`` (rechazo local, sin conexión).
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

PATH_AD_HOC, PATH_GOVERNED = "AD_HOC", "GOVERNED"
PARITY_MODE = "BASELINE_PARITY"
DOMAIN = "General"
CONEXIONES_DIR, CONN_GLOB = "Conexiones", "conn_space_*.json"


class RequestLimit(Exception):
    """El request excede un límite anunciado por el servicio. ``reason`` estable (TOO_MANY_FILES, FILE_TOO_LARGE, BODY_TOO_LARGE[_ESTIMATED])."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def limits_of(plan: Any) -> dict:
    """Límites del plan negociado para los constructores (``None`` = no anunciado)."""
    return {"max_body_bytes": getattr(plan, "max_decoded_bytes", None), "max_files": getattr(plan, "max_files", None),
            "max_file_bytes": getattr(plan, "max_file_bytes", None)}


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


def _encode_files(pool: Path, files: list[Path], conns: list[Path], *, max_body_bytes: int | None, max_files: int | None,
                  max_file_bytes: int | None) -> tuple[list[dict], dict]:
    """(entradas ``{path, content_b64}``, tamaños). Bytes EXACTOS del grupo + fichas en proyección mínima (API-D07). Lanza ``RequestLimit`` antes de leer."""
    if max_files is not None and len(files) + len(conns) > max_files:
        raise RequestLimit("TOO_MANY_FILES")
    sizes = [p.stat().st_size for p in files]
    conn_sizes = [p.stat().st_size for p in conns]
    if max_file_bytes is not None and any(s > max_file_bytes for s in sizes):
        raise RequestLimit("FILE_TOO_LARGE")
    if max_body_bytes is not None and sum(_b64_len(s) for s in sizes) + sum(_b64_len(s) for s in conn_sizes) > max_body_bytes:
        raise RequestLimit("BODY_TOO_LARGE_ESTIMATED")
    entries, file_bytes = [], 0
    for p in files:
        raw = p.read_bytes()                                       # bytes EXACTOS: nunca se normalizan
        if max_file_bytes is not None and len(raw) > max_file_bytes:
            raise RequestLimit("FILE_TOO_LARGE")
        entries.append({"path": p.relative_to(pool).as_posix(), "content_b64": base64.b64encode(raw).decode("ascii")})
        file_bytes += len(raw)
    for p in conns:
        raw = project_connection_file(p.read_bytes())               # solo el transporte se minimiza; el archivo del workspace no se toca
        entries.append({"path": p.relative_to(pool).as_posix(), "content_b64": base64.b64encode(raw).decode("ascii")})
        file_bytes += len(raw)
    return entries, {"files": len(files), "connection_files": len(conns), "file_bytes": file_bytes}


def _serialize(req: dict, max_body_bytes: int | None) -> bytes:
    body = json.dumps(req, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if max_body_bytes is not None and len(body) > max_body_bytes:
        raise RequestLimit("BODY_TOO_LARGE")
    return body


def build_request(pool: Path, client_dir: str, *, root_object: str, root_type: str | None, evidence_scope: dict | None, ruleset: str,
                  client_ref: str | None = None, max_body_bytes: int | None = None, max_files: int | None = None,
                  max_file_bytes: int | None = None) -> tuple[bytes, dict]:
    """(cuerpo JSON ``assessment-request/v1`` AD_HOC, tamaños). Lanza ``RequestLimit``."""
    files, conns = pool_files(pool, client_dir)
    entries, sizes = _encode_files(pool, files, conns, max_body_bytes=max_body_bytes, max_files=max_files, max_file_bytes=max_file_bytes)
    pool_doc: dict[str, Any] = {"client": client_dir, "domain": DOMAIN, "root_object": root_object, "generic_root": True, "files": entries}
    if root_type is not None:
        pool_doc["root_type"] = root_type
    if evidence_scope:
        pool_doc["evidence_scope"] = evidence_scope
    req: dict[str, Any] = {"contract": "assessment-request/v1", "mode": PARITY_MODE, "path": PATH_AD_HOC, "ruleset": ruleset, "pool": pool_doc}
    if client_ref:
        req["client_ref"] = client_ref
    body = _serialize(req, max_body_bytes)
    return body, {**sizes, "body_bytes": len(body)}


def build_request_governed(pool: Path, client_dir: str, domain_dir: str, *, terminal_am: str, ruleset: str, ratified: list[dict],
                           governed_names: dict | None, client_ref: str | None = None, connection_spaces: list[str] | None = None,
                           max_body_bytes: int | None = None, max_files: int | None = None,
                           max_file_bytes: int | None = None) -> tuple[bytes, dict, list[Path]]:
    """(cuerpo ``assessment-request/v1`` GOVERNED, tamaños, archivos metodológicos). AM terminal: sin ``generic_root``/``root_type``/``evidence_scope``
    y SIN sidecar (lo reconstruye el servicio). Lanza ``RequestLimit``."""
    files, conns = pool_files(pool, client_dir, domain_dir)
    entries, sizes = _encode_files(pool, files, conns, max_body_bytes=max_body_bytes, max_files=max_files, max_file_bytes=max_file_bytes)
    pool_doc: dict[str, Any] = {"client": client_dir, "domain": domain_dir, "root_object": terminal_am, "files": entries}
    if governed_names:
        pool_doc["governed_names"] = governed_names
    if connection_spaces is not None:                             # actualización gobernada: Spaces del origen autorizado
        pool_doc["connection_spaces"] = list(connection_spaces)
    req: dict[str, Any] = {"contract": "assessment-request/v1", "mode": PARITY_MODE, "path": PATH_GOVERNED, "ruleset": ruleset,
                           "ratified_contracts": ratified, "pool": pool_doc}
    if client_ref:
        req["client_ref"] = client_ref
    body = _serialize(req, max_body_bytes)
    return body, {**sizes, "body_bytes": len(body)}, files


def write_lock_held() -> bool:
    """¿El hilo retiene el ``writer_lock`` de la publicación? (nunca se abre red con él retenido fuera de la unidad de publicación)."""
    from tools.catalog import publication_txn
    return getattr(publication_txn._state, "depth", 0) > 0
