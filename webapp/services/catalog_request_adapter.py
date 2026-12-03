"""Adaptador de ENTRADA del Catálogo hacia VanHaus (HCA-2A): construye un ``catalog-request/v1`` desde evidencia y contexto institucional EXPLÍCITOS.

Frontera: solo construcción y validación. Sin red (no importa el cliente HTTP; usa solo su verificación pura de forma), sin escrituras, sin poda, sin
persistencia, sin proyección institucional ni materialización (HCA-2B), sin hooks. Determinista: misma entrada ⇒ mismos bytes.

Correspondencia con el generador institucional (``tools/catalog/generate_catalog.py`` @ 77eab070, que VanHaus reproduce):
* Evidencia (HCA-D01): los MISMOS archivos que ``generate_all`` agrupa: ``*.json`` elegibles (``_eligible``: sin carpetas de
  ``CATALOG_IGNORED_DIRS`` — conexiones, seguridad, espacios, cds, apis, data products — ni raíces ``DP_*``; con ``(cliente, dominio)`` resoluble por
  ``_client_domain_for``) y ``*.txt`` elegibles de un grupo existente. Se reutilizan las primitivas del generador (``_catalog_dir_kind``,
  ``CATALOG_IGNORED_DIRS``, ``_client_domain_for``): no hay una segunda interpretación de relevancia. Bytes exactos, rutas relativas posix.
  Alcance: SOLO los clientes de ``only_clients`` (minimización por cliente: el motor agrupa por ``(cliente, dominio)`` sin dependencias entre clientes).
* ``governed_names``: ``<catalog>/.lineage_runs/<cliente>/**/lineage-manifest.json`` con ``replaces`` (semántica de ``_governed_names``, mismo orden ⇒
  misma precedencia entre homónimos). A diferencia del generador, un manifiesto ilegible o malformado NO se trata como ausencia: bloquea.
* ``previous_outputs``: los ``.md`` que el generador vuelve a ver en disco: ``<cliente>/<carpeta>/flujo_*.md`` y ``<cliente>/<carpeta>/vistas/*.md`` de
  los clientes en alcance (rutas relativas a la raíz del Catálogo). Solo identidades: el motor los recrea como marcadores vacíos.
* ``curation`` (HCA-D02): el bloque ``manual`` NO tiene incidencia metodológica (``evaluate_compliance`` no lo recibe; solo se fusiona en la salida).
  Política por defecto ``OMIT``: no se transfiere (``curation: null``); la preservación es LOCAL (HCA-2B). ``FULL`` existe solo para acreditación
  sintética y exige opt-in explícito: su uso con datos reales es una decisión pendiente.
* ``retired`` (HCA-D03): registros ``<catalog>/.retired/<entry_id>.json`` CON ``files_deleted`` (los únicos que el generador aplica,
  ``catalog_retirement.purged_retirements``). AM anclado (``terminal_am``) ⇒ ``models``. Sin AM ⇒ ``flows`` = la carpeta de ``files_deleted.dir`` /
  ``catalog_dir`` (``<cliente>/<carpeta>``, profundidad exacta), VERIFICADA con ``_entry_id_for(cliente, carpeta) == entry_id``. Cualquier
  resolución no acreditable (ausente, contradictoria, inconsistente) bloquea el request.
* ``reactivate`` / ``only_clients`` / ``client_ref``: explícitos y validados.
Errores: ``CatalogRequestError(code, reason)`` con códigos estables y SIN datos sensibles (ni rutas, ni nombres, ni contenido).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

CONTRACT = "catalog-request/v1"
ADAPTER_VERSION = "catalog-request-adapter/v1"

# Límites del servicio VanHaus (app/service/config.py @ 9f77764d: 16 MiB, 5000 archivos, 8 MiB por archivo)
MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_FILES = 5000
MAX_FILE_BYTES = 8 * 1024 * 1024

OMIT, FULL = "OMIT", "FULL"
LINEAGE_RUNS, RETIRED_DIR, MANIFEST_NAME = ".lineage_runs", ".retired", "lineage-manifest.json"
_CLIENT_REF = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Códigos de error (estables)
SCOPE_INVALID = "SCOPE_INVALID"
SCOPE_CLIENT_NOT_IN_POOL = "SCOPE_CLIENT_NOT_IN_POOL"
EVIDENCE_ROOT_INVALID = "EVIDENCE_ROOT_INVALID"
EVIDENCE_UNREADABLE = "EVIDENCE_UNREADABLE"
EVIDENCE_OUT_OF_SCOPE = "EVIDENCE_OUT_OF_SCOPE"
LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
GOVERNED_CONTEXT_UNREADABLE = "GOVERNED_CONTEXT_UNREADABLE"
GOVERNED_CONTEXT_INVALID = "GOVERNED_CONTEXT_INVALID"
PREVIOUS_OUTPUTS_UNREADABLE = "PREVIOUS_OUTPUTS_UNREADABLE"
CURATION_POLICY_INVALID = "CURATION_POLICY_INVALID"
CURATION_UNREADABLE = "CURATION_UNREADABLE"
CURATION_INVALID = "CURATION_INVALID"
RETIREMENT_UNREADABLE = "RETIREMENT_UNREADABLE"
RETIREMENT_RECORD_INVALID = "RETIREMENT_RECORD_INVALID"
RETIREMENT_IDENTITY_UNRESOLVED = "RETIREMENT_IDENTITY_UNRESOLVED"
RETIREMENT_IDENTITY_AMBIGUOUS = "RETIREMENT_IDENTITY_AMBIGUOUS"
RETIREMENT_IDENTITY_MISMATCH = "RETIREMENT_IDENTITY_MISMATCH"
REACTIVATE_INVALID = "REACTIVATE_INVALID"
CLIENT_REF_INVALID = "CLIENT_REF_INVALID"
REQUEST_OUT_OF_CONTRACT = "REQUEST_OUT_OF_CONTRACT"


class CatalogRequestError(Exception):
    """El request NO se construye. ``code``/``reason`` estables; nunca rutas, nombres de clientes u objetos, ni contenido."""

    def __init__(self, code: str, reason: str | None = None):
        super().__init__(f"{code}:{reason}" if reason else code)
        self.code, self.reason = code, reason


@dataclass(frozen=True)
class CatalogRequestBuild:
    body: bytes                                   # catalog-request/v1 serializado (determinista)
    digest: str                                   # sha256 del cuerpo
    counters: dict                                # archivos, bytes, exclusiones por motivo (sin nombres)
    context: dict                                 # resumen del contexto enviado (conteos y política, sin valores)
    diagnostics: list = field(default_factory=list)


# ─────────────────────────── utilidades ───────────────────────────
def _norm_client(name: str) -> str:
    """Clave de cliente del generador y del motor: ``strip`` + espacios→``_`` + ``casefold``."""
    return str(name or "").strip().replace(" ", "_").casefold()


def _visible(text: Any) -> bool:
    return isinstance(text, str) and bool(text) and all(0x20 <= ord(c) != 0x7F for c in text) and text == text.strip()


def _generator():
    from tools.catalog import generate_catalog as gc
    return gc


def _walk(root: Path) -> list[tuple[Path, tuple[str, ...]]]:
    """Archivos regulares bajo ``root`` (sin seguir enlaces). Un enlace simbólico es evidencia fuera de alcance: bloquea."""
    out = []
    try:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            base = Path(dirpath)
            for d in list(dirnames):
                if (base / d).is_symlink():
                    raise CatalogRequestError(EVIDENCE_OUT_OF_SCOPE, "SYMLINK")
            for f in filenames:
                p = base / f
                st = p.lstat()
                if stat.S_ISLNK(st.st_mode):
                    raise CatalogRequestError(EVIDENCE_OUT_OF_SCOPE, "SYMLINK")
                if stat.S_ISREG(st.st_mode):
                    out.append((p, p.relative_to(root).parts))
    except CatalogRequestError:
        raise
    except OSError:
        raise CatalogRequestError(EVIDENCE_UNREADABLE, "LISTING") from None
    return sorted(out, key=lambda x: x[1])


def _b64_len(n: int) -> int:
    return 4 * ((n + 2) // 3)


# ─────────────────────────── evidencia (HCA-D01) ───────────────────────────
def select_evidence(pool_root: Path, scope: frozenset[str]) -> tuple[list[tuple[str, Path]], dict]:
    """[(ruta relativa posix, archivo)] de los clientes en alcance, con la MISMA elegibilidad y agrupación que ``generate_all``; y conteos de exclusión."""
    gc = _generator()
    pool_root = Path(pool_root)
    if not pool_root.is_dir():
        raise CatalogRequestError(EVIDENCE_ROOT_INVALID)

    def eligible(parts: tuple[str, ...]) -> bool:          # = generate_all._eligible (gc:1876-1878)
        return (not any(gc._catalog_dir_kind(part) in gc.CATALOG_IGNORED_DIRS for part in parts[:-1])
                and not (parts and parts[0].upper().startswith("DP_")))

    excluded = {"ignored_dir": 0, "no_client_domain": 0, "other_extension": 0, "txt_without_group": 0}
    groups: dict[tuple[str, str], dict[str, list]] = {}
    files: list[tuple[Path, tuple[str, ...]]] = []
    try:                                                       # SOLO se recorren las carpetas de los clientes en alcance
        tops = sorted(pool_root.iterdir(), key=lambda q: q.name)
    except OSError:
        raise CatalogRequestError(EVIDENCE_UNREADABLE, "LISTING") from None
    for top in tops:
        if top.name.replace(" ", "_") not in scope:
            continue
        if top.is_symlink():
            raise CatalogRequestError(EVIDENCE_OUT_OF_SCOPE, "SYMLINK")
        if top.is_dir():
            files += [(p, (top.name, *parts)) for p, parts in _walk(top)]
    files.sort(key=lambda x: x[1])
    for p, parts in files:
        suffix = p.suffix
        if suffix not in (".json", ".txt"):
            excluded["other_extension"] += 1
            continue
        if not eligible(parts):
            excluded["ignored_dir"] += 1
            continue
        cd = gc._client_domain_for(parts)
        if cd is None:
            excluded["no_client_domain"] += 1
            continue
        groups.setdefault(cd, {"jsons": [], "txts": []})["jsons" if suffix == ".json" else "txts"].append((parts, p))
    selected = []
    for cd, g in groups.items():
        if not g["jsons"]:                                     # un .txt solo entra si su grupo tiene .json (gc:1888-1894)
            excluded["txt_without_group"] += len(g["txts"])
            continue
        selected += g["jsons"] + g["txts"]
    present = {cd[0].replace(" ", "_") for cd, g in groups.items() if g["jsons"]}
    missing = scope - present
    if missing:
        raise CatalogRequestError(SCOPE_CLIENT_NOT_IN_POOL, f"{len(missing)}")
    selected.sort(key=lambda x: x[0])
    return [(PurePosixPath(*parts).as_posix(), p) for parts, p in selected], excluded


# ─────────────────────────── contexto gobernado ───────────────────────────
def governed_names(catalog_root: Path, client_dir: str) -> dict[str, list[str]]:
    """``{nombre: [tipo, sha256]}`` de los manifiestos del cliente con ``replaces`` (semántica y orden de ``gc._governed_names``). Ausencia del
    directorio = ausencia LEGÍTIMA (``{}``). Ilegible o malformado = ``GOVERNED_CONTEXT_*`` (nunca ausencia silenciosa)."""
    runs = Path(catalog_root) / LINEAGE_RUNS / client_dir
    names: dict[str, list[str]] = {}
    if not runs.exists():
        return names
    try:
        manifests = sorted(runs.rglob(MANIFEST_NAME))
    except OSError:
        raise CatalogRequestError(GOVERNED_CONTEXT_UNREADABLE, "LISTING") from None
    for mp in manifests:
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
        except OSError:
            raise CatalogRequestError(GOVERNED_CONTEXT_UNREADABLE, "MANIFEST") from None
        except ValueError:
            raise CatalogRequestError(GOVERNED_CONTEXT_INVALID, "MANIFEST_NOT_JSON") from None
        if not isinstance(data, dict):
            raise CatalogRequestError(GOVERNED_CONTEXT_INVALID, "MANIFEST_NOT_OBJECT")
        if not isinstance(data.get("replaces"), dict):
            continue                                            # sin reemplazo confirmado: no gobierna (misma regla que el generador)
        objects = data.get("objects") or []
        if not isinstance(objects, list):
            raise CatalogRequestError(GOVERNED_CONTEXT_INVALID, "OBJECTS_NOT_LIST")
        for o in objects:
            if not (isinstance(o, dict) and all(isinstance(o.get(k), str) and o.get(k) for k in ("technical_name", "object_type", "sha256"))):
                raise CatalogRequestError(GOVERNED_CONTEXT_INVALID, "OBJECT_ENTRY")
            names[o["technical_name"]] = [o["object_type"], o["sha256"]]   # orden de manifiestos = precedencia del generador
    return names


# ─────────────────────────── previous outputs y curaduría ───────────────────────────
_FM = re.compile(r"^---\n(.*?)\n---", re.S)


def previous_outputs(catalog_root: Path, client_dir: str) -> list[str]:
    """``<cliente>/<carpeta>/flujo_*.md`` y ``<cliente>/<carpeta>/vistas/*.md`` existentes (lo que el generador vuelve a ver en disco)."""
    base = Path(catalog_root) / client_dir
    if not base.exists():
        return []
    out = []
    try:
        for folder in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if folder.is_symlink():
                raise CatalogRequestError(EVIDENCE_OUT_OF_SCOPE, "SYMLINK")
            out += [f"{client_dir}/{folder.name}/{p.name}" for p in sorted(folder.glob("flujo_*.md")) if p.is_file() and not p.is_symlink()]
            vistas = folder / "vistas"
            if vistas.is_dir() and not vistas.is_symlink():
                out += [f"{client_dir}/{folder.name}/vistas/{p.name}" for p in sorted(vistas.glob("*.md")) if p.is_file() and not p.is_symlink()]
    except CatalogRequestError:
        raise
    except OSError:
        raise CatalogRequestError(PREVIOUS_OUTPUTS_UNREADABLE) from None
    return out


def read_manual(path: Path) -> dict:
    """Bloque ``manual`` del front-matter (misma extracción que ``gc._read_manual``), pero ESTRICTO: ilegible ⇒ ``CURATION_UNREADABLE``;
    front-matter ausente, YAML inválido o ``manual`` no mapeo/no JSON ⇒ ``CURATION_INVALID`` (el generador lo trataría en silencio como vacío)."""
    import yaml
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise CatalogRequestError(CURATION_UNREADABLE) from None
    m = _FM.match(text)
    if not m:
        raise CatalogRequestError(CURATION_INVALID, "NO_FRONT_MATTER")
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except Exception:  # noqa: BLE001
        raise CatalogRequestError(CURATION_INVALID, "YAML") from None
    manual = fm.get("manual") if isinstance(fm, dict) else None
    if manual is None:
        return {}
    if not isinstance(manual, dict):
        raise CatalogRequestError(CURATION_INVALID, "MANUAL_NOT_MAPPING")
    try:
        return json.loads(json.dumps(manual, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError):
        raise CatalogRequestError(CURATION_INVALID, "MANUAL_NOT_JSON") from None


# ─────────────────────────── retiro (HCA-D03) ───────────────────────────
def _folder_of(value: Any, client_dir: str) -> str | None:
    """Carpeta de ``"<cliente>/<carpeta>"`` (profundidad exacta, cliente coincidente). Otro valor ⇒ None (no acreditable)."""
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    parts = PurePosixPath(value).parts
    if len(parts) != 2 or any(p in (".", "..") for p in parts) or _norm_client(parts[0]) != _norm_client(client_dir):
        return None
    return parts[1]


def retired_context(catalog_root: Path, scope: frozenset[str]) -> tuple[dict[str, dict[str, list[str]]], dict]:
    """``{client_dir: {"models": [...], "flows": [...]}}`` de los retiros CON borrado de archivos de los clientes en alcance, y conteos.
    Sin directorio ``.retired`` = ausencia LEGÍTIMA. Todo registro que el generador aplicaría y no pueda traducirse con evidencia bloquea."""
    from tools.catalog.catalog_retirement import _entry_id_for
    base = Path(catalog_root) / RETIRED_DIR
    counts = {"records": 0, "applied_models": 0, "applied_flows": 0, "logical_only": 0, "out_of_scope": 0}
    if not base.exists():
        return {}, counts
    try:
        files = sorted(base.glob("*.json"))
    except OSError:
        raise CatalogRequestError(RETIREMENT_UNREADABLE) from None
    by_key = {_norm_client(c): c for c in scope}
    acc: dict[str, dict[str, set]] = {}
    for p in files:
        counts["records"] += 1
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except OSError:
            raise CatalogRequestError(RETIREMENT_UNREADABLE) from None
        except ValueError:
            raise CatalogRequestError(RETIREMENT_RECORD_INVALID, "NOT_JSON") from None
        if not isinstance(rec, dict) or rec.get("entry_id") != p.stem:
            raise CatalogRequestError(RETIREMENT_RECORD_INVALID, "ENTRY_ID")
        if not rec.get("files_deleted"):
            counts["logical_only"] += 1                         # retiro lógico: el generador no lo aplica (solo oculta el tile)
            continue
        client = by_key.get(_norm_client(rec.get("cliente") or ""))
        if client is None:
            counts["out_of_scope"] += 1
            continue
        spec = acc.setdefault(client, {"models": set(), "flows": set()})
        am = rec.get("terminal_am")
        if am:
            if not _visible(am):
                raise CatalogRequestError(RETIREMENT_RECORD_INVALID, "TERMINAL_AM")
            spec["models"].add(am)                              # identidad por modelo anclado (el entry_id no se usa)
            counts["applied_models"] += 1
            continue
        fd = rec.get("files_deleted")
        candidates = [v for v in ((fd.get("dir") if isinstance(fd, dict) else None), rec.get("catalog_dir")) if v is not None]
        folders = {_folder_of(v, client) for v in candidates}
        if not candidates:
            raise CatalogRequestError(RETIREMENT_IDENTITY_UNRESOLVED, "NO_FOLDER")
        if None in folders:
            raise CatalogRequestError(RETIREMENT_IDENTITY_UNRESOLVED, "FOLDER_FORMAT")
        if len(folders) != 1:
            raise CatalogRequestError(RETIREMENT_IDENTITY_AMBIGUOUS, "FOLDER_CONFLICT")
        (folder,) = folders
        if _entry_id_for(client, folder) != rec["entry_id"]:
            raise CatalogRequestError(RETIREMENT_IDENTITY_MISMATCH, "ENTRY_ID_SLUG")
        spec["flows"].add(folder)
        counts["applied_flows"] += 1
    return {c: {"models": sorted(s["models"]), "flows": sorted(s["flows"])} for c, s in sorted(acc.items())}, counts


# ─────────────────────────── construcción ───────────────────────────
def build_catalog_request(*, pool_root: Path, catalog_root: Path, only_clients: list[str] | tuple[str, ...], reactivate: list[str] | tuple[str, ...] = (),
                          client_ref: str | None = None, curation_policy: str = OMIT, allow_full_curation: bool = False,
                          max_body_bytes: int | None = MAX_BODY_BYTES, max_files: int | None = MAX_FILES,
                          max_file_bytes: int | None = MAX_FILE_BYTES) -> CatalogRequestBuild:
    """``catalog-request/v1`` determinista para los clientes de ``only_clients`` (claves ``client_dir`` del generador). Solo lectura; sin red.
    ``curation_policy``: ``OMIT`` (por defecto, sin transferencia de curaduría) o ``FULL`` (requiere ``allow_full_curation=True``; uso sintético).
    Límites: el camino REMOTE pasa los ANUNCIADOS por el servicio (CIS-01); ``None`` = no anunciado (sin pre-chequeo local de ese límite)."""
    clients = tuple(only_clients or ())
    if not clients or any(not _visible(c) or "/" in c or "\\" in c or c.startswith(".") for c in clients) or len(set(clients)) != len(clients):
        raise CatalogRequestError(SCOPE_INVALID)
    if any(c != c.replace(" ", "_") for c in clients):
        raise CatalogRequestError(SCOPE_INVALID, "CLIENT_DIR_FORM")
    scope = frozenset(clients)
    react = tuple(reactivate or ())
    if any(not _visible(r) for r in react):
        raise CatalogRequestError(REACTIVATE_INVALID)
    if client_ref is not None and not (isinstance(client_ref, str) and _CLIENT_REF.match(client_ref)):
        raise CatalogRequestError(CLIENT_REF_INVALID)
    if curation_policy not in (OMIT, FULL) or (curation_policy == FULL and not allow_full_curation):
        raise CatalogRequestError(CURATION_POLICY_INVALID)

    # evidencia: pre-chequeo por stat ANTES de leer
    selected, excluded = select_evidence(Path(pool_root), scope)
    if max_files is not None and len(selected) > max_files:
        raise CatalogRequestError(LIMIT_EXCEEDED, "TOO_MANY_FILES")
    try:
        sizes = [p.stat().st_size for _rel, p in selected]
    except OSError:
        raise CatalogRequestError(EVIDENCE_UNREADABLE, "STAT") from None
    if max_file_bytes is not None and any(s > max_file_bytes for s in sizes):
        raise CatalogRequestError(LIMIT_EXCEEDED, "FILE_TOO_LARGE")
    if max_body_bytes is not None and sum(_b64_len(s) for s in sizes) > max_body_bytes:
        raise CatalogRequestError(LIMIT_EXCEEDED, "BODY_TOO_LARGE_ESTIMATED")

    # contexto
    catalog_root = Path(catalog_root)
    governed = {c: n for c in sorted(scope) if (n := governed_names(catalog_root, c))}
    outputs = [o for c in sorted(scope) for o in previous_outputs(catalog_root, c)]
    curation = None
    if curation_policy == FULL:
        curation = {}
        for rel in outputs:
            manual = read_manual(catalog_root.joinpath(*PurePosixPath(rel).parts))
            if manual:
                curation[rel] = manual
    retired, rcounts = retired_context(catalog_root, scope)

    files, file_bytes = [], 0
    for rel, p in selected:
        try:
            raw = p.read_bytes()                                 # bytes EXACTOS: nunca se normalizan
        except OSError:
            raise CatalogRequestError(EVIDENCE_UNREADABLE, "READ") from None
        if max_file_bytes is not None and len(raw) > max_file_bytes:
            raise CatalogRequestError(LIMIT_EXCEEDED, "FILE_TOO_LARGE")
        files.append({"path": rel, "content_b64": base64.b64encode(raw).decode("ascii")})
        file_bytes += len(raw)
    context = {"governed_names": governed or None, "curation": curation, "previous_outputs": outputs, "retired": retired or None,
               "reactivate": sorted(set(react)), "only_clients": sorted(scope)}
    doc: dict[str, Any] = {"contract": CONTRACT, "pool": {"files": files}, "context": context}
    if client_ref is not None:
        doc["client_ref"] = client_ref
    body = json.dumps(doc, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    if max_body_bytes is not None and len(body) > max_body_bytes:
        raise CatalogRequestError(LIMIT_EXCEEDED, "BODY_TOO_LARGE")
    from webapp.services import vanhaus_client as vh                # SOLO su verificación pura de forma (sin red)
    try:
        vh.check_catalog_request(json.loads(body))
    except vh.VanHausError as exc:
        raise CatalogRequestError(REQUEST_OUT_OF_CONTRACT, exc.reason) from None
    diagnostics = []
    if curation_policy == OMIT and outputs:
        diagnostics.append({"code": "CURATION_WITHHELD", "outputs": len(outputs)})
    return CatalogRequestBuild(
        body=body, digest=hashlib.sha256(body).hexdigest(),
        counters={"files": len(files), "file_bytes": file_bytes, "body_bytes": len(body), "excluded": excluded},
        context={"adapter_version": ADAPTER_VERSION, "clients": len(scope), "governed_names": sum(len(v) for v in governed.values()),
                 "previous_outputs": len(outputs), "curation_policy": curation_policy, "curated_outputs": len(curation or {}),
                 "retired": rcounts, "reactivate": len(set(react))},
        diagnostics=diagnostics)
