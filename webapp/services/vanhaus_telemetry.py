"""Telemetría JSONL de la adopción de VanHaus por capacidad y camino (HCA-1). Custodia institucional local, fuera del repo y de rutas públicas.

Archivos bajo ``<ASSESSMENT_CACHE_DIR>/vanhaus_shadow/`` (``assessment_service.cache_dir()``; si es None no se registra):
  * ``ad_hoc.jsonl``   — Assessment AD_HOC (API-3.1). Esquema ``vanhaus-shadow-record/v1`` CONGELADO (compatibilidad con registros anteriores):
                         la capacidad queda implícita por archivo y ``path``.
  * ``governed.jsonl`` — Assessment GOVERNED (HCA-3.1; esquema v2).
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
_FILES = {("assessment", "AD_HOC"): "ad_hoc.jsonl", ("assessment", "GOVERNED"): "governed.jsonl", ("catalog", None): "catalog.jsonl",
          ("assessment", "AD_HOC_REMOTE"): "ad_hoc_remote.jsonl"}   # HCA-4/6B: AD_HOC REMOTE (v2) separado del v1 congelado
V1_KEYS = frozenset({"contract", "ts", "case", "path", "ruleset", "execution_id", "comparison", "error_code", "signatures", "diff_paths",
                     "durations_s", "sizes"})
V2_KEYS = V1_KEYS | {"capability", "client_ref", "error", "levels", "executor",   # executor: HCA-4/6 (VANHAUS_REMOTE)
                     "transport",   # CAP-01.B: plan y tamaños de transporte (encoding, wire/decoded bytes, compresión); nunca contenido
                     "resources", "diagnostic"}   # OBS-01: execution-resources/v1 reducido + diagnóstico saneado (hub-execution-stats/v1)
TRANSPORT_KEYS = frozenset({"encoding", "capability", "max_wire_bytes", "max_decoded_bytes", "decoded_bytes", "wire_bytes", "compress_s",
                            "rejected",
                            # modalidad gobernada (credencial única): metadatos del ciclo, nunca la clave ni la Idempotency-Key
                            "mode", "replay", "recovered", "governed_execution_id", "governed_state", "governed_outcome"})
ERROR_KEYS = frozenset({"code", "http_status", "service_code", "reason", "body_shape", "retry_after_present"})
DIAGNOSTIC_KEYS = frozenset({"cause_class", "code", "stage", "engine_code", "engine_status", "execution_id"})
RESOURCE_KEYS = frozenset({"contract", "scope", "rss_bytes", "process_peak_rss_bytes", "peak_exact", "samples", "sample_interval_ms", "rss_source",
                           "cpu_s", "total_s", "stages_s", "transport", "status"})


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
    if isinstance(out.get("transport"), dict):
        out["transport"] = {k: v for k, v in out["transport"].items() if k in TRANSPORT_KEYS}
    elif "transport" in out:
        del out["transport"]
    for key, allowed in (("diagnostic", DIAGNOSTIC_KEYS), ("resources", RESOURCE_KEYS)):   # OBS-01: resúmenes ya saneados; se re-filtran
        if key in out and not isinstance(out[key], dict):
            del out[key]
        elif key in out:
            out[key] = {k: v for k, v in out[key].items() if k in allowed}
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
    """Registro de ejecuciones REMOTE (v2). El esquema v1 (AD_HOC SHADOW, retirado en CIS-01) se conserva solo para leer registros históricos."""
    try:
        target = record_path(capability, path)
    except Exception as exc:  # noqa: BLE001
        log.warning("vanhaus_shadow registro omitido: %s", type(exc).__name__)
        return
    append(target, sanitize({**rec, "capability": capability}, version=RECORD_V2))
