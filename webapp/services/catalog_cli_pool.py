"""Procedencia del Catálogo de modelos: SOLO la captura por Datasphere CLI acreditada de cada cliente.

El pool (``.csn_cache``) lo comparten dos recorridos: la captura por CLI («Publicar modelo», que deja un manifiesto por modelo en
``.lineage_runs/<cliente>/…``) y las descargas de SharePoint (registradas en ``.download_manifest``). «Regenerar catálogo» trabaja sobre una copia temporal
que contiene únicamente los archivos acreditados: no descarga, no mezcla y no elimina nada del pool.

Un cliente está acreditado si TODOS los objetos de TODOS sus manifiestos de captura están en el pool y siguen siendo los capturados:
  * si el manifiesto guarda el ``sha256`` del objeto, el contenido debe coincidir con alguna captura;
  * si no lo guarda (manifiestos anteriores), el archivo no puede figurar como descargado de SharePoint.
Cualquier otra cosa bloquea a ESE cliente: se conserva su Catálogo vigente y no se solicita nada (sin créditos). Los demás siguen.

COBERTURA: acreditar la captura no alcanza para reemplazar el Catálogo. Toda definición que el Catálogo vigente muestra tiene que estar en la captura; si falta
alguna, el cliente también se bloquea y se informa cuáles. Se comparan NOMBRES técnicos, no cantidades de páginas. Una tabla delta trae su ``_Delta`` declarada
adentro (``@DataWarehouse.delta.deltaFromEntities``, la misma regla que usa el Assessment): es un artefacto derivado, no una definición faltante."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

NO_CAPTURE = "no tiene una captura por Datasphere CLI"
HOW_TO = "Publicá sus modelos desde «Publicar modelo» para generarlo."
_PAGE_NAME = re.compile(r"^  nombre: (.+)$", re.M)


@dataclass
class Coverage:
    missing: list[str] = field(default_factory=list)                   # definiciones del Catálogo vigente sin captura
    finals: list[str] = field(default_factory=list)                    # de esas, las que ninguna otra faltante consume: capturándolas se alcanza al resto
    derived: list[str] = field(default_factory=list)                   # ``_Delta`` declaradas dentro de una tabla capturada: no faltan
    dependent: list[str] = field(default_factory=list)                 # ``_Delta`` de una tabla que falta: llegan con ella
    models: int = 0                                                    # flujos vigentes con todas sus definiciones capturadas…
    models_total: int = 0                                              # …sobre el total

    def text(self) -> str:
        rest = [m for m in self.missing if m not in self.finals]
        return (f"la captura CLI no cubre {len(self.missing)} definiciones de su Catálogo vigente. Modelos vigentes con captura completa: {self.models} de {self.models_total}. "
                f"Falta capturar: {', '.join(self.finals)}." + (f" Esas definiciones usan además: {', '.join(rest)}." if rest else "")
                + (f" No se cuentan como faltantes {len(self.derived)} _Delta incluidas en el CSN de su tabla" if self.derived else "")
                + (f"{' ni' if self.derived else ' No se cuentan'} {len(self.dependent)} _Delta que llegan con su tabla" if self.dependent else "")
                + ("." if self.derived or self.dependent else "")).rstrip(".")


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


def _objects(client: str, path: Path) -> dict[str, set[str]]:
    from tools.catalog.DSP_CLI_Export_Lineage import LineageExporter
    out: dict[str, set[str]] = {}
    for obj in json.loads(path.read_text(encoding="utf-8"))["objects"]:
        rel = f"{client}/{obj['object_type']}/{LineageExporter._safe_filename(obj['technical_name'])}.json"
        out.setdefault(rel, set()).update({str(obj["sha256"])} if obj.get("sha256") else ())
    return out


def _capture(pool: Path, client: str, manifests: list[Path], downloaded: dict) -> tuple[list[Path], str | None, list[Path]]:
    """(captura completa del cliente, motivo si no está acreditada, archivos de los modelos que SÍ lo están por sí mismos)."""
    from tools.catalog import publication_txn as txn
    per_model, unreadable = [], False
    for path in manifests:
        try:
            per_model.append(_objects(client, path))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            unreadable = True
    wanted: dict[str, set[str]] = {}
    for objects in per_model:
        for rel, shas in objects.items():
            wanted.setdefault(rel, set()).update(shas)
    missing = {r for r in wanted if not (pool / r).is_file()}
    replaced = {r for r, shas in wanted.items() if r not in missing and (txn.sha256_text_file(pool / r) not in shas if shas else r in downloaded)}
    sound = [pool / r for r in sorted({r for objects in per_model if not (missing | replaced) & set(objects) for r in objects})]
    if unreadable:
        return [], "su manifiesto de captura CLI no puede leerse", sound
    if missing:
        return [], f"su captura CLI está incompleta (faltan {len(missing)} de {len(wanted)} definiciones)", sound
    if replaced:
        return [], f"{len(replaced)} de las {len(wanted)} definiciones de su captura CLI fueron reemplazadas por otra fuente", sound
    return sound, None if wanted else NO_CAPTURE, sound


def _definitions(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    defs = doc.get("definitions") if isinstance(doc, dict) else None
    return {k: v for k, v in defs.items() if isinstance(v, dict)} if isinstance(defs, dict) else {}


def _captured(files: list[Path]) -> tuple[set[str], set[str]]:
    """(nombres capturados, ``_Delta`` declaradas por una tabla capturada)."""
    names, derived = {p.stem for p in files}, set()
    for path in files:
        for name, body in _definitions(path).items():
            names.add(name)
            delta = body.get("@DataWarehouse.delta")
            origin = delta.get("deltaFromEntities") if isinstance(delta, dict) else None
            derived.update(str(d) for d in origin or () if isinstance(origin, list))
    return names, derived - names


def _page(data: bytes) -> str:
    m = _PAGE_NAME.search(data.decode("utf-8", errors="replace").replace("\r\n", "\n"))
    return m.group(1).strip().strip("'\"") if m else ""


def _flow_names(data: bytes) -> set[str]:
    import yaml
    parts = data.decode("utf-8", errors="replace").split("\n---", 1)
    try:
        auto = (yaml.safe_load(parts[0].lstrip("-")) or {}).get("auto") or {}
    except (yaml.YAMLError, AttributeError):
        return set()
    return {str(a) for a in auto.get("artefactos") or ()}


def _snapshot(client_dir: Path) -> dict[str, bytes]:
    return {p.relative_to(client_dir).as_posix(): p.read_bytes() for p in client_dir.rglob("*") if p.is_file()} if client_dir.is_dir() else {}


def _names_by_domain(snapshot: dict[str, bytes]) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """({dominio: nombres que muestra}, {dominio: artefactos de su flujo})."""
    shown: dict[str, set[str]] = {}
    flows: dict[str, set[str]] = {}
    for rel, data in snapshot.items():
        parts = rel.split("/")
        if len(parts) == 3 and parts[1] == "vistas" and rel.endswith(".md") and (name := _page(data)):
            shown.setdefault(parts[0], set()).add(name)
        elif len(parts) == 2 and parts[1].startswith("flujo_") and rel.endswith(".md"):
            flows[parts[0]] = _flow_names(data)
    return {d: shown.get(d, set()) | flows.get(d, set()) for d in {*shown, *flows}}, flows


def coverage(pool: Path, catalog_root: Path, client: str, files: list[Path], *, released: set[str] = frozenset()) -> Coverage:
    """¿La captura contiene todo lo que el Catálogo vigente del cliente muestra? ``released``: lo que su propio modelo dejó de usar al republicarse. Solo lectura."""
    names, derived = _captured(files)
    shown, flows = _names_by_domain(_snapshot(Path(catalog_root) / client))
    absent = set().union(*shown.values()) - names - released if shown else set()
    cov = Coverage(derived=sorted(absent & derived), models_total=len(flows), models=sum(not f - names - derived for f in flows.values()))
    absent -= derived
    bodies: dict[str, dict] = {}
    captured = set(files)
    for path in (Path(pool) / client).rglob("*.json") if absent else ():
        if path not in captured:
            bodies.update({k: v for k, v in _definitions(path).items() if k in absent})
    cov.dependent = sorted(d for d in absent if str(bodies.get(d, {}).get("@DataWarehouse.enclosingObject") or "") in absent - {d})
    cov.missing = sorted(absent - set(cov.dependent))
    used = {m for n in cov.missing for m in re.findall(r'"([^"\\]+)"', json.dumps(bodies.get(n, {}), ensure_ascii=False)) if m != n}
    cov.finals = [m for m in cov.missing if m not in used] or cov.missing
    return cov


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
        files, why, _sound = _capture(pool, client, manifests, downloaded) if manifests else ([], NO_CAPTURE, [])
        if not why and (cov := coverage(pool, Path(catalog_root), client, files)).missing:
            why = cov.text()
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
    text = _generate(pool, catalog_root, prov.files, generate)
    return "\n".join([*prov.lines(), text])


def _generate(pool: Path, catalog_root: Path, files: dict[str, list[Path]], generate: Callable[[Path, set[str]], str]) -> str:
    from tools.catalog import generate_catalog as gc
    before = gc._load_catalog_manifest(catalog_root)
    stage = Path(tempfile.mkdtemp(prefix="catalog-cli-"))
    try:
        for src in (f for group in files.values() for f in group):
            target = stage / src.relative_to(pool)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
        text = generate(stage, set(files))
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    after = gc._load_catalog_manifest(catalog_root)
    if before.get("generator_sha256") == after.get("generator_sha256"):           # el generador LOCAL olvida a los clientes que no ve: se reponen
        kept = {k: v for k, v in (before.get("flows") or {}).items() if k.split("/")[0] not in files and k not in (after.get("flows") or {})}
        if kept:
            gc._save_catalog_manifest(catalog_root, {**after, "flows": {**(after.get("flows") or {}), **kept}})
    return text
