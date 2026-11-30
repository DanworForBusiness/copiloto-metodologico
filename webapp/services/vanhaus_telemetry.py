"""Telemetría JSONL de la adopción de VanHaus por capacidad y camino (HCA-1). Custodia institucional local, fuera del repo y de rutas públicas.

Archivos bajo ``<ASSESSMENT_CACHE_DIR>/vanhaus_shadow/`` (``assessment_service.cache_dir()``; si es None no se registra):
  * ``ad_hoc.jsonl``   — Assessment AD_HOC (API-3.1). Esquema ``vanhaus-shadow-record/v1`` CONGELADO (compatibilidad con registros anteriores):
                         la capacidad queda implícita por archivo y ``path``.
  * ``governed.jsonl`` — Assessment GOVERNED (reservado; sin hook en HCA-1).
  * ``catalog.jsonl``  — Catalog (reservado; sin hook en HCA-1).
Los registros de capacidades NUEVAS usan ``vanhaus-shadow-record/v2`` = v1 + ``capability`` + ``client_ref`` + ``error`` (metadatos de
``VanHausError.as_record``). ``sanitize`` admite SOLO claves de nivel superior conocidas y descarta el resto: nunca credenciales, headers
Authorization, pools, CSN, curaduría, valores de diffs, ni respuestas remotas. La retención NO cambia en esta etapa (diferida).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)

RECORD_V1 = "vanhaus-shadow-record/v1"
RECORD_V2 = "vanhaus-shadow-record/v2"
_FILES = {("assessment", "AD_HOC"): "ad_hoc.jsonl", ("assessment", "GOVERNED"): "governed.jsonl", ("catalog", None): "catalog.jsonl"}
V1_KEYS = frozenset({"contract", "ts", "case", "path", "ruleset", "execution_id", "comparison", "error_code", "signatures", "diff_paths",
                     "durations_s", "sizes"})
V2_KEYS = V1_KEYS | {"capability", "client_ref", "error", "levels"}
ERROR_KEYS = frozenset({"code", "http_status", "service_code", "reason", "body_shape", "retry_after_present"})


def record_path(capability: str, path: str | None = None) -> Path | None:
    name = _FILES.get((capability, path if capability == "assessment" else None))
    if name is None:
        raise ValueError("capacidad/camino de telemetría desconocido")
    from webapp.services import assessment_service as asvc
    base = asvc.cache_dir()
    return None if base is None else Path(base) / "vanhaus_shadow" / name


def sanitize(rec: dict, *, version: str) -> dict:
    """Solo claves de nivel superior conocidas; ``error`` restringido a metadatos técnicos; diff paths sin valores (cadenas, máx. 100)."""
    keys = V1_KEYS if version == RECORD_V1 else V2_KEYS
    out = {k: v for k, v in rec.items() if k in keys}
    if isinstance(out.get("error"), dict):
        out["error"] = {k: v for k, v in out["error"].items() if k in ERROR_KEYS}
    if "diff_paths" in out:
        out["diff_paths"] = [p for p in (out["diff_paths"] or []) if isinstance(p, str)][:100]
    out["contract"] = version
    return out


def append(path: Path | None, rec: dict) -> None:
    """Una línea JSONL. Un fallo se reporta solo con su tipo y JAMÁS afecta al resultado LOCAL."""
    try:
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_shadow registro omitido: %s", type(exc).__name__)


def write(capability: str, path: str | None, rec: dict) -> None:
    """Registro de capacidades nuevas (v2). El AD_HOC v1 sigue escribiéndose desde ``assessment_shadow`` con su esquema congelado."""
    try:
        target = record_path(capability, path)
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_shadow registro omitido: %s", type(exc).__name__)
        return
    append(target, sanitize({**rec, "capability": capability}, version=RECORD_V2))
