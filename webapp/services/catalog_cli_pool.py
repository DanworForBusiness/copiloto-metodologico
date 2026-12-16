"""Procedencia del Catálogo de modelos: SOLO la captura por Datasphere CLI acreditada de cada cliente.

El pool (``.csn_cache``) lo comparten dos recorridos: la captura por CLI («Publicar modelo», que deja un manifiesto por modelo en
``.lineage_runs/<cliente>/…``) y las descargas de SharePoint (registradas en ``.download_manifest``). «Regenerar catálogo» trabaja sobre una copia temporal
que contiene únicamente los archivos acreditados: no descarga, no mezcla y no elimina nada del pool.

Un cliente está acreditado si TODOS los objetos de TODOS sus manifiestos de captura están en el pool y siguen siendo los capturados:
  * si el manifiesto guarda el ``sha256`` del objeto, el contenido debe coincidir con alguna captura;
  * si no lo guarda (manifiestos anteriores), el archivo no puede figurar como descargado de SharePoint.
Cualquier otra cosa bloquea a ESE cliente: se conserva su Catálogo vigente y no se solicita nada (sin créditos). Los demás siguen."""
from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

NO_CAPTURE = "no tiene una captura por Datasphere CLI"
HOW_TO = "Publicá sus modelos desde «Publicar modelo» para generarlo."


@dataclass
class Provenance:
    files: dict[str, list[Path]] = field(default_factory=dict)         # cliente acreditado → archivos de su captura CLI
    blocked: dict[str, str] = field(default_factory=dict)              # cliente → motivo legible

    def lines(self) -> list[str]:
        out = []
        if self.files:
            out.append("[origen] Captura por Datasphere CLI: " + ", ".join(f"{c} ({len(f)} definiciones)" for c, f in sorted(self.files.items())) + ".")
        out += [f"[BLOQUEADO] {c}: {why}. Se conserva su Catálogo vigente; no se solicitó nada ni se consumieron créditos. {HOW_TO}"
                for c, why in sorted(self.blocked.items())]
        return out or [f"[BLOQUEADO] No hay capturas por Datasphere CLI. No se solicitó nada ni se consumieron créditos. {HOW_TO}"]


def _capture(pool: Path, client: str, manifests: list[Path], downloaded: dict) -> tuple[list[Path], str | None]:
    from tools.catalog import publication_txn as txn
    from tools.catalog.DSP_CLI_Export_Lineage import LineageExporter
    wanted: dict[str, set[str]] = {}
    for path in manifests:
        try:
            objects = json.loads(path.read_text(encoding="utf-8"))["objects"]
            for obj in objects:
                rel = f"{client}/{obj['object_type']}/{LineageExporter._safe_filename(obj['technical_name'])}.json"
                wanted.setdefault(rel, set()).update({str(obj["sha256"])} if obj.get("sha256") else ())
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return [], "su manifiesto de captura CLI no puede leerse"
    missing = [r for r in wanted if not (pool / r).is_file()]
    if missing:
        return [], f"su captura CLI está incompleta (faltan {len(missing)} de {len(wanted)} definiciones)"
    replaced = [r for r, shas in wanted.items() if (txn.sha256_text_file(pool / r) not in shas if shas else r in downloaded)]
    if replaced:
        return [], f"{len(replaced)} de las {len(wanted)} definiciones de su captura CLI fueron reemplazadas por otra fuente"
    return [pool / r for r in sorted(wanted)], None if wanted else NO_CAPTURE


def provenance(pool: Path, catalog_root: Path) -> Provenance:
    """Clasifica cada cliente del pool. Solo lectura."""
    from tools.catalog import generate_catalog as gc
    from webapp.services import catalog_remote
    pool, out = Path(pool), Provenance()
    runs = Path(catalog_root) / ".lineage_runs"
    downloaded = gc._load_download_manifest(pool).get("folder") or {}
    clients = {c for c, _d in catalog_remote._groups(pool)} | {p.name for p in (runs.iterdir() if runs.is_dir() else []) if p.is_dir()}
    for client in sorted(clients):
        manifests = sorted((runs / client).rglob("lineage-manifest.json"))
        files, why = _capture(pool, client, manifests, downloaded) if manifests else ([], NO_CAPTURE)
        if why:
            out.blocked[client] = why
        else:
            out.files[client] = files
    return out


def rebuild(pool: Path, catalog_root: Path, generate: Callable[[Path, set[str]], str]) -> str:
    """``generate(copia temporal, clientes)`` sobre la captura acreditada. Los clientes bloqueados conservan sus salidas y sus entradas del manifiesto."""
    from tools.catalog import generate_catalog as gc
    pool, catalog_root = Path(pool), Path(catalog_root)
    prov = provenance(pool, catalog_root)
    if not prov.files:
        return "\n".join(prov.lines())
    before = gc._load_catalog_manifest(catalog_root)
    stage = Path(tempfile.mkdtemp(prefix="catalog-cli-"))
    try:
        for files in prov.files.values():
            for src in files:
                target = stage / src.relative_to(pool)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
        text = generate(stage, set(prov.files))
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    after = gc._load_catalog_manifest(catalog_root)
    if before.get("generator_sha256") == after.get("generator_sha256"):           # el generador LOCAL olvida a los clientes que no ve: se reponen
        kept = {k: v for k, v in (before.get("flows") or {}).items() if k.split("/")[0] not in prov.files and k not in (after.get("flows") or {})}
        if kept:
            gc._save_catalog_manifest(catalog_root, {**after, "flows": {**(after.get("flows") or {}), **kept}})
    return "\n".join([*prov.lines(), text])
