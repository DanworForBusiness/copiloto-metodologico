"""
assessment_service.py — integración DELGADA Catálogo ↔ Assessment de modelado.

Responsabilidades (y solo esas):

  * resolver una ``CatalogEntry`` → su Modelo Analítico (AM) terminal, con el
    grafo de artefactos del pool CSN (NO por nombre de directorio, ni por
    similitud/patrón de nombres: ver ``resolve_entry``);
  * calcular/leer la llave de vigencia y exponer el ESTADO;
  * invocar la API Python EXISTENTE del paquete ``modeling_assessment``
    (``shadow.assess``) SOLO en la generación explícita (``generate``, POST);
  * validar el perfil canónico y cachearlo (memoria + disco operativo);
  * exportar JSON canónico y Markdown (``render_markdown``) del MISMO perfil;
  * single-flight por (cliente, AM) y sobre de falla estable.

NO razona sobre el modelo, NO reinterpreta hechos, NO formatea el informe (eso es
``assessment_presenter`` + la plantilla Jinja), NO hace shell-out.

CONTRATO DE LECTURA: ``status_for_entry`` / ``statuses_for_entries`` JAMÁS
ejecutan el motor ni escriben la caché. Solo leen el pool (huella de tamaños y
mtimes, más un hash de contenido memoizado por huella) y la caché. Un miss de
caché es ``NOT_YET_ASSESSED``.

ALMACÉN DURABLE — sobre separado del esquema canónico (``assessment-cache/v1``): el documento del assessment NO se toca para el UI.
El assessment GOBERNADO del Catálogo (lo que produce ``generate``: Publicar → Assessment y "Generar informe", MISMA función) se
persiste bajo ``config.governed_assessments_dir()`` (``governed-assessments/v1/<cliente>/<AM>__<tag>.json``), directorio registrado en
``PERSIST_PATHS``: ``core.remote_store`` lo restaura al arrancar y lo sube (write-through ``push_path`` + ``mirror_up``), sin cliente
Spaces propio. Sobrevive a reinicio y deploy; la vigencia se sigue evaluando contra la firma del pool y las versiones (jamás se asume
CURRENT). El Assessment AD-HOC NO pasa por acá: sigue efímero con TTL en ``ASSESSMENT_CACHE_DIR/adhoc`` (nunca espejado a Spaces).

VIGENCIA (V1): ``input_pool_signature`` + bloque COMPLETO de ``versions``. La
firma del pool es de TODO el cliente: si cambia cualquier modelo del cliente, todos
sus AM pasan a STALE (falso STALE posible, JAMÁS falso CURRENT). No hay huella por
AM todavía — limitación conocida de V1.

SINGLE-FLIGHT: ``threading`` en proceso (el Procfile corre UN proceso uvicorn).
Con varios procesos/instancias cada uno tendría su propia caché y su propio lock.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import config
from core import publication_gate, remote_store
from tools.catalog.modeling_assessment import connection_catalog as ma_connections
from tools.catalog.modeling_assessment import dependency_signature as ma_dependencies
from tools.catalog.modeling_assessment import paths as ma_paths
from tools.catalog.modeling_assessment import profile as ma_profile
from tools.catalog.modeling_assessment import shadow as ma_shadow
# Regla de VIGENCIA (pura) compartida con la simulación de reassessment: estos nombres siguen siendo parte de la API de este módulo.
from tools.catalog.assessment_currentness import (  # noqa: F401
    CLOSURE_EQUAL, CURRENT, DEP_AFFECTED, DEP_INDEPENDENT, DEP_UNCERTAIN, EVIDENCE_MIGRATIONS, STALE, STALE_INPUT_CHANGED, STALE_REASONS,
    STALE_VERSION_AND_INPUT, STALE_VERSION_ONLY, TARGETED_CLOSURE_EXPANSION, Currentness, MigrationTarget, classify_currentness,
    dependency_verdict_from, resolve_currentness, targeted_migration, version_diff,
)
from tools.catalog.modeling_assessment.render_md import render_markdown
from tools.catalog.modeling_assessment.scope import AssessmentUniverse, UnknownTerminalAmError
from tools.catalog.methodological_judgment import CURRENT_RULESET_VERSION, JUDGMENT_SCHEMA_VERSION, evaluate_judgment
from tools.catalog.methodological_judgment.contract import signature as _judgment_signature
from tools.catalog import leaf_materialization_evidence as _lme

log = logging.getLogger("danwor.assessment")

ENVELOPE_VERSION = "assessment-cache/v1"

# ── estados (contrato de producto) ──────────────────────────────────────────
NOT_YET_ASSESSED = "NOT_YET_ASSESSED"
NOT_APPLICABLE = "NOT_APPLICABLE"
FAILED = "FAILED"
INCOMPATIBLE_SCHEMA = "INCOMPATIBLE_SCHEMA"
STATES = (CURRENT, STALE, NOT_YET_ASSESSED, NOT_APPLICABLE, FAILED, INCOMPATIBLE_SCHEMA)
VIEWABLE_STATES = (CURRENT, STALE)


# ── códigos de falla estables → mensaje de cara al usuario (español, sin traza) ──
ERROR_MESSAGES = {
    "POOL_UNAVAILABLE": ("No hay datos de entrada disponibles para evaluar este modelo. "
                         "Regenerá el catálogo (o esperá a que termine la restauración) y reintentá."),
    "POOL_AMBIGUOUS_DOMAIN": "El cliente tiene más de un conjunto de artefactos y no se pudo elegir uno.",
    "POOL_LOAD_ERROR": "No se pudo cargar el conjunto de artefactos del cliente.",
    "AM_NOT_TERMINAL": "El modelo ya no figura como modelo analítico terminal del cliente.",
    "GENERATION_ERROR": "No se pudo generar el assessment. Reintentá; si persiste, avisá al equipo.",
    "INVALID_PROFILE": "El assessment generado no superó la validación del esquema.",
}
NA_REASONS = {
    "NO_TERMINAL_AM": "Este flujo no contiene un modelo analítico terminal que evaluar.",
    "MULTIPLE_TERMINAL_AMS": ("Este flujo contiene más de un modelo analítico terminal; "
                              "el assessment se emite por modelo y no se elige uno por inferencia."),
}
INCOMPATIBLE_MESSAGE = "El informe guardado tiene una versión de esquema que esta aplicación no reconoce."


# ═══════════════════════════ modelo de datos ═══════════════════════════
@dataclass(frozen=True)
class AssessmentStatus:
    state: str
    entry_id: str
    client: str
    terminal_am: str | None
    reason: str | None = None            # español; NOT_APPLICABLE / FAILED / INCOMPATIBLE_SCHEMA
    error_code: str | None = None
    generated_at: str | None = None
    profile: dict | None = None          # perfil canónico validado (CURRENT / STALE / FAILED con último perfil previo)
    judgment: dict | None = field(default=None, compare=False)   # Juicio metodológico DERIVADO y PERSISTIDO del perfil (nunca recalculado por la UI)
    business_classification: dict | None = field(default=None, compare=False)   # Clasificación de NEGOCIO v2 PERSISTIDA (línea de negocio + dominio; hermana del Juicio)
    domain_classification: dict | None = field(default=None, compare=False)   # Clasificación de dominio PERSISTIDA (hermana del Juicio; sugerencia, jamás insumo de calidad)
    review_evidence: dict | None = field(default=None, compare=False)   # Iteración II: sidecar review-evidence/v1 (huella de revisiones, hermano del perfil; proyecta resoluciones sin tocar el perfil ni el Juicio)
    previous_profile_retained: bool = False
    durable: str | None = field(default=None, compare=False)   # solo tras ``generate``: "remote" | "local" | "memory" (ver ``_store_envelope``)
    stale_reason: str | None = field(default=None, compare=False)       # solo STALE: VERSION_ONLY | INPUT_CHANGED | VERSION_AND_INPUT
    stale_targeted: str | None = field(default=None, compare=False)     # solo STALE VERSION_ONLY: nombre de la migracion de evidencia que lo cubre (None = no cubierto)
    stale_version_diff: tuple = field(default=(), compare=False)        # solo STALE: claves de ``versions`` que difieren
    pending_migration: str | None = field(default=None, compare=False)  # solo CURRENT por compatibilidad de transicion: migracion de evidencia pendiente (sigue siendo CURRENT)
    pool_drift: bool = field(default=False, compare=False)             # CURRENT porque las DEPENDENCIAS del AM no cambiaron aunque la firma del pool completo sí (independencia demostrada)
    stale_dependency: str | None = field(default=None, compare=False)  # solo STALE por entrada: AFFECTED (cambió algo que el AM lee) | UNCERTAIN (no se puede afirmar independencia)

    @property
    def viewable(self) -> bool:
        return self.profile is not None and self.state in (CURRENT, STALE, FAILED)

    @property
    def can_generate(self) -> bool:
        return self.state in (NOT_YET_ASSESSED, STALE, FAILED, INCOMPATIBLE_SCHEMA)

    @property
    def summary(self) -> dict | None:
        return headline_summary(self.profile) if self.profile is not None and self.state in (CURRENT, STALE) else None


def headline_summary(profile: dict | None) -> dict | None:
    """Datos MÍNIMOS de la cabecera del flujo, leídos del JSON canónico (sin reinterpretar nada)."""
    if not profile or profile.get("assessment_state") != "ASSESSED":
        return None
    s = profile["summary"]
    review = profile["review_required"]
    obs = profile["observations"]
    return {
        "strict": s["coverage"]["strict"],
        "confidence": s["confidence"]["level"],
        "review_occurrences": sum(g["occurrence_count"] for g in review),
        "review_groups": len(review),
        "observation_occurrences": sum(g["occurrence_count"] for g in obs),
        "observation_groups": len(obs),
    }


@dataclass(frozen=True)
class Resolution:
    """Entrada de Catálogo → AM terminal. ``kind``: OK | NO_TERMINAL_AM | MULTIPLE_TERMINAL_AMS |
    POOL_UNAVAILABLE | POOL_AMBIGUOUS_DOMAIN | POOL_LOAD_ERROR."""
    kind: str
    client: str
    terminal_am: str | None = None
    client_dir: str | None = None
    domain_dir: str | None = None
    pool_signature: str | None = None
    pool_root: Path | None = field(default=None, compare=False)


# ═══════════════════════════ pool CSN ═══════════════════════════
def catalog_dir() -> Path:
    return Path(os.getenv("DANWOR_CATALOG_DIR", "").strip() or str(config.BASE_DIR / "catalog_local"))


def pool_root() -> Path | None:
    """Raíz del pool de crudos que LEYÓ el generador del catálogo (``admin_tools.run_catalog_generation``):
    ``DANWOR_CATALOG_CSN_CACHE`` o ``<catalog_local>/.csn_cache`` (deploy con SharePoint); si no existe o está
    vacío, el stand-in local ``DANWOR_CATALOG_INBOUND_DIR`` / ``catalog_inbound`` (desarrollo). None si no hay ninguno.
    Solo se LEE; jamás se copia ni se escribe nada ahí."""
    publication_gate.check(catalog_dir(), wait=0 if _NAVIGATION_READS.get() else None)   # P1: mientras una publicación se activa/recupera nadie lee el pool (el hilo dueño sí)
    return _pool_root_path()


_NAVIGATION_READS: contextvars.ContextVar[bool] = contextvars.ContextVar("assessment_navigation_reads", default=False)


@contextlib.contextmanager
def navigation_reads():
    """HCA-4/6D C1: lecturas de NAVEGACIÓN (páginas del Catálogo). Con una publicación activándose la lectura del pool se NIEGA AL INSTANTE (``wait=0``)
    en lugar de esperar la compuerta: la guarda se conserva (no se lee el pool) y la vista degrada como ya lo hacía, sin retener al usuario 15 s por
    cada lectura. Fuera de una activación no cambia nada."""
    tok = _NAVIGATION_READS.set(True)
    try:
        yield
    finally:
        _NAVIGATION_READS.reset(tok)


def _pool_root_path() -> Path | None:
    """HCA-4/6D C1: la MISMA resolución de ``pool_root`` SIN la compuerta de lectores. Solo para comparar RUTAS (``cache_dir``: dónde NO escribir la
    caché ad hoc); no lee contenido del pool. Toda lectura real del pool sigue pasando por ``pool_root`` (compuerta P1)."""
    cache = Path(os.getenv("DANWOR_CATALOG_CSN_CACHE", "").strip() or str(catalog_dir() / ".csn_cache"))
    inbound = Path(os.getenv("DANWOR_CATALOG_INBOUND_DIR", "").strip() or str(config.BASE_DIR / "catalog_inbound"))
    for cand in (cache, inbound):
        try:
            if cand.is_dir() and any(cand.iterdir()):
                return cand
        except OSError:
            continue
    return None


@dataclass
class _PoolIndex:
    fingerprint: tuple
    signature: str | None
    terminal_ams: tuple[str, ...]
    error: str | None


_index_lock = threading.RLock()
_index_memo: dict[tuple, _PoolIndex] = {}


def invalidate_pool_index() -> None:
    """Olvida las huellas del pool (se llama junto con ``_invalidate_catalog_cache``). La vigencia se
    recalcula en el próximo acceso; la huella de tamaños/mtimes ya detecta cambios sin esta llamada."""
    with _index_lock:
        _index_memo.clear()
        _dependency_memo.clear()


# ── firma de DEPENDENCIAS (granularidad de la vigencia) ──
# La vigencia compara la firma del pool COMPLETO del cliente; publicar un modelo dejaba STALE a todos los demás. La firma de dependencias (ver ``dependency_signature``)
# cubre solo lo que el assessment de UN AM puede leer. Es un dato de vigencia APARTE: no entra al perfil, a su firma ni a ninguna regla metodológica.
_dependency_memo: dict[tuple, dict[str, str | None]] = {}
_DEPENDENCY_MEMO_MAX = 64


def dependency_signatures_for(res: "Resolution") -> dict[str, str | None]:
    """``{AM terminal: firma de dependencias | None}`` del grupo de pool de ``res`` (memoizado por firma del pool). Vacío si no se puede calcular: el llamador lo trata como INCIERTO."""
    if res.pool_root is None or not res.client_dir or not res.pool_signature:
        return {}
    key = (str(res.pool_root), res.client_dir, res.domain_dir, res.pool_signature)
    with _index_lock:
        cached = _dependency_memo.get(key)
    if cached is not None:
        return cached
    try:
        _k, group = ma_shadow.select_pool(res.pool_root, res.client_dir, res.domain_dir)
        entities, universe, _shadows = ma_shadow.semantic_universe(ma_shadow.load_pool(group, _governed_for(res.pool_root, res.client_dir)), group)
        sigs = ma_dependencies.dependency_signatures(res.pool_root, group, entities, universe)
    except Exception:                                   # noqa: BLE001 — incierto, jamás un fallo de lectura
        log.warning("assessment: no se pudo calcular la firma de dependencias de %s/%s", res.client_dir, res.domain_dir, exc_info=True)
        sigs = {}
    with _index_lock:
        if len(_dependency_memo) >= _DEPENDENCY_MEMO_MAX:
            _dependency_memo.clear()
        _dependency_memo[key] = sigs
    return sigs


def closure_signature(res: "Resolution") -> str | None:
    """Firma de dependencias del AM terminal de ``res`` contra el pool ACTUAL, o None (incierto)."""
    return dependency_signatures_for(res).get(res.terminal_am) if res.terminal_am else None




def dependency_verdict(env: dict | None, res: "Resolution") -> str:
    """¿Cambió algo de lo que el assessment guardado puede haber leído? ``INDEPENDENT`` = las firmas de dependencias (guardada y actual) existen, son de la MISMA regla y coinciden;
    ``AFFECTED`` = existen y difieren; ``UNCERTAIN`` = falta alguna (sobre previo a esta firma, regla distinta o dependencias no calculables): no se afirma independencia."""
    stored = (env or {}).get("input_closure_signature")
    if not stored or (env or {}).get("dependency_rule_version") != ma_dependencies.DEPENDENCY_RULE_VERSION:
        return DEP_UNCERTAIN                                                   # sin firma guardada no se calcula la actual (mismo costo que antes)
    return dependency_verdict_from(stored, (env or {}).get("dependency_rule_version"), ma_dependencies.DEPENDENCY_RULE_VERSION, closure_signature(res))


def _governed_for(root: Path | None, client_dir: str) -> dict:
    """Autoridad del reemplazo de Space confirmado para el pool del CATÁLOGO (mismo contrato que su generador). Otro pool (p. ej. el temporal de un
    Assessment ad hoc) no la usa: sus archivos no son los que acreditan los manifiestos del Catálogo."""
    try:
        cache = Path(os.getenv("DANWOR_CATALOG_CSN_CACHE", "").strip() or str(catalog_dir() / ".csn_cache"))
        if root is None or Path(root).resolve() != cache.resolve():
            return {}
        return ma_shadow.governed_names(catalog_dir(), client_dir)
    except Exception:                                   # noqa: BLE001 — sin manifiestos legibles no hay autoridad: carga de siempre
        return {}


def _stat_fingerprint(files: Iterable[Path]) -> tuple:
    out = []
    for p in files:
        st = p.stat()
        out.append((str(p), st.st_size, st.st_mtime_ns))
    return tuple(sorted(out))


def _index_for(root: Path, key: tuple[str, str], group: dict) -> _PoolIndex:
    files = [*group["jsons"], *group["txts"]]
    governed = _governed_for(root, key[0])
    fp = (_stat_fingerprint(files), tuple(sorted(governed.items())))
    memo_key = (str(root), key)
    with _index_lock:
        cached = _index_memo.get(memo_key)
        if cached is not None and cached.fingerprint == fp:
            return cached
        signature = ma_shadow.pool_signature(root, files)
        try:
            terminals = AssessmentUniverse.from_entities(ma_shadow.load_pool(group, governed)).terminal_ams
            idx = _PoolIndex(fp, signature, tuple(terminals), None)
        except ma_shadow.AssessmentPoolLoadError as exc:
            log.warning("assessment: pool no cargable para %s: %s", key, exc)
            idx = _PoolIndex(fp, signature, (), "POOL_LOAD_ERROR")
        _index_memo[memo_key] = idx
        return idx


def resolve_entries(entries: Iterable[Any]) -> dict[str, Resolution]:
    """``entry_id`` → ``Resolution`` para un lote de entradas (una sola pasada de pool por cliente)."""
    entries = list(entries)
    root = pool_root()
    out: dict[str, Resolution] = {}
    per_client: dict[str, tuple[str, Any, _PoolIndex | None]] = {}
    for e in entries:
        client = str(e.cliente)
        if root is None:
            out[e.entry_id] = Resolution("POOL_UNAVAILABLE", client)
            continue
        if client.lower() not in per_client:
            tag, payload = _select(root, client, str(e.dominio))
            idx = _index_for(root, payload[0], payload[1]) if tag == "OK" else None
            per_client[client.lower()] = (tag, payload, idx)
        tag, payload, idx = per_client[client.lower()]
        if tag != "OK":
            out[e.entry_id] = Resolution(tag, client, pool_root=root)
            continue
        key = payload[0]
        if idx.error:
            out[e.entry_id] = Resolution(idx.error, client, key[0], key[1], idx.signature, root)
            continue
        # AM terminal = intersección de los artefactos del flujo con los AM terminales del GRAFO del pool.
        names = {str(a) for a in (e.artefactos or [])}
        hits = sorted(names & set(idx.terminal_ams))
        if len(hits) == 1:
            out[e.entry_id] = Resolution("OK", client, hits[0], key[0], key[1], idx.signature, root)
        else:
            kind = "NO_TERMINAL_AM" if not hits else "MULTIPLE_TERMINAL_AMS"
            out[e.entry_id] = Resolution(kind, client, None, key[0], key[1], idx.signature, root)
    return out


def pool_json_files(client: str, domain_label: str = "") -> tuple[Path, list[Path]] | None:
    """(raíz del pool, archivos .json elegibles del cliente) con la MISMA resolución cliente/dominio que el Assessment; None si no hay pool o el
    cliente no figura / es ambiguo. Solo LECTURA."""
    root = pool_root()
    if root is None:
        return None
    tag, payload = _select(root, client, domain_label)
    return (root, list(payload[1]["jsons"])) if tag == "OK" else None


def pool_client_files(client: str) -> tuple[Path, list[Path]] | None:
    """(raíz del pool, TODOS los .json elegibles del cliente — de todos sus dominios) o None si no hay pool o el cliente no figura. Solo LECTURA.
    Es el inventario técnico disponible del cliente (no la resolución de un Assessment concreto)."""
    root = pool_root()
    if root is None:
        return None
    wanted = (client or "").strip().lower()
    files: list[Path] = []
    for (cli, _dom), group in sorted(ma_shadow.bridge.legacy_pool_groups(root).items()):
        if wanted and cli.lower() == wanted:
            files.extend(group["jsons"])
    return (root, sorted(set(files))) if files else None


def _select(root: Path, client: str, domain_label: str):
    try:
        return "OK", ma_shadow.select_pool(root, client)
    except ma_shadow.ClientNotFoundError:
        return "POOL_UNAVAILABLE", None
    except ma_shadow.AmbiguousClientDomainError:
        try:
            return "OK", ma_shadow.select_pool(root, client, domain_label)
        except (ma_shadow.ClientNotFoundError, ma_shadow.AmbiguousClientDomainError):
            return "POOL_AMBIGUOUS_DOMAIN", None


def resolve_entry(entry: Any) -> Resolution:
    return resolve_entries([entry])[entry.entry_id]


def published_space(client_dir: str | None, am: str | None) -> str | None:
    """Space desde el que se PUBLICÓ ``am``, SOLO si hay evidencia persistida y confiable: la última activación COMPLETA de esa raíz en el
    ledger de publicación del cliente (``catalog_local/.publication_state``; el ledger se escribe únicamente al activar una publicación).
    Sin ledger legible, sin una activación de esa raíz (p. ej. publicada antes del ledger o fuera de las últimas ``HISTORY_KEEP``) o sin un
    Space registrado: ``None`` (no se muestra). Nunca se infiere del contexto del usuario, de otros manifiestos ni de nombres.
    Es PROCEDENCIA: no participa del perfil, de su firma ni del Juicio gobernado."""
    if not client_dir or not am:
        return None
    from tools.catalog import publication_ledger as ledger_mod
    try:
        state, ledger = ledger_mod.load(catalog_dir(), client_dir)
    except Exception:                                    # noqa: BLE001 — la procedencia es opcional: jamás rompe el informe
        log.warning("assessment: ledger de publicación ilegible para %s", client_dir, exc_info=True)
        return None
    if state != ledger_mod.L_OK:
        return None
    for item in reversed(ledger.get("history") or []):
        if isinstance(item, dict) and item.get("root_object") == am and item.get("outcome", "ACTIVATED") == "ACTIVATED":
            space = item.get("space")
            return space.strip() if isinstance(space, str) and space.strip() else None
    return None


def confirmed_activation_at(client_dir: str | None, client: str | None, am: str | None) -> str | None:
    """HCA-4/6D C4: ``activated_at`` de la versión ACTIVA del ledger del cliente, SOLO si ese sobre gobernado es EXACTAMENTE el que esa activación (re)escribió: ``am`` figura entre los
    ``regenerated``/``rebased`` de la versión activa Y el digest del sobre en disco coincide con el del ledger. Un sobre KEPT (de una activación anterior), regenerado por fuera del
    ledger, alterado o sin ledger ⇒ None (el informe conserva su propio ``generated_at``). Solo LECTURA; es PROCEDENCIA: no toca perfil, firmas ni Juicio."""
    if not client_dir or not client or not am:
        return None
    from tools.catalog import publication_ledger as ledger_mod
    try:
        state, ledger = ledger_mod.load(catalog_dir(), client_dir)
        if state != ledger_mod.L_OK:
            return None
        active = ledger.get("active") or {}
        summary = active.get("assessment") or {}
        if am not in {*(summary.get("regenerated") or []), *(summary.get("rebased") or [])} or not active.get("activated_at"):
            return None
        path, root = governed_path(client, am), governed_dir()
        if path is None or root is None or not path.is_file():
            return None
        key = "governed-assessments/" + path.relative_to(root).as_posix()
        expected = (active.get("files") or {}).get(key)
        if not expected or expected != ledger_mod.sha256_file(path):
            return None
        return str(active["activated_at"])
    except Exception:                                    # noqa: BLE001 — la fecha es opcional: jamás rompe el informe
        log.warning("assessment: no se pudo leer la activación confirmada de %s/%s", client_dir, am, exc_info=True)
        return None


# ═══════════════════════════ versiones y sobre de caché ═══════════════════════════
def current_assessment_versions() -> dict:
    """Bloque ``versions`` del código ACTUAL, tomado del propio paquete (sin duplicar las constantes ni correr
    el motor): el constructor INDETERMINATE emite exactamente el mismo bloque que un assessment completo."""
    doc = ma_profile.build_indeterminate_assessment(client="", requested_model=None, message="")
    return dict(doc["versions"])


def _artifact_signature(profile: dict) -> str:
    return hashlib.sha256(ma_profile.canonical_assessment_json(profile).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_UNSET: Any = object()
# Versión canónica del contrato de Juicio persistido (del propio paquete de Juicio; no se inventa un hash paralelo).
# B5.3: el contrato VIGENTE del Juicio persistido es judgment-rules/v3 (= v2 + resolucion de LVL-05 por ratificacion de gobierno INYECTADA). judgment-rules/v2 sigue reproducible en el motor
# (``evaluate_judgment`` por defecto) pero un Juicio persistido v2 es ``JDG_VERSION_STALE`` hasta una migracion explicita (``--backfill-judgment``).
JUDGMENT_CONTRACT_VERSIONS = (JUDGMENT_SCHEMA_VERSION, CURRENT_RULESET_VERSION)


def judgment_versions_of(judgment: dict | None) -> tuple[str | None, str | None]:
    j = judgment or {}
    return (j.get("judgment_schema_version"), j.get("ruleset_version"))


def active_ruleset() -> str:
    """Ruleset de Juicio VISIBLE/VIGENTE: el de la activación gobernada (``judgment_activation``) o, sin marcador válido, ``CURRENT_RULESET_VERSION``. Única fuente para
    gobernado (generate/reassess/backfill) y ad hoc: los dos cambian a la vez, en el mismo cambio atómico del marcador."""
    from webapp.services import judgment_activation as ja
    return ja.active_ruleset()


def judgment_contract_versions(ruleset: str | None = None) -> tuple[str, str]:
    return (JUDGMENT_SCHEMA_VERSION, ruleset or active_ruleset())


def judgment_is_current_version(judgment: dict | None, ruleset: str | None = None) -> bool:
    """¿El Juicio persistido fue producido por el contrato de Juicio VIGENTE (o por ``ruleset``, si se indica)? (versión de esquema + ruleset)."""
    return bool(judgment) and judgment_versions_of(judgment) == judgment_contract_versions(ruleset)


# ─── HCA-4/6B: costuras de las regeneraciones REMOTE (publicación y actualización gobernada) ───
# ``_REMOTE_JUDGMENT``: Juicio que VanHaus ya ejecutó (y el Hub validó: replay de decisiones verificado) para un perfil EXACTO; ``judgment_for_replacement`` lo
# devuelve en vez de derivarlo. ``_REMOTE_SCOPE``: dentro de esa regeneración, cualquier ``_derive_judgment`` LOCAL es un fallo explícito.
_REMOTE_JUDGMENT: contextvars.ContextVar = contextvars.ContextVar("vanhaus_remote_judgment", default=None)
_REMOTE_SCOPE: contextvars.ContextVar = contextvars.ContextVar("vanhaus_remote_scope", default=False)


class RemoteLocalDerivation(RuntimeError):
    """Un camino REMOTE necesitó una derivación metodológica LOCAL adicional (no admitida: contingencia explícita)."""


def _derive_judgment(profile: dict | None, ratified: Any = None, ruleset: str | None = None, structural: dict | None = None) -> dict | None:
    """Juicio metodológico DETERMINISTA del perfil, derivado con el ÚNICO motor canónico (``evaluate_judgment``, ruleset vigente v3). Es
    estado DERIVADO del perfil persistido: se calcula aquí al escribir el sobre (generate/reassess/backfill) y NUNCA se
    recalcula ni se edita en la UI. ``ratified``: ratificaciones de gobierno INYECTADAS (las enlaza el operador explícito con una instantánea del registro;
    sin ellas v3 == v2 en niveles: el registro jamás se lee de fondo). ``None`` solo si no hay perfil (estado sin assessment)."""
    if profile is None:
        return None
    if _REMOTE_SCOPE.get():                             # HCA-4/6B: dentro de una regeneración REMOTE no hay derivación LOCAL
        seam = _REMOTE_JUDGMENT.get()                   # la ÚNICA derivación admitida es la que VanHaus ya ejecutó: mismo perfil, mismas decisiones, mismo ruleset
        if (seam is not None and seam["artifact_signature"] == _artifact_signature(profile) and list(ratified or ()) == seam["ratified"]
                and ruleset in (None, seam["ruleset"])):
            return copy.deepcopy(seam["judgment"])
        raise RemoteLocalDerivation("REMOTE_LOCAL_DERIVATION_REQUIRED")   # cualquier otra: fallo EXPLÍCITO (nunca silencioso)
    rs = ruleset or active_ruleset()
    # `structural`: entrada `structural_evidence` YA VERIFICADA (``structural_evidence.verify``/``for_engine``) del sidecar ligado a ESTE perfil. Solo v7 la consume;
    # para v2–v6 la llamada es exactamente la histórica (firmas reproducibles).
    extra = {"structural_evidence": structural} if structural is not None and rs == SE_RULESET else {}
    return evaluate_judgment(profile, ruleset=rs, ratified_contracts=list(ratified or ()), **extra)


SE_RULESET = "judgment-rules/v7"                      # único ruleset que consume `structural-evidence/v1` (contract.RULESET_V7)


def _structural_for(meta: Any, doc: dict | None, am: str, pool_signature: str | None, failure_out: dict | None = None) -> tuple[dict | None, dict | None]:
    """(sidecar `structural-evidence/v1` a persistir, entrada VERIFICADA para el motor) del MISMO ciclo de evaluación. Fail-soft: sin bloque o sin vínculo ⇒ (None, None).
    ``failure_out`` (solo SHADOW GOVERNED, HCA-3.1): recibe el TIPO de la excepción si la construcción falló, para distinguir U3-D08 de una ausencia legítima."""
    from webapp.services import structural_evidence as SE
    try:
        sc = SE.build_sidecar(meta, doc, am, pool_signature)
        block, _why = SE.verify(sc, doc, am)
    except Exception as exc:  # noqa: BLE001 — la evidencia estructural es opcional: su falla nunca impide generar (el Juicio v7 se abstiene en E3/E5)
        log.warning("assessment: sidecar estructural no construible para %s", am, exc_info=True)
        if failure_out is not None:
            failure_out["error"] = type(exc).__name__
        return None, None
    return sc, ({"join_key_profile": block} if block is not None else None)


def _se_applies(se_in: dict | None, ruleset: str | None = None) -> bool:
    """La entrada estructural viaja SOLO con evidencia verificada Y ruleset efectivo v7. En cualquier otro caso la llamada es exactamente la histórica
    (v2–v6 nunca la reciben; ganchos/derivadores inyectados de la firma anterior siguen valiendo)."""
    return se_in is not None and (ruleset or active_ruleset()) == SE_RULESET


def _se_kw(se_in: dict | None, ruleset: str | None = None) -> dict:
    return {"structural": se_in} if _se_applies(se_in, ruleset) else {}


def _se_ev(se_in: dict | None, ruleset: str | None = None) -> dict:
    return {"structural_evidence": se_in} if _se_applies(se_in, ruleset) else {}


def structural_input(env: dict | None) -> dict | None:
    """Entrada `structural_evidence` VERIFICADA de un sobre gobernado (o ``None``: ausente/alterada/obsoleta/de otro modelo ⇒ abstención en E3/E5)."""
    from webapp.services import structural_evidence as SE
    return SE.for_engine(env)


def adhoc_judgment(record: dict) -> dict | None:
    """Juicio a MOSTRAR de un resultado AD_HOC (HCA-4/6B). Si VanHaus ejecutó el Assessment (``execution_provenance.executor == VANHAUS_REMOTE``), es el
    Juicio REMOTO persistido en el registro: el informe NO lo re-deriva localmente. Si no, el provisional LOCAL de siempre (``provisional_judgment``)."""
    if ((record or {}).get("execution_provenance") or {}).get("executor") == "VANHAUS_REMOTE":
        return record.get("judgment")
    return provisional_judgment((record or {}).get("profile"))


def provisional_judgment(profile: dict | None) -> dict | None:
    """Juicio de una ejecución AD HOC (Herramientas de Diagnóstico): ``_derive_judgment`` sobre el perfil de ESA ejecución, nada más.

    · Fuente: SOLO el perfil recibido; jamás lee un sobre del Catálogo ni el Juicio publicado del mismo modelo.
    · Sin decisiones gobernadas: el registro solo lo lee el operador explícito con una instantánea (D8). Leerlo al abrir el informe haría que
      una revocación o una ratificación nueva cambiara la clasificación de una ejecución ya hecha; sin ellas, el resultado depende solo del
      perfil (inmutable durante las 24 h del resultado) y del ruleset vigente. Es el mismo Juicio que produce una generación nueva en el Catálogo.
      Consecuencia: puede diferir del Juicio materializado (que sí puede incorporar ratificaciones) aun sin cambios técnicos en el modelo.
    · LIMITACIÓN conocida (sin persistencia nueva en este quick fix): se calcula al abrir el informe con el ruleset VIGENTE
      (``CURRENT_RULESET_VERSION``), no con uno fijado al ejecutar. Si un deploy cambia el ruleset dentro de las 24 h de vida del resultado,
      la clasificación provisional puede cambiar sin una nueva ejecución. El informe muestra la versión del ruleset utilizada.
    · No persiste nada. Si el motor falla, ``None``: el informe no muestra clasificación antes que una engañosa."""
    if profile is None:
        return None
    try:
        return _derive_judgment(profile)
    except Exception:  # noqa: BLE001 — un perfil que el motor no puede juzgar no rompe el informe; se registra y no se clasifica
        log.warning("assessment.provisional_judgment failed", exc_info=True)
        return None


def _derive_business_classification(entry: Any, am: str | None) -> dict | None:
    """Clasificación de NEGOCIO v2 (línea de negocio + dominio) DERIVADA del contexto local del Catálogo. Sin red, sin Datasphere, sin leer el Juicio ni el perfil."""
    from webapp.services import domain_classification_service
    return domain_classification_service.derive_business_for_entry(entry, am)


def _derive_domain_classification(entry: Any, am: str | None) -> dict | None:
    """Clasificación de dominio DERIVADA del contexto local del Catálogo (nombres/etiquetas del flujo y dominios del cliente). Sin red,
    sin Datasphere, sin leer el Juicio ni el perfil: cambiarla NO puede cambiar ningún resultado metodológico. Fail-soft (``None``)."""
    from webapp.services import domain_classification_service
    return domain_classification_service.derive_for_entry(entry, am)


def _envelope(client: str, am: str, *, status: str, profile: dict | None, pool_signature: str | None,
              versions: dict | None, error_code: str | None = None, generated_at: str | None = None,
              judgment: dict | None = _UNSET, domain_classification: dict | None = None,
              business_classification: dict | None = None, closure_signature: str | None = None,
              review_evidence: dict | None = None, structural_evidence: dict | None = None) -> dict:
    env = {
        "envelope_version": ENVELOPE_VERSION,
        "client": client,
        "terminal_am": am,
        "generated_at": generated_at or _now(),
        "assessment_schema_version": (profile or {}).get("schema_version", ma_profile.ASSESSMENT_SCHEMA_VERSION),
        "assessment_versions": versions,
        "input_pool_signature": pool_signature,
        "assessment_artifact_signature": _artifact_signature(profile) if profile is not None else None,
        "status": status,
        "profile_json": profile,
        "judgment": None,
        # Clasificación de dominio: derivado HERMANO del Juicio (contrato/versión propios). No entra en las firmas del perfil ni del artefacto.
        "domain_classification": domain_classification,
        # Clasificación de negocio v2: derivado HERMANO (contrato/versión propios); la v1 de dominio se conserva sin cambios y no se confunde con ésta.
        "business_classification": business_classification,
        # Iteración II — sidecar `review-evidence/v1`: huella material de las revisiones, HERMANO del perfil (mismo ciclo/ejecución,
        # ligado por input_signature + firma exacta). FUERA de canonical-evidence/v5 y del perfil que firma el Juicio (no churn, D8).
        "review_evidence": review_evidence,
        "error_code": error_code,
    }
    if structural_evidence is not None:
        # v7 — sidecar `structural-evidence/v1`: `join-key-profile/v1` del MISMO ciclo, HERMANO del perfil y ligado a su firma de artefacto. FUERA del perfil
        # y de sus firmas; no es una segunda fuente de verdad: solo vale mientras el perfil sea exactamente ese (lo verifica `structural_evidence.verify`).
        env["structural_evidence"] = structural_evidence
    if judgment is _UNSET:
        from webapp.services import structural_evidence as SE
        judgment = _derive_judgment(profile, **_se_kw(SE.for_engine(env))) if profile is not None else None
    env["judgment"] = judgment
    if closure_signature:                               # vigencia por dependencias (aditivo): sin ella el sobre se juzga solo por la firma del pool completo, como siempre
        env["input_closure_signature"] = closure_signature
        env["dependency_rule_version"] = ma_dependencies.DEPENDENCY_RULE_VERSION
    return env


# ═══════════════════════════ REEMPLAZO de un sobre gobernado: replay VERIFICADO de decisiones (P0.1) ═══════════════════════════
# Un reemplazo (regenerar / republicar / enriquecer) NO puede omitir las decisiones de gobierno que el Juicio vigente CONSUMIÓ ni destruir su trazabilidad.
# Contrato: se REAPLICAN solo las decisiones ya consumidas (``decision_inputs``), nunca se descubren ni se agregan otras; cada una se REVERIFICA contra la
# evidencia nueva (hoja, clase, identidad, digest per-CDS) y contra el registro (vigente, NO revocada, NO reemplazada por otra ratificación), consultando
# SOLO los contratos consumidos. Si algo no puede acreditarse, el reemplazo se ABSTIENE sin escribir. Ver _handoffs/P01_PRESERVACION_DECISIONES_REGENERACION.
REPLACEMENT_ABSTENTIONS = {
    "DECISION_PENDING_REEVALUATION": "El Juicio vigente tiene decisiones de gobierno pendientes de reevaluación: la regeneración no se aplicó.",
    "RULESET_ACTIVATION_IN_PROGRESS": "Hay una activación de la metodología en curso para este modelo: la regeneración no se aplicó.",
    "PREVIOUS_JUDGMENT_NOT_CURRENT": "El Juicio vigente consumió decisiones de gobierno bajo otra versión de la metodología: la regeneración no se aplicó.",
    "RATIFIED_LEAF_MISSING": "Una fuente con contrato ratificado ya no está en el modelo: la ratificación requiere revisión y la regeneración no se aplicó.",
    "RATIFIED_LEAF_RECLASSIFIED": "Una fuente con contrato ratificado cambió de clasificación: la ratificación requiere revisión y la regeneración no se aplicó.",
    "RATIFIED_IDENTITY_CHANGED": "Cambió la identidad de una fuente con contrato ratificado: la ratificación requiere revisión y la regeneración no se aplicó.",
    "RATIFIED_EVIDENCE_CHANGED": "Cambió la evidencia de una fuente con contrato ratificado: la ratificación requiere revisión y la regeneración no se aplicó.",
    "DECISION_STATUS_UNVERIFIABLE": "No se pudo verificar la vigencia de una decisión de gobierno: la regeneración no se aplicó.",
    "RATIFICATION_NOT_ACTIVE": "Una decisión de gobierno consumida ya no está vigente (revocada o reemplazada): la regeneración no se aplicó.",
    "RATIFICATION_NOT_REAPPLIED": "Una decisión de gobierno consumida no se pudo reaplicar al nuevo Assessment: la regeneración no se aplicó.",
    "RATIFICATION_SCOPE_MISMATCH": "El alcance de consumo de una decisión de gobierno no coincide con el registrado o no incluye este modelo: la regeneración no se aplicó.",
    "REMOTE_PROFILE_MISMATCH": "El Juicio ejecutado por el motor metodológico no corresponde al perfil regenerado: la regeneración no se aplicó.",
}
_SIBLINGS_CARRIED = ("previous_judgment",)            # escalar de la última consolidación de ruleset (único escritor: finalize_judgment_candidate): se conserva tal cual


class ReplacementAbstained(Exception):
    """El reemplazo no puede reaplicar las decisiones del Juicio vigente: NO se escribe nada. ``code`` estable (``REPLACEMENT_ABSTENTIONS``); ``detail`` sin trazas."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail


def _verify_consumed_decision(client: str, item: dict, leaves: dict, now: Any, am: str | None = None) -> None:
    """Reverifica UNA decisión consumida contra la evidencia NUEVA y el registro (solo su contrato). Lanza ``ReplacementAbstained``."""
    from core.remote_store import RemoteReadError
    from webapp.services import governed_decisions as gd
    from webapp.services import governed_decisions_store as store
    leaf = leaves.get(item.get("leaf"))
    if leaf is None:
        raise ReplacementAbstained("RATIFIED_LEAF_MISSING", str(item.get("leaf")))
    if leaf.get("leaf_kind") != gd.LEAF_KIND_REMOTE_IMPORTED or leaf.get("contract_class") != "EXTERNAL_CONTRACT_UNDETERMINED":
        raise ReplacementAbstained("RATIFIED_LEAF_RECLASSIFIED", str(item.get("leaf")))
    try:
        identity = gd.cds_identity(leaf)
        technical_id = gd.cds_technical_id(identity)
        digest = gd.cds_contract_digest(leaf)
    except gd.ValidationError:
        raise ReplacementAbstained("RATIFIED_IDENTITY_CHANGED", str(item.get("leaf"))) from None
    if identity != item.get("identity") or technical_id != item.get("technical_id"):
        raise ReplacementAbstained("RATIFIED_IDENTITY_CHANGED", str(item.get("leaf")))
    if digest != item.get("digest"):
        raise ReplacementAbstained("RATIFIED_EVIDENCE_CHANGED", str(item.get("leaf")))
    try:                                                # vigencia: SOLO este contrato (list/get); nunca escribe ni descubre otras decisiones
        recon = store.reconstruct(client, technical_id, digest, now)
        status = recon["status"]
    except (RemoteReadError, gd.GovernedDecisionError, store.GovernedDecisionStoreError, OSError, ValueError):
        raise ReplacementAbstained("DECISION_STATUS_UNVERIFIABLE", str(item.get("leaf"))) from None
    # v7 — alcance de consumo: el ítem consumido debe declarar EXACTAMENTE el `applies_to` del evento (nunca uno ampliado/inventado) y ESTE modelo debe estar en él
    event = next((e for e in recon.get("events") or () if e.get("event_id") == item.get("event_id")), None)
    scope = (event or {}).get("applies_to")
    if (list(scope) if scope else None) != (list(item["applies_to"]) if item.get("applies_to") else None) or (scope and am is not None and am not in scope):
        raise ReplacementAbstained("RATIFICATION_SCOPE_MISMATCH", str(item.get("leaf")))
    if item.get("applies_to"):                          # v7: decisión acotada ⇒ vigencia en el carril de ESTE consumidor (nunca en el histórico ni en otro)
        status = (recon.get("scoped_status") or {}).get(am or "") or {}
    if (status.get("decision") != gd.DECISION_RATIFIED or status.get("ratified_event_id") != item.get("event_id")
            or status.get("evidence") != gd.EVIDENCE_MATCH):
        raise ReplacementAbstained("RATIFICATION_NOT_ACTIVE", str(item.get("leaf")))


def judgment_for_replacement(profile: dict, previous: dict | None, *, now: Any = None, structural: dict | None = None) -> tuple[dict | None, dict]:
    """(Juicio a persistir, claves hermanas a conservar) para REEMPLAZAR el sobre ``previous`` con ``profile``. Sin sobre previo (creación): Juicio sin
    decisiones, como siempre. Lanza ``ReplacementAbstained`` si no puede reaplicar TODAS las decisiones consumidas o si el sobre está en una transición
    (reevaluación pendiente / activación de ruleset): en ese caso el llamador NO escribe."""
    from datetime import datetime, timezone
    from webapp.services import judgment_decisions as jd
    seam = _REMOTE_JUDGMENT.get()
    if seam is not None:                                # HCA-4/6B: Juicio ejecutado por VanHaus para ESTE perfil (gobernanza ya aplicada en assessment_remote)
        if seam["artifact_signature"] != _artifact_signature(profile):
            raise ReplacementAbstained("REMOTE_PROFILE_MISMATCH")
        return copy.deepcopy(seam["judgment"]), dict(seam["carried"])
    if not previous:
        return _derive_judgment(profile, **_se_kw(structural)), {}
    if previous.get("judgment_candidate"):
        raise ReplacementAbstained("RULESET_ACTIVATION_IN_PROGRESS")
    if previous.get("judgment_review"):
        raise ReplacementAbstained("DECISION_PENDING_REEVALUATION")
    carried = {k: previous[k] for k in _SIBLINGS_CARRIED if previous.get(k) is not None}
    prev_judgment = previous.get("judgment")
    consumed = jd.consumed(prev_judgment)
    if not consumed:
        return _derive_judgment(profile, **_se_kw(structural)), carried
    if not judgment_is_current_version(prev_judgment):
        raise ReplacementAbstained("PREVIOUS_JUDGMENT_NOT_CURRENT")
    ce = (profile or {}).get("canonical_evidence") or {}
    leaves = {str(lf.get("leaf")): lf for lf in ((ce.get("source_contract_classes") or {}).get("leaves") or ()) if isinstance(lf, dict)}
    when = now or datetime.now(timezone.utc)
    client = str(previous.get("client") or "")
    for item in consumed:
        _verify_consumed_decision(client, item, leaves, when, str((profile.get("scope") or {}).get("terminal_analytic_model") or previous.get("terminal_am") or ""))
    fresh = _derive_judgment(profile, consumed, **_se_kw(structural))
    if fresh is None or jd.lost_decisions(prev_judgment, fresh):
        raise ReplacementAbstained("RATIFICATION_NOT_REAPPLIED")
    return fresh, carried


# ═══════════════════════════ almacén: memoria + disco DURABLE (gobernado) ═══════════════════════════
_cache_lock = threading.RLock()
_memory: dict[tuple[str, str], dict] = {}
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
GOVERNED_LAYOUT_VERSION = "v1"
DURABLE_REMOTE, DURABLE_LOCAL, DURABLE_MEMORY = "remote", "local", "memory"
_RESTORE_WAIT_S = 5.0                   # tope de espera, UNA vez por lote de lectura, a que `remote_store.restore()` termine de bajar el estado


_activation_seen: list = [object()]           # huella del marcador de activación con la que se llenó ``_memory`` (otro proceso puede activarlo)


def reset_memory_cache() -> None:
    with _cache_lock:
        _memory.clear()


def _sync_activation_cache() -> None:
    """Si el estado de activación del ruleset cambió (lo escribe la adopción asegurada, típicamente otro proceso), los sobres en memoria ya no representan lo visible: se descartan."""
    from webapp.services import judgment_activation as ja
    tok = ja.token()
    with _cache_lock:
        if _activation_seen[0] != tok:
            _memory.clear()
            _activation_seen[0] = tok


def _key(client: str, am: str) -> tuple[str, str]:
    return (client.lower(), am)


def _is_within(child: Path, parent: Path) -> bool:
    """Contención de rutas (resuelve symlinks/relativas). Utilidad local: no es lógica del assessment."""
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def cache_dir() -> Path | None:
    """Directorio de la caché EFÍMERA (la usa el assessment AD-HOC, subdirectorio ``adhoc``), o None (solo memoria) si cae bajo un
    directorio persistido/espejado, bajo ``catalog_local`` o bajo el pool. FAIL-CLOSED: no se escribe jamás donde ``mirror_up()`` pueda subirlo."""
    d = Path(config.ASSESSMENT_CACHE_DIR)
    pool = _pool_root_path()                            # HCA-4/6D C1: solo ruta (sin compuerta): renderizar una página no espera a una publicación
    forbidden = [catalog_dir(), *([pool] if pool else [])]
    try:
        hit = ma_paths.persisted_dir_containing(d)
    except Exception:                                   # noqa: BLE001 — si no puede verificarse, no se escribe
        log.exception("assessment: no se pudo verificar la ruta de caché; se usa solo memoria")
        return None
    if hit is None:
        for f in forbidden:
            if _is_within(d, f):
                hit = f
                break
    if hit is not None:
        log.error("assessment: ASSESSMENT_CACHE_DIR %s cae bajo %s (persistido/gobernado): caché de disco DESACTIVADA", d, hit)
        return None
    return d


def governed_dir() -> Path | None:
    """Raíz del almacén durable del assessment gobernado, o None (solo memoria) si cayera bajo el catálogo o el pool: ese directorio es
    otra fuente gobernada y no debe mezclarse ni espejarse dos veces."""
    d = config.governed_assessments_dir()
    for f in [catalog_dir(), *([pool_root()] if pool_root() else [])]:
        if _is_within(d, f):
            log.error("assessment: el almacén gobernado %s cae bajo %s: persistencia durable DESACTIVADA", d, f)
            return None
    return d


# ── backfill de Juicio: materializa el Juicio DERIVADO en sobres gobernados existentes, SIN reassess ni adquisición ──
# El Juicio se deriva del ``profile_json`` YA persistido con el motor canónico; se compara por ``output_signature`` para
# idempotencia exacta (un segundo apply no hace trabajo). No cambia identidad, perfil, firmas del artefacto ni versiones
# de Assessment. ``profile_json`` None (p. ej. FAILED sin perfil previo) no tiene Juicio y se reporta como al día.
JDG_CURRENT, JDG_MISSING, JDG_VERSION_STALE, JDG_CONTENT_STALE, JDG_NO_PROFILE = (
    "judgment_current", "judgment_missing", "judgment_version_stale", "judgment_content_stale", "no_profile")
# B5.3: el Juicio persistido consumio una decision de gobierno que YA NO es valida (revocada / evidencia STALE): queda marcado PENDIENTE DE REEVALUACION, no se reescribe en silencio.
JDG_DECISION_STALE = "judgment_decision_stale"


def iter_governed_envelopes() -> Iterable[tuple[dict, Path]]:
    """(sobre, ruta) de cada registro gobernado durable del almacén (SOLO LECTURA de disco; sin validar vigencia de pool)."""
    d = governed_dir()
    if d is None:
        return
    base = d / GOVERNED_LAYOUT_VERSION
    if not base.is_dir():
        return
    for client_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for f in sorted(client_dir.glob("*.json")):
            if f.name.startswith(".tmp"):
                continue
            try:
                env = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log.warning("assessment: registro gobernado ilegible en backfill (%s); se omite", f, exc_info=True)
                continue
            if isinstance(env, dict) and env.get("envelope_version") == ENVELOPE_VERSION:
                yield env, f


DC_CURRENT, DC_MISSING, DC_STALE, DC_NO_ROOT = "domain_classification_current", "domain_classification_missing", "domain_classification_stale", "no_root"


def classify_domain_classification_backfill(env: dict, entry: Any) -> tuple[str, dict | None]:
    """(acción, clasificación fresca) para UN sobre gobernado + SU entrada del Catálogo. Idempotente por ``input_signature``+versión."""
    fresh = _derive_domain_classification(entry, env.get("terminal_am"))
    if fresh is None:
        return DC_NO_ROOT, None
    persisted = env.get("domain_classification")
    if persisted is None:
        return DC_MISSING, fresh
    if (persisted.get("version"), persisted.get("input_signature")) == (fresh.get("version"), fresh.get("input_signature")):
        return DC_CURRENT, fresh
    return DC_STALE, fresh


BC_CURRENT, BC_MISSING, BC_STALE = "business_classification_current", "business_classification_missing", "business_classification_stale"


def classify_business_classification_backfill(env: dict, entry: Any) -> tuple[str, dict | None]:
    """(acción, clasificación v2 fresca) para UN sobre + SU entrada. Idempotente por ``contract_version`` + ``input_signature`` (una v1 nunca cuenta como v2)."""
    fresh = _derive_business_classification(entry, env.get("terminal_am"))
    if fresh is None:
        return DC_NO_ROOT, None
    persisted = env.get("business_classification")
    if persisted is None:
        return BC_MISSING, fresh
    if (persisted.get("contract_version"), persisted.get("input_signature")) == (fresh.get("contract_version"), fresh.get("input_signature")):
        return BC_CURRENT, fresh
    return BC_STALE, fresh


def apply_business_classification_backfill(env: dict, bclass: dict | None) -> str:
    """Reescribe el MISMO sobre (identidad, perfil, Juicio, firmas, versiones y la clasificación de dominio v1) solo con la clasificación de NEGOCIO v2 nueva."""
    new_env = dict(env)
    new_env["business_classification"] = bclass
    return _store_envelope(new_env)


def apply_domain_classification_backfill(env: dict, dclass: dict | None) -> str:
    """Reescribe el MISMO sobre (identidad, perfil, Juicio, firmas y versiones intactos) solo con la clasificación nueva."""
    new_env = dict(env)
    new_env["domain_classification"] = dclass
    return _store_envelope(new_env)


def classify_judgment_decisions(env: dict, snapshot: Any = None, ruleset: str | None = None) -> dict:
    """Clasificacion completa de UN sobre para el operador de Juicio: ``{"action", "fresh", "lost", "link_report"}``. ``snapshot`` = instantanea de decisiones (``judgment_decisions.Snapshot``);
    ``None`` = SIN decisiones (v3 == v2 en niveles). Acciones: ``no_profile``, ``judgment_missing``, ``judgment_current``, ``judgment_version_stale`` (contrato anterior, p. ej. v2),
    ``judgment_decision_stale`` (v3 vigente que consumio una decision ya revocada/obsoleta: PENDIENTE DE REEVALUACION) y ``judgment_content_stale`` (cualquier otra diferencia)."""
    from webapp.services import judgment_decisions as jd
    prof = env.get("profile_json")
    if prof is None:
        return {"action": JDG_NO_PROFILE, "fresh": None, "lost": [], "link_report": None}
    snap = snapshot if snapshot is not None else jd.empty_snapshot()
    fresh, report = jd.derive(prof, str(env.get("client") or ""), snap, ruleset=ruleset, **_se_ev(structural_input(env), ruleset))
    persisted = env.get("judgment")
    out = {"fresh": fresh, "lost": [], "link_report": report}
    if persisted is None:
        return {**out, "action": JDG_MISSING}
    if (persisted.get("output_signature"), persisted.get("judgment_schema_version"), persisted.get("ruleset_version")) ==        (fresh.get("output_signature"), fresh.get("judgment_schema_version"), fresh.get("ruleset_version")):
        return {**out, "action": JDG_CURRENT}
    if not judgment_is_current_version(persisted, ruleset):
        return {**out, "action": JDG_VERSION_STALE}
    lost = jd.lost_decisions(persisted, fresh, report)
    return {**out, "action": JDG_DECISION_STALE if lost else JDG_CONTENT_STALE, "lost": lost}


def classify_judgment_backfill(env: dict, snapshot: Any = None) -> tuple[str, dict | None]:
    """(acción, Juicio canónico fresco). Deriva el Juicio del perfil persistido (con la instantánea de decisiones inyectada, si la hay) y lo compara con el persistido por
    ``output_signature``. Acciones: ``no_profile``, ``judgment_current``, ``judgment_missing`` / ``judgment_version_stale`` / ``judgment_content_stale`` (debe actualizarse) y
    ``judgment_decision_stale`` (pendiente de reevaluación: NO se reescribe en silencio)."""
    r = classify_judgment_decisions(env, snapshot)
    return r["action"], r["fresh"]


def apply_judgment_backfill(env: dict, judgment: dict | None) -> str:
    """Reescribe el MISMO sobre gobernado (misma identidad, mismo ``profile_json`` y firmas) solo con el Juicio nuevo (y retira la marca de reevaluación pendiente, que ya no aplica).
    Devuelve la durabilidad lograda (``remote``/``local``/``memory``)."""
    new_env = dict(env)
    new_env["judgment"] = judgment
    new_env.pop("judgment_review", None)
    return _store_envelope(new_env)


def apply_judgment_candidate(env: dict, candidate: dict) -> str:
    """Activación coordinada (fase ACTIVATING): escribe el Juicio del ruleset objetivo como ``judgment_candidate`` SIN tocar el Juicio visible, el perfil, las firmas ni las versiones.
    El candidato es invisible hasta que el marcador pase a ACTIVE (``_persisted_judgment`` selecciona por ruleset visible)."""
    new_env = dict(env)
    new_env["judgment_candidate"] = candidate
    return _store_envelope(new_env)


def drop_judgment_candidate(env: dict) -> str:
    """Rollback de una activación no finalizada: retira el candidato (el Juicio previo nunca se tocó)."""
    new_env = dict(env)
    new_env.pop("judgment_candidate", None)
    return _store_envelope(new_env)


def finalize_judgment_candidate(env: dict, target_ruleset: str) -> str | None:
    """Finalización (ACTIVE → FINALIZED): el candidato del ruleset activo pasa a ser el ÚNICO Juicio vivo del sobre; del Juicio anterior se conserva SOLO un escalar
    (``previous_judgment``: estado/nivel/regla/ruleset del veredicto inmediatamente anterior), sin historial. ``None`` si el sobre no tiene un candidato de ese ruleset."""
    cand = env.get("judgment_candidate")
    if not cand or cand.get("ruleset_version") != target_ruleset:
        return None
    old = env.get("judgment") or {}
    new_env = dict(env)
    new_env["judgment"] = cand
    new_env["previous_judgment"] = {"status": old.get("status"), "level": old.get("level"), "level_rule": old.get("level_rule"), "ruleset_version": old.get("ruleset_version")} if old else None
    new_env.pop("judgment_candidate", None)
    new_env.pop("judgment_review", None)
    return _store_envelope(new_env)


def apply_judgment_review_marker(env: dict, marker: dict) -> str:
    """Marca el Juicio PERSISTIDO como pendiente de reevaluacion (clave hermana ``judgment_review``) SIN tocar el Juicio, el perfil, las firmas ni las versiones."""
    new_env = dict(env)
    new_env["judgment_review"] = marker
    return _store_envelope(new_env)


def governed_path(client: str, am: str) -> Path | None:
    """``<raíz>/v1/<cliente>/<AM>__<tag>.json``. Clave determinística del Catálogo (cliente en minúsculas + AM); el nombre se sanea
    (sin etiquetas de display ni segmentos de ruta) y el tag evita colisiones entre nombres que saneados coinciden."""
    d = governed_dir()
    if d is None:
        return None
    tag = hashlib.sha1(f"{client.lower()}\0{am}".encode("utf-8")).hexdigest()[:10]
    client_dir = _SAFE.sub("_", client).strip(".") or "_"
    return d / GOVERNED_LAYOUT_VERSION / client_dir / f"{_SAFE.sub('_', am).strip('.') or '_'}__{tag}.json"


def _read_governed(path: Path, client: str, am: str) -> dict | None:
    """Sobre durable validado, o None. FAIL-CLOSED: archivo ilegible/ajeno/alterado o de otra identidad = no evaluado (nunca CURRENT a ciegas)."""
    try:
        env = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(env, dict) or env.get("envelope_version") != ENVELOPE_VERSION:
            raise ValueError("sobre desconocido")
        if str(env.get("client", "")).lower() != client.lower() or env.get("terminal_am") != am:
            raise ValueError("identidad del sobre distinta de la llave")
        prof = env.get("profile_json")
        if prof is not None and env.get("assessment_artifact_signature") != _artifact_signature(prof):
            raise ValueError("firma del artefacto no coincide")
    except Exception:                                   # noqa: BLE001 — archivo corrupto/ajeno/alterado = no evaluado
        log.warning("assessment: sobre durable ilegible (%s); se trata como no evaluado", path, exc_info=True)
        return None
    return env


def _load_envelope(client: str, am: str) -> dict | None:
    _sync_activation_cache()
    with _cache_lock:
        mem = _memory.get(_key(client, am))
    if mem is not None:
        return mem
    path = governed_path(client, am)
    if path is None or not path.is_file():
        return None
    env = _read_governed(path, client, am)
    if env is None:
        return None
    with _cache_lock:
        _memory[_key(client, am)] = env
    return env


def _store_envelope(env: dict, *, push: bool = True) -> str:
    """Persiste el sobre canónico: memoria + archivo atómico local + write-through a Spaces (``remote_store.push_path``; el ciclo
    ``mirror_up`` reintenta si falla). Devuelve el nivel de durabilidad REALMENTE logrado: ``remote`` (PUT remoto confirmado),
    ``local`` (escrito en disco; sin Spaces configurado o con el PUT pendiente) o ``memory`` (no se pudo escribir). Un fallo nunca
    corrompe un sobre bueno previo (tmp + os.replace) ni se informa como éxito."""
    with _cache_lock:
        _memory[_key(env["client"], env["terminal_am"])] = env
    path = governed_path(env["client"], env["terminal_am"])
    if path is None:
        return DURABLE_MEMORY
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(env, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError:
        log.error("assessment: no se pudo escribir el almacén durable (%s); queda SOLO en memoria", path, exc_info=True)
        return DURABLE_MEMORY
    if not push or not remote_store.enabled():
        return DURABLE_LOCAL
    if remote_store.push_path(path):
        return DURABLE_REMOTE
    log.warning("assessment: escrito en disco pero NO confirmado en Spaces (%s): queda local; mirror_up reintenta "
                "(si el directorio no figura en SPACES_PERSIST_PATHS, sumá 'governed-assessments')", path)
    return DURABLE_LOCAL


# ═══════════════════════════ estado (solo lectura) ═══════════════════════════
def _failed_message(code: str | None) -> str:
    return ERROR_MESSAGES.get(code or "", ERROR_MESSAGES["GENERATION_ERROR"])


def _status_from(entry: Any, res: Resolution, versions: dict) -> AssessmentStatus:
    eid, client = entry.entry_id, res.client
    if res.kind in ("NO_TERMINAL_AM", "MULTIPLE_TERMINAL_AMS"):
        return AssessmentStatus(NOT_APPLICABLE, eid, client, None, reason=NA_REASONS[res.kind])
    if res.kind != "OK":
        # Sin pool o pool ilegible: no hay AM resoluble ni nada que mostrar. Se ofrece reintentar (POST) solo si
        # el pool está presente; sin pool el POST devolverá la falla estable POOL_UNAVAILABLE.
        if res.kind == "POOL_UNAVAILABLE":
            return AssessmentStatus(NOT_YET_ASSESSED, eid, client, None)
        return AssessmentStatus(FAILED, eid, client, None, reason=_failed_message(res.kind), error_code=res.kind)
    am = res.terminal_am
    env = _load_envelope(client, am)
    if env is None:
        return AssessmentStatus(NOT_YET_ASSESSED, eid, client, am)
    prof = env.get("profile_json")
    jdg = _persisted_judgment(env)
    dcl = env.get("domain_classification")
    bcl = env.get("business_classification")
    rev_ev = env.get("review_evidence")                 # sidecar review-evidence/v1 (Iteración II); None en Assessments históricos ⇒ resoluciones con evidencia UNKNOWN
    if env.get("status") == "FAILED":
        code = env.get("error_code")
        return AssessmentStatus(FAILED, eid, client, am, reason=_failed_message(code), error_code=code,
                                generated_at=env.get("generated_at"), profile=prof, judgment=jdg, domain_classification=dcl, business_classification=bcl, review_evidence=rev_ev, previous_profile_retained=prof is not None)
    if env.get("assessment_schema_version") != ma_profile.ASSESSMENT_SCHEMA_VERSION or not _valid_profile(env):
        # La clasificación de negocio v2 es un eje INDEPENDIENTE del esquema del perfil/Juicio: una incompatibilidad del perfil no la invalida
        # (el consumidor igual valida su propio contrato). El perfil y el Juicio SÍ siguen sin exponerse.
        return AssessmentStatus(INCOMPATIBLE_SCHEMA, eid, client, am, reason=INCOMPATIBLE_MESSAGE, error_code="INCOMPATIBLE_SCHEMA",
                                generated_at=env.get("generated_at"), business_classification=bcl)
    # El pool completo del cliente cambió → solo invalida este assessment si cambió algo que ÉL puede leer (firma de dependencias del AM): regla pura compartida.
    cur, drift, dependency = resolve_currentness(env.get("input_pool_signature"), env.get("assessment_versions"), res.pool_signature, versions,
                                                 lambda: dependency_verdict(env, res))
    if cur.state == CURRENT:
        return AssessmentStatus(CURRENT, eid, client, am, generated_at=env.get("generated_at"), profile=prof, judgment=jdg, domain_classification=dcl, business_classification=bcl, review_evidence=rev_ev,
                                pending_migration=cur.pending_migration, pool_drift=drift)
    return AssessmentStatus(STALE, eid, client, am, generated_at=env.get("generated_at"), profile=prof, judgment=jdg, domain_classification=dcl, business_classification=bcl, review_evidence=rev_ev, stale_reason=cur.reason, stale_targeted=cur.targeted,
                            stale_version_diff=cur.version_diff, pool_drift=drift, stale_dependency=dependency)


def _persisted_judgment(env: dict) -> dict | None:
    """Juicio PERSISTIDO en el sobre. Compatibilidad TEMPORAL de rollout (sobres históricos previos al backfill de
    Juicio): si falta, se deriva en SOLO LECTURA del ``profile_json`` ya persistido (misma función canónica); JAMÁS se
    persiste desde una lectura. El backfill lo materializa; esta rama desaparece cuando el corpus está migrado."""
    active = active_ruleset()
    jdg, cand = env.get("judgment"), env.get("judgment_candidate")
    # Activación coordinada (judgment_activation): durante ACTIVATING el candidato existe pero NO es visible; el cambio a ACTIVE (un único archivo) hace visible el candidato
    # en TODO el padrón a la vez. Se muestra el Juicio del ruleset VISIBLE, esté en ``judgment`` o en ``judgment_candidate``.
    for j in (jdg, cand):
        if j is not None and j.get("ruleset_version") == active:
            return j
    prof = env.get("profile_json")
    if jdg is None:
        return _derive_judgment(prof) if prof is not None else None
    from webapp.services import judgment_activation as ja
    if ja.state() is not None and prof is not None:
        # hubo una transición de ruleset y este sobre no tiene un Juicio del ruleset visible (p. ej. regenerado tras un rollback): derivación SOLO LECTURA con el visible
        try:
            return _derive_judgment(prof)
        except Exception:  # noqa: BLE001
            log.warning("assessment: derivación de Juicio visible falló; se muestra el persistido", exc_info=True)
    return jdg


_validated: dict[str, bool] = {}


def _valid_profile(env: dict) -> bool:
    """El perfil del sobre es un assessment ASSESSED que supera ``validate_assessment``. Se memoiza por la firma
    del artefacto (derivada del contenido), no por identidad de objeto."""
    prof = env.get("profile_json")
    if not isinstance(prof, dict) or prof.get("assessment_state") != "ASSESSED":
        return False
    key = env.get("assessment_artifact_signature") or ""
    if key in _validated:
        return _validated[key]
    try:
        ma_profile.validate_assessment(prof)
        ok = True
    except Exception:                                   # noqa: BLE001 — cualquier incompatibilidad estructural
        ok = False
    if len(_validated) > 256:
        _validated.clear()
    _validated[key] = ok
    return ok


def statuses_for_entries(entries: Iterable[Any]) -> dict[str, AssessmentStatus]:
    """Estados para un lote de entradas. NUNCA ejecuta el motor ni escribe el almacén."""
    entries = list(entries)
    if remote_store.restore_status() == "in_progress":  # tras un deploy: no concluir "Sin assessment" mientras Spaces aún baja el estado
        remote_store.await_restore(_RESTORE_WAIT_S)
    versions = current_assessment_versions()
    resolutions = resolve_entries(entries)
    return {e.entry_id: _status_from(e, resolutions[e.entry_id], versions) for e in entries}


def status_for_entry(entry: Any) -> AssessmentStatus:
    return statuses_for_entries([entry])[entry.entry_id]


# ═══════════════════════════ generación (POST) ═══════════════════════════
# Contexto de ORIGEN AUTORIZADO de una reconstrucción gobernada (actualización desde el Hub, PR-2): los Spaces cuyas fichas de conexión puede leer el
# motor. Lo fija SOLO quien ejecuta la reconstrucción (``with connection_spaces([...])``) en su propio hilo; sin contexto (None) el motor lee todas las
# fichas del cliente, como siempre: no hay restricción global.
_CONNECTION_SPACES: contextvars.ContextVar = contextvars.ContextVar("governed_connection_spaces", default=None)


def connection_spaces_of(client_dir: str) -> list[str]:
    """Spaces del Catálogo de Conexiones del cliente en el pool del Catálogo (lectura pura; vacío sin pool)."""
    pool = pool_root()
    return ma_connections.spaces_of(pool, client_dir) if pool else []


def connection_records_of(client_dir: str) -> list[dict]:
    """Fichas de conexión del cliente con su Space ``[{space, name, typeId, file}]`` (lectura pura; vacío sin pool)."""
    pool = pool_root()
    return ma_connections.connection_records(pool, client_dir) if pool else []


@contextlib.contextmanager
def connection_spaces(spaces):
    token = _CONNECTION_SPACES.set(tuple(sorted({str(s) for s in spaces})) if spaces is not None else None)
    try:
        yield
    finally:
        _CONNECTION_SPACES.reset(token)


def _engine_assess(root: Path, client_dir: str, am: str, domain_dir: str, evidence_scope: dict | None = None,
                   generic_root: bool = False, root_type: str | None = None, inputs_out: dict | None = None) -> tuple[dict, dict]:
    """Único punto de contacto con el motor (API Python existente; sin shell-out). Seam de tests. Sin argumentos opcionales es la llamada de
    siempre (Catálogo: solo un AM terminal es unidad válida). ``inputs_out`` (solo SHADOW GOVERNED, HCA-3.1 / HCA-D12): recibe una COPIA del contexto
    gobernado EFECTIVO que se entregó al motor (``governed_names``, ``connection_spaces``), sin una segunda resolución."""
    kw: dict = {}
    if evidence_scope:
        kw["evidence_scope"] = evidence_scope
    if generic_root:
        kw["generic_root"] = True
        if root_type:
            kw["root_type"] = root_type
    governed = _governed_for(root, client_dir)
    if governed:
        kw["governed_names"] = governed                 # reemplazo de Space confirmado: misma autoridad que el Catálogo
    spaces = _CONNECTION_SPACES.get()
    if spaces is not None:
        kw["connection_spaces"] = spaces                # reconstrucción gobernada: solo las fichas del origen autorizado
    if inputs_out is not None:
        inputs_out["governed_names"] = copy.deepcopy(governed) if governed else None
        inputs_out["connection_spaces"] = list(spaces) if spaces is not None else None
    return ma_shadow.assess(root, client_dir, am, domain_dir, **kw)


def assess_evidence_root(root: Path, client_dir: str, am: str, domain: str = "General", *,
                        evidence_scope: dict | None = None, root_type: str | None = None, extensions_out: dict | None = None) -> tuple[dict | None, str | None]:
    """Evalúa EXACTAMENTE el objeto raíz ``am`` (modelo analítico, vista o tabla; ``root_type`` es el que informó el extractor) sobre una raíz
    de evidencia ARBITRARIA (p. ej. el workspace de un assessment ad-hoc) con el MISMO motor. Devuelve (perfil canónico validado, None) o (None, código de falla estable). No lee ni escribe la caché del Catálogo."""
    try:
        doc, meta = _engine_assess(root, client_dir, am, domain, evidence_scope=evidence_scope, generic_root=True, root_type=root_type)
        if extensions_out is not None:                  # equivalencia v2: sidecar del MISMO ciclo, fuera del perfil
            extensions_out.update((meta or {}).get("evidence_extensions") or {})
        state = doc.get("assessment_state")
        if state == "ASSESSED":
            ma_profile.validate_assessment(doc)
            return doc, None
        if state == "NOT_APPLICABLE":
            return None, "AM_NOT_TERMINAL"
        log.warning("assessment: INDETERMINATE (ad-hoc) para %s/%s: %s", client_dir, am, (meta or {}).get("errors"))
        return None, "POOL_LOAD_ERROR"
    except ma_shadow.UnknownRootObjectError:            # el objeto no figura en la evidencia (NO es un fallo de "AM terminal")
        return None, "ROOT_NOT_IN_EVIDENCE"
    except UnknownTerminalAmError:
        return None, "AM_NOT_TERMINAL"
    except ma_shadow.ClientNotFoundError:
        return None, "POOL_UNAVAILABLE"
    except ValueError:
        log.exception("assessment: perfil inválido (ad-hoc) para %s/%s", client_dir, am)
        return None, "INVALID_PROFILE"
    except Exception:                                   # noqa: BLE001 — traza SOLO al log del servidor
        log.exception("assessment: fallo de generación (ad-hoc) para %s/%s", client_dir, am)
        return None, "GENERATION_ERROR"


class _Flight:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: AssessmentStatus | None = None


_flights_lock = threading.Lock()
_flights: dict[tuple[str, str], _Flight] = {}


def generate(entry: Any, *, force: bool = False) -> AssessmentStatus:
    """Genera/regenera/reintenta el assessment del AM de ``entry`` y devuelve el estado resultante.

    Idempotente sobre la vigencia: si ya está CURRENT no recalcula. ``force=True`` reevalúa EXPLÍCITAMENTE aunque ya esté
    CURRENT (misma generación canónica: re-assess sobre el pool + reemplazo de la MISMA identidad gobernada); lo usa el modo
    ``--reassess-current`` del backfill para recuperar evidencia cuando el contexto técnico del pool se refrescó. Single-flight
    por (cliente, AM): dos POST simultáneos ejecutan el motor UNA vez y ambos reciben el mismo resultado."""
    res = resolve_entry(entry)
    versions = current_assessment_versions()
    if res.kind == "POOL_UNAVAILABLE":                  # sin pool no hay nada que generar: falla estable (no se cachea)
        return AssessmentStatus(FAILED, entry.entry_id, res.client, None, reason=_failed_message("POOL_UNAVAILABLE"),
                                error_code="POOL_UNAVAILABLE")
    if res.kind != "OK":
        return _status_from(entry, res, versions)
    key = _key(res.client, res.terminal_am)
    with _flights_lock:
        flight = _flights.get(key)
        leader = flight is None
        if leader:
            flight = _flights[key] = _Flight()
    if not leader:
        flight.event.wait()
        return flight.result if flight.result is not None else AssessmentStatus(
            FAILED, entry.entry_id, res.client, res.terminal_am, reason=_failed_message("GENERATION_ERROR"), error_code="GENERATION_ERROR")
    _SHADOW_TLS.pending = None
    try:
        flight.result = _generate_locked(entry, res, versions, force=force)
    finally:
        with _flights_lock:
            _flights.pop(key, None)
        flight.event.set()
        pending, _SHADOW_TLS.pending = getattr(_SHADOW_TLS, "pending", None), None
    if pending is not None:                             # HCA-3.1 (HCA-D11): SHADOW GOVERNED SINCRÓNICO, DESPUÉS de persistir y con el flight ya liberado
        _run_governed_shadow(pending)
    return flight.result


# ─── SHADOW GOVERNED (HCA-3.1): LOCAL es la autoridad; la sombra solo compara y JAMÁS altera el resultado, el sobre ni la experiencia ───
_SHADOW_TLS = threading.local()                         # captura pendiente del hilo líder (se consume en `generate`, fuera de todo lock)


def _governed_shadow_probe(res: Resolution) -> dict | None:
    """Contenedor de captura si SHADOW GOVERNED aplica a este caso (solo configuración en memoria; sin I/O ni red); ``None`` en LOCAL."""
    try:
        from webapp.services import assessment_shadow as SH
        return SH.governed_probe(res.client, res.client_dir, connection_spaces=_CONNECTION_SPACES.get(), pool_root=res.pool_root)
    except Exception:  # noqa: BLE001 — la sombra nunca afecta a LOCAL
        log.warning("assessment: probe SHADOW GOVERNED omitido", exc_info=True)
        return None


def _capture_governed_shadow(shadow: dict, res: Resolution, am: str, doc: dict, meta: Any, sig: str | None, se_sidecar: dict | None,
                             judgment: dict | None, generated_at: str | None) -> dict | None:
    """Copias PROFUNDAS de lo que LOCAL ya persistió (nunca referencias vivas). Un fallo descarta la sombra, nunca LOCAL."""
    try:
        return {**shadow, "pool_root": res.pool_root, "client_dir": res.client_dir, "domain_dir": res.domain_dir, "terminal_am": am,
                "profile": copy.deepcopy(doc), "extensions": copy.deepcopy(dict((meta or {}).get("evidence_extensions") or {})),
                "pool_signature": sig, "sidecar": copy.deepcopy(se_sidecar), "judgment": copy.deepcopy(judgment), "generated_at": generated_at}
    except Exception:  # noqa: BLE001
        log.warning("assessment: captura SHADOW GOVERNED omitida", exc_info=True)
        return None


def _run_governed_shadow(capture: dict) -> None:
    try:
        from webapp.services import assessment_shadow as SH
        SH.after_governed(capture)
    except Exception:  # noqa: BLE001 — aislamiento total respecto de LOCAL
        log.warning("assessment: SHADOW GOVERNED omitido", exc_info=True)


def _generate_locked(entry: Any, res: Resolution, versions: dict, *, force: bool = False) -> AssessmentStatus:
    current = _status_from(entry, res, versions)
    if current.state == CURRENT and not force:
        return current
    client, am = res.client, res.terminal_am
    previous = _load_envelope(client, am)
    # Si la regeneración falla, el último perfil VÁLIDO y compatible sigue siendo consultable (con aviso de falla).
    schema_ok = bool(previous) and previous.get("assessment_schema_version") == ma_profile.ASSESSMENT_SCHEMA_VERSION
    retained = previous if schema_ok and _valid_profile(previous) else None
    code: str | None = None
    provenance: dict | None = None
    remote = _governed_remote_probe(res)                # HCA-4/6: None salvo REMOTE GOVERNED autorizado ⇒ LOCAL y SHADOW exactamente como antes
    if remote is not None:
        status, provenance, rcode = _generate_remote(entry, res, versions, current, previous, remote)
        if status is not None:
            return status
        if rcode is not None:                           # INDETERMINATE remoto: misma semántica que LOCAL (sobre FAILED que conserva el último perfil válido)
            return _store_failed_retained(entry, res, versions, retained, rcode, provenance)
        # status None y rcode None ⇒ fallback LOCAL EXPLÍCITO (VANHAUS_REMOTE_FALLBACK=LOCAL): sigue LOCAL y deja procedencia LOCAL_FALLBACK
    shadow = _governed_shadow_probe(res)                # None en LOCAL: las llamadas de abajo son exactamente las históricas
    try:
        doc, meta = _engine_assess(res.pool_root, res.client_dir, am, res.domain_dir, **({"inputs_out": shadow["engine"]} if shadow else {}))
        state = doc.get("assessment_state")
        if state == "ASSESSED":
            ma_profile.validate_assessment(doc)
            sig = (doc.get("scope") or {}).get("pool_signature") or meta.get("pool_signature")
            se_sidecar, se_in = _structural_for(meta, doc, am, sig, **({"failure_out": shadow["structural"]} if shadow else {}))
            try:                                        # P0.1: el reemplazo reaplica (verificadas) las decisiones del Juicio vigente o se abstiene SIN escribir
                judgment, carried = judgment_for_replacement(doc, previous, **_se_kw(se_in))
            except ReplacementAbstained as exc:
                log.warning("assessment: reemplazo abstenido para %s/%s: %s %s", client, am, exc.code, exc.detail)
                return replace(current, error_code=exc.code, reason=REPLACEMENT_ABSTENTIONS.get(exc.code))
            env = _envelope(client, am, status="OK", profile=doc, pool_signature=sig, versions=dict(doc["versions"]), judgment=judgment,
                            domain_classification=_derive_domain_classification(entry, am),
                            business_classification=_derive_business_classification(entry, am),
                            review_evidence=meta.get("review_evidence"),   # Iteración II: sidecar del MISMO ciclo de evaluación
                            structural_evidence=se_sidecar,                # v7: sidecar estructural del MISMO ciclo, ligado a este perfil
                            closure_signature=closure_signature(res) if sig == res.pool_signature else None)
            durable = _store_envelope({**env, **carried, **({"execution_provenance": provenance} if provenance else {})})
            if shadow:                                  # HCA-3.1: captura POSTERIOR a la persistencia (copias); se ejecuta en `generate` tras liberar el flight
                _SHADOW_TLS.pending = _capture_governed_shadow(shadow, res, am, doc, meta, sig, se_sidecar, judgment, env.get("generated_at"))
            return replace(_status_from(entry, res, versions), durable=durable)
        if state == "NOT_APPLICABLE":
            return AssessmentStatus(NOT_APPLICABLE, entry.entry_id, client, None, reason=NA_REASONS["NO_TERMINAL_AM"])
        code = "POOL_LOAD_ERROR"                        # INDETERMINATE: el pool no pudo cargarse
        log.warning("assessment: INDETERMINATE para %s/%s: %s", client, am, (meta or {}).get("errors"))
    except UnknownTerminalAmError:
        code = "AM_NOT_TERMINAL"
        log.warning("assessment: %s/%s ya no es terminal", client, am)
    except ma_shadow.ClientNotFoundError:
        code = "POOL_UNAVAILABLE"
        log.warning("assessment: pool ausente para %s", client)
    except ValueError:
        code = "INVALID_PROFILE"
        log.exception("assessment: perfil inválido para %s/%s", client, am)
    except Exception:                                   # noqa: BLE001 — traza SOLO al log del servidor
        code = "GENERATION_ERROR"
        log.exception("assessment: fallo de generación para %s/%s", client, am)
    return _store_failed_retained(entry, res, versions, retained, code, provenance)


def _store_failed_retained(entry: Any, res: Resolution, versions: dict, retained: dict | None, code: str | None,
                           provenance: dict | None = None) -> AssessmentStatus:
    """Sobre FAILED que CONSERVA el último perfil válido (comportamiento histórico de ``_generate_locked``, extraído sin cambios para reutilizarlo en
    REMOTE). ``provenance`` solo en REMOTE / fallback explícito."""
    client, am = res.client, res.terminal_am
    failed = _envelope(
        client, am, status="FAILED", profile=retained["profile_json"] if retained else None,
        pool_signature=retained.get("input_pool_signature") if retained else None,
        versions=retained.get("assessment_versions") if retained else None,
        error_code=code, generated_at=retained.get("generated_at") if retained else None,
        # P0.1: el Juicio del perfil retenido es el PERSISTIDO (con sus decisiones consumidas), no una re-derivación sin decisiones
        judgment=retained.get("judgment") if retained else None,
        domain_classification=(retained or {}).get("domain_classification"), business_classification=(retained or {}).get("business_classification"),
        review_evidence=(retained or {}).get("review_evidence"),      # conserva el sidecar del perfil retenido (no se descarta en FAILED)
        structural_evidence=(retained or {}).get("structural_evidence"))  # ídem el estructural (sigue ligado al perfil retenido)
    for key in (*_SIBLINGS_CARRIED, "judgment_review", "judgment_candidate"):   # la falla no borra marcas ni trazas del Juicio retenido
        if retained and retained.get(key) is not None:
            failed[key] = retained[key]
    if provenance:
        failed["execution_provenance"] = provenance
    durable = _store_envelope(failed)
    return replace(_status_from(entry, res, versions), durable=durable)


# ─── REMOTE controlado GOVERNED (HCA-4/6): VanHaus ejecuta; el Hub gobierna, valida y persiste. Nunca fallback silencioso ───
def _governed_remote_probe(res: Resolution) -> dict | None:
    """Contenedor REMOTE si aplica (solo configuración en memoria). Con REMOTE configurado, un fallo del probe NO cae en LOCAL en silencio: se informa
    como fallo REMOTE (``PROBE_ERROR``)."""
    try:
        from webapp.services import assessment_remote as RM
        return RM.probe(res.client, res.client_dir, connection_spaces=_CONNECTION_SPACES.get())
    except Exception as exc:  # noqa: BLE001
        log.error("assessment: probe REMOTE falló: %s", type(exc).__name__)
        if (getattr(config, "VANHAUS_ASSESSMENT_MODE", "") or "").strip().upper() == "REMOTE":
            return {"fallback": "NONE", "excluded": "PROBE_ERROR"}
        return None


def _remote_regeneration(res: Resolution, previous: dict | None) -> tuple[Any, dict | None]:
    """HCA-4/6B (publicación / actualización gobernada): ``(resultado REMOTE validado, None)`` si REMOTE aplica; ``(None, procedencia LOCAL_FALLBACK)``
    si falló y el fallback LOCAL es EXPLÍCITO; ``(None, None)`` si REMOTE no aplica (LOCAL intacto). Propaga ``ReplacementAbstained`` / ``RemoteFailure``.
    Se ejecuta DENTRO de la unidad institucional (la publicación retiene el ``writer_lock``): la solicitud queda autorizada bajo ese lock."""
    remote = _governed_remote_probe(res)
    if remote is None:
        return None, None
    from webapp.services import assessment_remote as RM
    if remote.get("excluded"):
        exc = RM.RemoteFailure(remote["excluded"])
    else:
        try:
            return RM.execute(res, res.terminal_am, previous, probe_info=remote, connection_spaces=_CONNECTION_SPACES.get(), allow_write_lock=True), None
        except RM.RemoteFailure as failure:
            exc = failure
    if remote.get("fallback") == "LOCAL":
        return None, {"contract": RM.PROVENANCE_CONTRACT, "executor": RM.EXECUTOR_LOCAL_FALLBACK, "remote_error": exc.code,
                      "remote_execution_id": exc.execution_id}
    raise exc


def _remote_structural_input(sidecar: dict | None, doc: dict, am: str) -> dict | None:
    """Entrada estructural VERIFICADA (``structural_evidence.verify``: verificación, no metodología) del sidecar que construyó VanHaus para ESTE perfil."""
    if sidecar is None:
        return None
    from webapp.services import structural_evidence as SE
    try:
        block, _why = SE.verify(sidecar, doc, am)
    except Exception:  # noqa: BLE001
        return None
    return {"join_key_profile": block} if block is not None else None


def _generate_remote(entry: Any, res: Resolution, versions: dict, current: AssessmentStatus, previous: dict | None,
                     remote: dict) -> tuple[AssessmentStatus | None, dict | None, str | None]:
    """(estado final | None, procedencia, código INDETERMINATE | None). ``(None, prov, None)`` = fallback LOCAL EXPLÍCITO. Un fallo REMOTE sin fallback
    CONSERVA el sobre vigente (no escribe nada) y lo informa: nunca ND, nunca reemplaza un resultado válido."""
    from webapp.services import assessment_remote as RM
    client, am = res.client, res.terminal_am
    try:
        out = RM.execute(res, am, previous, probe_info=remote, connection_spaces=_CONNECTION_SPACES.get())
    except ReplacementAbstained as exc:
        log.warning("assessment: reemplazo REMOTE abstenido para %s/%s: %s %s", client, am, exc.code, exc.detail)
        return replace(current, error_code=exc.code, reason=REPLACEMENT_ABSTENTIONS.get(exc.code)), None, None
    except RM.RemoteFailure as exc:
        log.warning("assessment: REMOTE no ejecutado para %s/%s: %s", client, am, exc.code)
        if remote.get("fallback") == "LOCAL":
            return None, {"contract": RM.PROVENANCE_CONTRACT, "executor": RM.EXECUTOR_LOCAL_FALLBACK, "remote_error": exc.code,
                          "remote_execution_id": exc.execution_id}, None
        return replace(current, error_code=f"REMOTE_{exc.code}", reason=RM.failure_message(exc.code)), None, None
    if out.state == "NOT_APPLICABLE":
        return AssessmentStatus(NOT_APPLICABLE, entry.entry_id, client, None, reason=NA_REASONS["NO_TERMINAL_AM"]), out.provenance, None
    if out.state == "INDETERMINATE":
        log.warning("assessment: INDETERMINATE (REMOTE) para %s/%s", client, am)
        return None, out.provenance, "POOL_LOAD_ERROR"
    if out.state == RM.DOMAIN_OUTCOME:                  # AM_NOT_TERMINAL / POOL_UNAVAILABLE del motor remoto: misma semántica que LOCAL (sobre FAILED)
        log.warning("assessment: desenlace de dominio (REMOTE) para %s/%s: %s", client, am, out.domain_code)
        return None, out.provenance, out.domain_code
    doc, meta, sig = out.profile, out.meta, out.pool_signature
    env = _envelope(client, am, status="OK", profile=doc, pool_signature=sig, versions=dict(doc["versions"]), judgment=out.judgment,
                    domain_classification=_derive_domain_classification(entry, am),
                    business_classification=_derive_business_classification(entry, am),
                    review_evidence=meta.get("review_evidence"), structural_evidence=out.sidecar,
                    closure_signature=closure_signature(res) if sig == res.pool_signature else None)
    durable = _store_envelope({**env, **out.carried, "execution_provenance": out.provenance})
    return replace(_status_from(entry, res, versions), durable=durable), out.provenance, None


# ═══════════════════════════ etapa de PUBLICACIÓN: preparar en memoria → validar → escribir local (P1) ═══════════════════════════
# La publicación segura trata el assessment como parte de la UNIDAD (pool + Catálogo + assessments gobernados): primero se PREPARA en memoria contra el pool ya aplicado (el motor corre
# y se valida; nada se escribe), y solo si todo valida se escribe en LOCAL; el PUT a Spaces lo hace la unidad (confirmación durable + marcador), nunca estas primitivas.
class PrepareError(Exception):
    """El assessment de un AM no se pudo preparar: la publicación NO se activa. ``code`` estable (sin trazas ni rutas)."""

    def __init__(self, code: str, am: str | None = None):
        super().__init__(code)
        self.code, self.am = code, am


@dataclass(frozen=True)
class PreparedAssessment:
    client: str
    terminal_am: str
    action: str                       # REGENERATE | REBASE | REMOVE
    envelope: dict | None = None
    entry_id: str = ""


def governed_client_dir(client: str) -> Path | None:
    """Directorio del almacén gobernado de UN cliente (``<raíz>/v1/<cliente>``) o None sin almacén durable."""
    d = governed_dir()
    return None if d is None else d / GOVERNED_LAYOUT_VERSION / (_SAFE.sub("_", client).strip(".") or "_")


def governed_envelopes_of(client: str) -> dict[str, dict]:
    """``{AM: sobre}`` de los sobres gobernados LEGIBLES del cliente (los ilegibles/ajenos se ignoran, como en toda lectura)."""
    folder = governed_client_dir(client)
    out: dict[str, dict] = {}
    if folder is None or not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            am = raw.get("terminal_am")
            if isinstance(am, str) and (env := _read_governed(path, client, am)) is not None:
                out[am] = env
        except (OSError, ValueError):
            continue
    return out


def _source_contract_counts(profile: dict | None) -> dict:
    """``{clase_de_contrato_de_fuente: cantidad}`` de las hojas frontera del perfil (``source_contract_classes``). Vacío si no hay evidencia."""
    sc = ((profile or {}).get("canonical_evidence") or {}).get("source_contract_classes") or {}
    out: dict[str, int] = {}
    for leaf in sc.get("leaves") or ():
        cls = (leaf or {}).get("contract_class")
        if cls:
            out[cls] = out.get(cls, 0) + 1
    return out


def governed_update_opportunity(client: str | None, terminal_am: str | None, candidate_judgment: dict | None,
                                candidate_profile: dict | None, space: str | None = None) -> dict | None:
    """DETECCION (solo lectura; NUNCA persiste): compara una evaluacion AD HOC con el Assessment GOBERNADO vigente del MISMO cliente + modelo terminal.
    Devuelve una oportunidad de REVISION supervisada si hay diferencia RELEVANTE (de nivel y/o de contratos de fuente), nunca un reemplazo directo: la
    actualizacion efectiva se hace por el procedimiento gobernado (migracion/regeneracion), no con el perfil ad hoc. ``None`` si no hay sobre vigente o no hay
    diferencia relevante. Distingue DETECCION de ELEGIBILIDAD: ``comparable``/``provenance_validated`` segun el espacio/procedencia (``space=None`` NO es
    coincidencia automatica); si la procedencia no se acredita, se ofrece REVISAR (no reemplazar)."""
    if not client or not terminal_am:
        return None
    env = _load_envelope(client, terminal_am)
    if not isinstance(env, dict):
        return None
    gov_j = env.get("judgment") or {}
    cand_j = candidate_judgment or {}
    gov = {"status": gov_j.get("status"), "level": gov_j.get("level")}
    cand = {"status": cand_j.get("status"), "level": cand_j.get("level")}
    gov_prof = env.get("profile_json")
    if isinstance(gov_prof, str):
        try:
            gov_prof = json.loads(gov_prof)
        except ValueError:
            gov_prof = {}
    gov_counts, cand_counts = _source_contract_counts(gov_prof), _source_contract_counts(candidate_profile)
    level_changed = (gov["status"], gov["level"]) != (cand["status"], cand["level"])
    contracts_changed = gov_counts != cand_counts
    if not level_changed and not contracts_changed:
        return None                                                     # sin diferencia relevante: no se ofrece nada
    gov_space = ((gov_prof or {}).get("scope") or {}).get("space")
    cand_space = (space or "").strip() or None
    comparable = not (gov_space and cand_space and gov_space != cand_space)   # solo NO comparable si ambos espacios existen y DIFIEREN
    provenance_validated = bool(gov_space and cand_space and gov_space == cand_space)
    return {"vigente": gov, "candidato": cand, "level_changed": level_changed, "contracts_changed": contracts_changed,
            "source_contracts": {"vigente": gov_counts, "candidato": cand_counts}, "comparable": comparable,
            "provenance_validated": provenance_validated, "gov_space": gov_space, "candidate_space": cand_space}


def prepare_regeneration(entry: Any, res: Resolution | None = None) -> PreparedAssessment | None:
    """Corre el motor canónico en MEMORIA contra el pool actual y devuelve el sobre candidato (``status=OK``), o None si el AM no es aplicable. NO escribe nada y NO deja un sobre FAILED:
    cualquier falla lanza ``PrepareError`` (la publicación se deshace y conserva la última versión válida)."""
    res = res or resolve_entry(entry)
    if res.kind in ("NO_TERMINAL_AM", "MULTIPLE_TERMINAL_AMS"):
        return None
    if res.kind != "OK":
        raise PrepareError(res.kind if res.kind in ERROR_MESSAGES else "POOL_UNAVAILABLE")
    client, am = res.client, res.terminal_am
    # HCA-4/6B: REMOTE (VanHaus ejecuta en la MISMA unidad de publicación, sobre el pool ya aplicado). Un fallo ⇒ PrepareError: la publicación se deshace y
    # se conserva la última versión válida. La ejecución metodológica satisfactoria NO autoriza la publicación: la unidad sigue decidiendo.
    from webapp.services import assessment_remote as RM
    try:
        rout, fallback_prov = _remote_regeneration(res, _load_envelope(client, am))
    except ReplacementAbstained as exc:
        log.warning("assessment: reemplazo REMOTE abstenido (publicación) para %s/%s: %s", client, am, exc.code)
        raise PrepareError(exc.code, am) from None
    except RM.RemoteFailure as exc:
        log.warning("assessment: REMOTE no ejecutado (publicación) para %s/%s: %s", client, am, exc.code)
        raise PrepareError(f"REMOTE_{exc.code}", am) from None
    if rout is not None:
        return _prepared_from_remote(entry, res, rout)
    try:
        doc, meta = _engine_assess(res.pool_root, res.client_dir, am, res.domain_dir)
        state = doc.get("assessment_state")
        if state == "NOT_APPLICABLE":
            return None
        if state != "ASSESSED":
            log.warning("assessment: INDETERMINATE (publicación) para %s/%s: %s", client, am, (meta or {}).get("errors"))
            raise PrepareError("POOL_LOAD_ERROR", am)
        ma_profile.validate_assessment(doc)
    except PrepareError:
        raise
    except UnknownTerminalAmError:
        raise PrepareError("AM_NOT_TERMINAL", am) from None
    except ma_shadow.ClientNotFoundError:
        raise PrepareError("POOL_UNAVAILABLE", am) from None
    except ValueError:
        log.exception("assessment: perfil inválido (publicación) para %s/%s", client, am)
        raise PrepareError("INVALID_PROFILE", am) from None
    except Exception:                                   # noqa: BLE001 — traza SOLO al log del servidor
        log.exception("assessment: fallo de generación (publicación) para %s/%s", client, am)
        raise PrepareError("GENERATION_ERROR", am) from None
    sig = (doc.get("scope") or {}).get("pool_signature") or (meta or {}).get("pool_signature")
    if sig != res.pool_signature:
        raise PrepareError("POOL_SIGNATURE_MISMATCH", am)
    se_sidecar, se_in = _structural_for(meta, doc, am, sig)
    try:                                                # P0.1: validado ANTES de escribir nada (la etapa corre antes del commit local y de la confirmación remota)
        judgment, carried = judgment_for_replacement(doc, _load_envelope(client, am), **_se_kw(se_in))
    except ReplacementAbstained as exc:
        log.warning("assessment: reemplazo abstenido (publicación) para %s/%s: %s %s", client, am, exc.code, exc.detail)
        raise PrepareError(exc.code, am) from None
    env = _envelope(client, am, status="OK", profile=doc, pool_signature=sig, versions=dict(doc["versions"]), judgment=judgment,
                    domain_classification=_derive_domain_classification(entry, am), business_classification=_derive_business_classification(entry, am),
                    review_evidence=(meta or {}).get("review_evidence"),      # sidecar del MISMO ciclo de evaluación (no se descarta al regenerar)
                    structural_evidence=se_sidecar,
                    closure_signature=closure_signature(res))
    env.update(carried)
    if fallback_prov:                                   # fallback LOCAL EXPLÍCITO (VANHAUS_REMOTE_FALLBACK=LOCAL): procedencia visible
        env["execution_provenance"] = fallback_prov
    if not (env.get("assessment_versions") == current_assessment_versions() and _valid_profile(env)):
        raise PrepareError("WOULD_NOT_BE_CURRENT", am)
    return PreparedAssessment(client, am, "REGENERATE", env, getattr(entry, "entry_id", ""))


def _prepared_from_remote(entry: Any, res: Resolution, rout: Any) -> PreparedAssessment | None:
    """Sobre candidato de publicación con el resultado REMOTE ya validado (mismas comprobaciones que el camino LOCAL; sin escribir nada)."""
    from webapp.services import assessment_remote as RM
    client, am = res.client, res.terminal_am
    if rout.state == "NOT_APPLICABLE":
        return None
    if rout.state == RM.DOMAIN_OUTCOME:
        raise PrepareError(rout.domain_code, am)
    if rout.state != "ASSESSED":
        raise PrepareError("POOL_LOAD_ERROR", am)
    doc, meta, sig = rout.profile, rout.meta, rout.pool_signature
    if sig != res.pool_signature:
        raise PrepareError("POOL_SIGNATURE_MISMATCH", am)
    env = _envelope(client, am, status="OK", profile=doc, pool_signature=sig, versions=dict(doc["versions"]), judgment=rout.judgment,
                    domain_classification=_derive_domain_classification(entry, am), business_classification=_derive_business_classification(entry, am),
                    review_evidence=(meta or {}).get("review_evidence"), structural_evidence=rout.sidecar, closure_signature=closure_signature(res))
    env.update(rout.carried)
    env["execution_provenance"] = rout.provenance
    if not (env.get("assessment_versions") == current_assessment_versions() and _valid_profile(env)):
        raise PrepareError("WOULD_NOT_BE_CURRENT", am)
    return PreparedAssessment(client, am, "REGENERATE", env, getattr(entry, "entry_id", ""))


def prepare_rebase(client: str, am: str, previous: dict, closure_sig: str) -> PreparedAssessment:
    """Sobre previo VÁLIDO cuyo AM demostró no depender de nada que cambió: se conserva TAL CUAL (perfil, firmas y fecha) y solo se le agrega la firma de dependencias, para que su
    vigencia deje de depender de la firma del pool completo. No es una regeneración."""
    env = {**previous, "input_closure_signature": closure_sig, "dependency_rule_version": ma_dependencies.DEPENDENCY_RULE_VERSION}
    return PreparedAssessment(client, am, "REBASE", env)


def commit_prepared_local(prepared: PreparedAssessment) -> str:
    """Escribe el sobre preparado en LOCAL (archivo atómico + memoria). NO sube a Spaces. Devuelve ``local`` | ``memory``; ``memory`` (no se pudo escribir) es un error para la unidad."""
    assert prepared.envelope is not None
    return _store_envelope(prepared.envelope, push=False)


def remove_governed_local(client: str, am: str) -> Path | None:
    """Retira el sobre gobernado de un AM que ya no existe en el pool (diagnóstico OBSOLETO). Solo local; devuelve la ruta retirada (o None si no había)."""
    forget(client, am)
    path = governed_path(client, am)
    if path is None or not path.is_file():
        return None
    path.unlink()
    return path


def forget(client: str, am: str) -> None:
    """Olvida el sobre en MEMORIA (tras escribir, retirar o deshacer en disco): la próxima lectura lo relee del archivo."""
    with _cache_lock:
        _memory.pop(_key(client, am), None)


# ═══════════════════════════ enriquecimiento controlado de assessments gobernados CURRENT ═══════════════════════════
# OPERACIÓN EXPLÍCITA del dueño (``assessment_backfill --enrich-current-missing``): NO es comportamiento de request ni de arranque. Regenera el
# assessment COMPLETO con el motor vigente sobre la evidencia local ya presente (sin Datasphere, sin credenciales) y, solo si TODO valida,
# reemplaza el registro gobernado de la MISMA llave. Distinto de ``generate``: nunca escribe un sobre FAILED sobre un registro bueno.
class EnrichmentError(Exception):
    """Fallo ANTES de escribir: el registro previo (memoria, disco y remoto) queda intacto. ``code`` es estable; sin trazas ni rutas."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RegeneratedAssessment:
    """Resultado de regenerar en MEMORIA (nada escrito todavía): el perfil nuevo, su sobre candidato y la llave del registro que reemplazaría.
    ``previous_signature``: firma del artefacto del registro que se reemplazaría (la migracion la reverifica justo antes de escribir)."""
    client: str
    terminal_am: str
    profile: dict
    envelope: dict
    previous_signature: str | None = None
    notes: dict = field(default_factory=dict, compare=False)       # decisiones del gancho de sobre (p. ej. accion de revalidacion del Juicio), solo para el informe
    extensions: dict | None = field(default=None, compare=False)   # sidecar `evidence_extensions` del MISMO ciclo (equivalencia v2); NO se persiste en el sobre (v7: solo `join_key_profile`, como `structural_evidence`)


def facts_present(profile: dict | None) -> set[str]:
    """Ids de hechos (sin el sufijo ``@sujeto``) que figuran en el ``fact_index`` del perfil canónico."""
    return {str(x.get("fact", "")).split("@", 1)[0] for x in (profile or {}).get("fact_index") or [] if isinstance(x, dict)}


def missing_facts(profile: dict | None, required: Iterable[str]) -> list[str]:
    """Hechos requeridos que el perfil NO trae (la elegibilidad del enriquecimiento sale del CONTENIDO canónico, no de fechas ni versiones)."""
    present = facts_present(profile)
    return [f for f in required if f not in present]


def _envelope_resolves_current(env: dict, res: Resolution, versions: dict) -> bool:
    """Espejo de la regla de ``_status_from`` (misma firma del pool + mismo bloque de versiones + esquema válido): ¿el sobre candidato leería CURRENT?"""
    return (env.get("status") == "OK" and env.get("assessment_schema_version") == ma_profile.ASSESSMENT_SCHEMA_VERSION and _valid_profile(env)
            and env.get("input_pool_signature") == res.pool_signature and env.get("assessment_versions") == versions)


def _regenerate_core(entry: Any, *, precondition: Any, postcheck: Any, log_label: str, envelope_hook: Any = None) -> RegeneratedAssessment:
    """NUCLEO SEGURO COMPARTIDO por todo flujo de regeneracion controlada (enriquecimiento de CURRENT, migracion de evidencia de STALE version-only):
    resuelve el pool local, exige ``precondition(previous, res, versions)`` sobre el registro gobernado actual, corre el motor canonico en MEMORIA
    (sin Datasphere, OAuth ni ``restore()``), VALIDA, exige que la firma del pool regenerada sea la del pool local, aplica ``postcheck(doc, previous, res,
    versions)`` y que el sobre candidato lea CURRENT. No escribe nada. Cualquier fallo lanza ``EnrichmentError`` (codigo estable) ANTES de tocar el registro."""
    res = resolve_entry(entry)
    versions = current_assessment_versions()
    if res.kind != "OK":
        raise EnrichmentError(res.kind if res.kind in ERROR_MESSAGES else "POOL_UNAVAILABLE")
    client, am = res.client, res.terminal_am
    previous = _load_envelope(client, am)
    precondition(previous, res, versions)
    from webapp.services import assessment_remote as RM
    try:                                                # HCA-4/6B: REMOTE (VanHaus ejecuta; el Hub resuelve qué decisiones están autorizadas)
        rout, fallback_prov = _remote_regeneration(res, previous)
    except ReplacementAbstained as exc:
        raise EnrichmentError(exc.code) from None
    except RM.RemoteFailure as exc:
        log.warning("assessment: %s %s/%s: REMOTE no ejecutado: %s", log_label, client, am, exc.code)
        raise EnrichmentError(f"REMOTE_{exc.code}") from None
    if rout is not None:
        if rout.state != "ASSESSED":
            raise EnrichmentError(rout.domain_code or "ENGINE_NOT_ASSESSED")
        doc, meta, sig = rout.profile, rout.meta, rout.pool_signature
        if sig != res.pool_signature:
            raise EnrichmentError("POOL_SIGNATURE_MISMATCH")
        postcheck(doc, previous, res, versions)
        se_sidecar, se_in = rout.sidecar, _remote_structural_input(rout.sidecar, doc, am)
        seam_tokens = (_REMOTE_JUDGMENT.set({"artifact_signature": _artifact_signature(doc), "judgment": rout.judgment, "carried": rout.carried,
                                             "ratified": list(rout.ratified), "ruleset": rout.provenance.get("ruleset")}),
                       _REMOTE_SCOPE.set(True))
    else:
        seam_tokens = None
        try:
            doc, meta = _engine_assess(res.pool_root, res.client_dir, am, res.domain_dir)
            if doc.get("assessment_state") != "ASSESSED":
                log.warning("assessment: %s %s/%s: el motor no produjo un assessment (%s)", log_label, client, am, (meta or {}).get("errors"))
                raise EnrichmentError("ENGINE_NOT_ASSESSED")
            ma_profile.validate_assessment(doc)
        except EnrichmentError:
            raise
        except ValueError:
            log.exception("assessment: %s %s/%s: perfil inválido", log_label, client, am)
            raise EnrichmentError("INVALID_PROFILE") from None
        except Exception:                               # noqa: BLE001 — traza SOLO al log del servidor
            log.exception("assessment: %s %s/%s: fallo del motor", log_label, client, am)
            raise EnrichmentError("GENERATION_ERROR") from None
        sig = (doc.get("scope") or {}).get("pool_signature") or (meta or {}).get("pool_signature")
        if sig != res.pool_signature:
            raise EnrichmentError("POOL_SIGNATURE_MISMATCH")
        postcheck(doc, previous, res, versions)
        se_sidecar, se_in = _structural_for(meta, doc, am, sig)
    try:
        return _regenerated_envelope(entry, res, versions, previous, doc, meta, sig, se_sidecar, se_in, envelope_hook,
                                     rout.provenance if rout is not None else fallback_prov)
    except RemoteLocalDerivation as exc:                # el camino (p. ej. un gancho de migración) exigiría metodología LOCAL: contingencia explícita
        raise EnrichmentError(str(exc)) from None
    finally:
        if seam_tokens is not None:
            _REMOTE_JUDGMENT.reset(seam_tokens[0])
            _REMOTE_SCOPE.reset(seam_tokens[1])


def _regenerated_envelope(entry: Any, res: Resolution, versions: dict, previous: dict | None, doc: dict, meta: Any, sig: str | None,
                          se_sidecar: dict | None, se_in: dict | None, envelope_hook: Any, provenance: dict | None) -> RegeneratedAssessment:
    """Construcción del sobre candidato de ``_regenerate_core`` (bloque histórico extraído SIN cambios; ``provenance`` solo en REMOTE / fallback)."""
    client, am = res.client, res.terminal_am
    notes: dict = {}
    closure_sig = closure_signature(res)                # vigencia por dependencias: enriquecer/migrar CONSERVA (recalcula) la firma, igual que generate (antes se perdía)
    if envelope_hook is None:
        try:                                            # P0.1: mismo contrato de reemplazo (replay verificado) que generate / publicación
            judgment, carried = judgment_for_replacement(doc, previous, **_se_kw(se_in))
        except ReplacementAbstained as exc:
            raise EnrichmentError(exc.code) from None
        env = _envelope(client, am, status="OK", profile=doc, pool_signature=sig, versions=dict(doc["versions"]), judgment=judgment,
                        domain_classification=_derive_domain_classification(entry, am), business_classification=_derive_business_classification(entry, am),
                        review_evidence=(meta or {}).get("review_evidence"),      # sidecar del MISMO ciclo (no se descarta al enriquecer/regenerar)
                        structural_evidence=se_sidecar, closure_signature=closure_sig)
        env.update(carried)
    else:                                                 # migracion estricta: el gancho decide el Juicio y los derivados hermanos (sin recalificar ni re-derivar a escondidas)
        overrides, notes = envelope_hook(doc, previous, **_se_kw(se_in))
        env = _envelope(client, am, status="OK", profile=doc, pool_signature=sig, versions=dict(doc["versions"]),
                        **{"review_evidence": (meta or {}).get("review_evidence"), "structural_evidence": se_sidecar, "closure_signature": closure_sig, **overrides})   # el gancho puede sobrescribir; por defecto, sidecar del mismo ciclo
    if provenance:                                      # HCA-4/6B: procedencia efectiva (VANHAUS_REMOTE o LOCAL_FALLBACK explícito)
        env["execution_provenance"] = provenance
    if not _envelope_resolves_current(env, res, versions):
        raise EnrichmentError("WOULD_NOT_BE_CURRENT")
    return RegeneratedAssessment(client, am, doc, env, (previous or {}).get("assessment_artifact_signature"), notes,
                                 extensions=(meta or {}).get("evidence_extensions"))


def _readable_previous(previous: dict | None) -> bool:
    return bool(previous is not None and previous.get("status") == "OK" and _valid_profile(previous)
                and previous.get("assessment_schema_version") == ma_profile.ASSESSMENT_SCHEMA_VERSION)


def regenerate_in_memory(entry: Any, required_facts: Iterable[str]) -> RegeneratedAssessment:
    """ENRIQUECIMIENTO: corre el motor canónico sobre la evidencia local actual y VALIDA el resultado, sin escribir nada. Lanza ``EnrichmentError`` (código
    estable) si el registro gobernado actual no es un CURRENT legible, si el motor o la validación fallan, si la firma del pool regenerada difiere de la del
    pool local, si el hecho requerido no aparece o si el registro nuevo no leería CURRENT."""
    required = tuple(required_facts)

    def precondition(previous: dict | None, res: Resolution, versions: dict) -> None:
        if (not _readable_previous(previous) or previous.get("input_pool_signature") != res.pool_signature or previous.get("assessment_versions") != versions):
            raise EnrichmentError("PREVIOUS_NOT_CURRENT")

    def postcheck(doc: dict, previous: dict | None, res: Resolution, versions: dict) -> None:
        if missing_facts(doc, required):
            raise EnrichmentError("ENRICHMENT_MISSING")

    return _regenerate_core(entry, precondition=precondition, postcheck=postcheck, log_label="enriquecimiento")


def closure_identity(profile: dict | None) -> tuple | None:
    """Identidad CANONICA del cierre semantico de un perfil: AM terminal + raiz (objeto y tipo) + CONJUNTO de nombres tecnicos de artefactos del cierre
    (ordenado: el orden incidental de la lista no cuenta). None si el perfil no trae la lista de artefactos (no verificable)."""
    sc = (profile or {}).get("scope") or {}
    arts = sc.get("closure_artifacts")
    if not isinstance(arts, list):
        return None
    return (sc.get("terminal_analytic_model"), sc.get("root_object"), sc.get("root_type"), tuple(sorted({str(a) for a in arts})))


def _without_confidence(profile: dict | None) -> dict | None:
    """Perfil sin la confianza (``summary.confidence`` y ``versions.confidence``): lo ÚNICO que ``evidence_confidence_v3`` puede cambiar."""
    if not isinstance(profile, dict):
        return None
    out = copy.deepcopy(profile)
    (out.get("summary") or {}).pop("confidence", None)
    (out.get("versions") or {}).pop("confidence", None)
    return out


MATERIALIZATION_MIGRATION = "evidence_leaf_materialization_v4"


def _without_materialization(profile: dict | None) -> dict | None:
    """Perfil sin lo UNICO que ``evidence_leaf_materialization_v4`` puede cambiar: ``canonical_evidence.version``, la seccion ``leaf_materialization`` y ``versions.canonical_evidence``."""
    if not isinstance(profile, dict):
        return None
    out = copy.deepcopy(profile)
    ce = out.get("canonical_evidence")
    if isinstance(ce, dict):
        ce.pop(_lme.SECTION_KEY, None)
        ce.pop("version", None)
    (out.get("versions") or {}).pop("canonical_evidence", None)
    return out


HARMONIZATION_MIGRATION = "evidence_harmonization_nested_projection_v5"


def _without_harmonization(profile: dict | None) -> dict | None:
    """Perfil sin lo UNICO que ``evidence_harmonization_nested_projection_v5`` puede cambiar: ``canonical_evidence.version``, ``versions.canonical_evidence``, la seccion
    ``harmonization_contract`` y su resumen derivado en ``naming_evidence.semantic_contract.harmonization_contract``. Todo lo demas debe quedar IDENTICO."""
    if not isinstance(profile, dict):
        return None
    out = copy.deepcopy(profile)
    ce = out.get("canonical_evidence")
    if isinstance(ce, dict):
        ce.pop("harmonization_contract", None)
        ce.pop("version", None)
        sc = ((ce.get("naming_evidence") or {}).get("semantic_contract"))
        if isinstance(sc, dict):
            sc.pop("harmonization_contract", None)
    (out.get("versions") or {}).pop("canonical_evidence", None)
    return out


SOURCE_APPLICATION_API_MIGRATION = "evidence_source_application_api_v6"


def _without_source_application_api(profile: dict | None) -> dict | None:
    """Perfil sin lo UNICO que ``evidence_source_application_api_v6`` puede cambiar: (a) ``canonical_evidence.version``, ``versions.canonical_evidence``, la seccion ``source_contract_classes``
    (clase / base / ``connection_type`` de las hojas reconocidas como contrato de API de aplicacion SAP) y su referencia en ``published_field_lineage.fields[*].frontier_leaves``; y (b) la revision
    ``LAYER_BOUNDARY_REVIEW`` y lo derivado de ella, porque reconocer la fuente como contrato SAP GOBERNADO la SUPRIME (fuente gobernada ⇒ no se pide una frontera de armonizacion intermedia; MISMA
    exencion que ``signals_layer_boundary_v4``, via el conjunto compartido ``GOVERNED_CONTRACT_CLASSES``). Todo lo demas (cobertura, cierre, OTRAS revisiones/observaciones, el resto de la confianza)
    debe quedar IDENTICO; cualquier otra diferencia => ``NON_SOURCE_APPLICATION_API_CONTENT_CHANGED``. (``versions.signals`` NO cambia: el stripeo compartido lo quita de ambos lados sin efecto.)"""
    out = _without_layer_boundary(profile)      # cascada legitima del reconocimiento SOURCE gobernado sobre LAYER_BOUNDARY_REVIEW
    if out is None:
        return None
    ce = out.get("canonical_evidence")
    if isinstance(ce, dict):
        ce.pop("source_contract_classes", None)
        ce.pop("version", None)
        pfl = ce.get("published_field_lineage")
        if isinstance(pfl, dict):
            for f in (pfl.get("fields") or ()):
                if isinstance(f, dict):
                    f.pop("frontier_leaves", None)
    (out.get("versions") or {}).pop("canonical_evidence", None)
    return out


LAYER_BOUNDARY_MIGRATION = "signals_layer_boundary_v4"
_LAYER_BOUNDARY_ID = "LAYER_BOUNDARY_REVIEW"
_LAYER_BOUNDARY_SURFACE = "rule.layer_boundary_review"
_RULE_INPUTS_COMPONENT = "complete_rule_inputs"
_CONTEXT_COUNTERS = ("open_questions", "questions_backed_by_findings", "questions_without_findings", "occurrences")


def _without_layer_boundary(profile: dict | None) -> dict | None:
    """Perfil sin lo UNICO que ``signals_layer_boundary_v4`` puede cambiar: ``versions.signals``, la revision LAYER_BOUNDARY_REVIEW y lo derivado de ella (su resultado de regla y de superficie, su grupo en el area y su pregunta de
    contexto con los contadores de preguntas). Todo lo demas (evidencia, cobertura, cierre, confianza, las OTRAS revisiones/observaciones) debe quedar IDENTICO."""
    if not isinstance(profile, dict):
        return None
    out = copy.deepcopy(profile)
    (out.get("versions") or {}).pop("signals", None)
    out["review_required"] = [r for r in out.get("review_required") or [] if r.get("id") != _LAYER_BOUNDARY_ID]
    out["rule_results"] = [r for r in out.get("rule_results") or [] if r.get("rule") != _LAYER_BOUNDARY_ID]
    for area in out.get("areas") or []:
        area["finding_groups"] = [g for g in area.get("finding_groups") or [] if g != _LAYER_BOUNDARY_ID]
    for surface in out.get("surfaces") or []:                       # la superficie de la regla conserva su evaluabilidad; solo su RESULTADO (hallazgos) deriva de la revision
        if surface.get("surface_id") == _LAYER_BOUNDARY_SURFACE:
            surface.pop("finding_count", None)
            surface.pop("rule_result", None)
    ctx = (out.get("summary") or {}).get("context_required")
    if isinstance(ctx, dict):
        ctx["questions"] = [q for q in ctx.get("questions") or [] if q.get("id") != _LAYER_BOUNDARY_ID]
        for k in _CONTEXT_COUNTERS:
            ctx.pop(k, None)
    for lim in out.get("evidence_limitations") or []:               # el titulo de la limitacion de la regla copia el de la revision (texto actualizado)
        if lim.get("surface_id") == _LAYER_BOUNDARY_SURFACE:
            lim.pop("title", None)
    conf = (out.get("summary") or {}).get("confidence")             # la parte de «insumos completos de las reglas» de la confianza se deriva del RESULTADO de cada regla (ver ``_check_layer_boundary_delta``)
    if isinstance(conf, dict):
        for c in conf.get("components") or []:
            if c.get("id") == _RULE_INPUTS_COMPONENT:
                for k in ("value", "summary", "level"):
                    c.pop(k, None)
    return out


def _rule_conclusion_share(profile: dict | None) -> float | None:
    """Parte de las conclusiones de reglas (PATTERN_FOUND / ASSESSED_ABSENCE) alcanzadas con insumos completamente evaluados: MISMA definicion que el factor ``complete_rule_inputs`` de la confianza."""
    surfaces = [s for s in (profile or {}).get("surfaces") or [] if s.get("kind") == "RULE_EVALUATION" and s.get("rule_result") in ("PATTERN_FOUND", "ASSESSED_ABSENCE")]
    return round(sum(1 for s in surfaces if s.get("assessability") == "ASSESSED") / len(surfaces), 4) if surfaces else None


def _rule_inputs_component_value(profile: dict | None) -> Any:
    comp = next((c for c in ((profile or {}).get("summary") or {}).get("confidence", {}).get("components") or [] if c.get("id") == _RULE_INPUTS_COMPONENT), None)
    return None if comp is None else comp.get("value")


def _check_layer_boundary_delta(new: dict, old: dict | None) -> None:
    """Postcondicion de ``signals_layer_boundary_v4`` sobre el perfil candidato: (1) la confianza (nivel, eje, limitacion principal) NO cambia (un cambio de nivel es una decision humana: ``CONFIDENCE_LEVEL_CHANGED``);
    (2) todo el perfil salvo la revision y lo derivado de ella queda identico; (3) el unico movimiento permitido en la confianza (la parte de «insumos completos de las reglas») debe estar EXPLICADO por los
    resultados de regla del PROPIO perfil (viejo y nuevo): se recalcula desde sus superficies y debe coincidir. Cualquier otra cosa => ``NON_LAYER_BOUNDARY_CONTENT_CHANGED``."""
    head = lambda p: {k: ((p.get("summary") or {}).get("confidence") or {}).get(k) for k in ("level", "driver", "main_limitation")}      # noqa: E731
    if old is None or head(new) != head(old):
        raise EnrichmentError("CONFIDENCE_LEVEL_CHANGED")
    if _without_layer_boundary(new) != _without_layer_boundary(old):
        raise EnrichmentError("NON_LAYER_BOUNDARY_CONTENT_CHANGED")
    for prof in (new, old):
        share = _rule_conclusion_share(prof)
        if share is not None and round(float(_rule_inputs_component_value(prof) or 0), 4) != share:
            raise EnrichmentError("NON_LAYER_BOUNDARY_CONTENT_CHANGED")

def migration_postcheck(name: str, doc: dict, previous: dict | None, versions: dict) -> None:
    """Postcondiciones de la migracion de evidencia ``name`` sobre el candidato regenerado (todas ANTES de escribir)."""
    m = EVIDENCE_MIGRATIONS[name]
    if doc.get("versions") != versions:
        raise EnrichmentError("CANDIDATE_VERSIONS_NOT_CURRENT")
    if any(doc["versions"].get(k) != versions.get(k) or versions.get(k) is None for k in m.target_keys):
        raise EnrichmentError("CANDIDATE_TARGET_VERSIONS_MISMATCH")
    ce = doc.get("canonical_evidence")                   # por CONTENIDO (no por nombres de hecho en fact_index)
    if not isinstance(ce, dict):
        raise EnrichmentError("CANONICAL_EVIDENCE_MISSING")
    try:
        ma_profile.validate_canonical_evidence(ce)
    except ValueError:
        raise EnrichmentError("CANONICAL_EVIDENCE_INVALID") from None
    old_scope = (previous or {}).get("profile_json", {}).get("scope") or {}
    new_scope = doc.get("scope") or {}
    if old_scope.get("terminal_analytic_model") != new_scope.get("terminal_analytic_model") or old_scope.get("root_object") != new_scope.get("root_object"):
        raise EnrichmentError("TERMINAL_AM_CHANGED")
    old_closure, new_closure = closure_identity((previous or {}).get("profile_json")), closure_identity(doc)
    if old_closure is None or new_closure is None:
        raise EnrichmentError("CLOSURE_NOT_VERIFIABLE")
    if m.closure_policy == CLOSURE_EQUAL:
        if old_closure != new_closure:                   # misma entrada + migracion de solo evidencia NO puede cambiar el cierre semantico
            raise EnrichmentError("CLOSURE_DRIFT")
        if name == "evidence_confidence_v3" and _without_confidence(doc) != _without_confidence((previous or {}).get("profile_json")):
            raise EnrichmentError("NON_CONFIDENCE_CONTENT_CHANGED")      # solo la confianza puede cambiar: evidencia, cobertura, areas y hallazgos quedan IDENTICOS
        if name == MATERIALIZATION_MIGRATION and _without_materialization(doc) != _without_materialization((previous or {}).get("profile_json")):
            raise EnrichmentError("NON_MATERIALIZATION_CONTENT_CHANGED")  # mismo Assessment metodologico: solo version + seccion nueva pueden diferir
        if name == HARMONIZATION_MIGRATION and _without_harmonization(doc) != _without_harmonization((previous or {}).get("profile_json")):
            raise EnrichmentError("NON_HARMONIZATION_CONTENT_CHANGED")   # solo el contrato de Armonizacion (y su resumen) puede cambiar
        if name == SOURCE_APPLICATION_API_MIGRATION and _without_source_application_api(doc) != _without_source_application_api((previous or {}).get("profile_json")):
            raise EnrichmentError("NON_SOURCE_APPLICATION_API_CONTENT_CHANGED")   # solo la clase de contrato de fuente SAPSF (y su referencia en el linaje publicado) puede cambiar
        if name == LAYER_BOUNDARY_MIGRATION:
            _check_layer_boundary_delta(doc, (previous or {}).get("profile_json"))      # solo la revision LAYER_BOUNDARY_REVIEW (y lo derivado de ella) puede diferir; la confianza no cambia de nivel
        return
    _check_targeted_closure_expansion(old_closure, new_closure, doc)


def closure_delta(old: tuple | None, new: tuple | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(agregados, quitados) entre dos identidades de cierre (conjuntos de artefactos)."""
    o, n = set(old[3]) if old else set(), set(new[3]) if new else set()
    return tuple(sorted(n - o)), tuple(sorted(o - n))


def _check_targeted_closure_expansion(old: tuple, new: tuple, doc: dict) -> None:
    """TARGETED_CLOSURE_EXPANSION: el cierre puede CRECER solo si TODA la diferencia se atribuye CAUSALMENTE a la correccion aprobada (un target de flujo que Modeling
    ya leia en el mismo pool y que la clasificacion previa excluia). Cualquier otra diferencia es ``CLOSURE_DRIFT`` (cero escrituras). No debilita la regla global."""
    if old[:3] != new[:3]:
        raise EnrichmentError("CLOSURE_DRIFT")                                  # identidad de la raiz estable (AM terminal, objeto raiz, tipo)
    added, removed = closure_delta(old, new)
    if removed:
        raise EnrichmentError("CLOSURE_DRIFT")                                  # el cierre viejo debe ser un subconjunto del nuevo: nada desaparece
    if not added:
        return
    pc = ((doc.get("canonical_evidence") or {}).get("closure") or {}).get("plane_context") or {}
    members = {m["artifact"]: m for m in pc.get("flow_produced_members") or []}
    flows = {f["flow_name"] for f in ((doc.get("canonical_evidence") or {}).get("processing_flow_properties") or {}).get("flows") or []}
    old_set = set(old[3])
    if pc.get("loader_file_flag_closure_size") != len(old_set) or set(pc.get("added_vs_loader_file_flag") or []) != set(added) or pc.get("removed_vs_loader_file_flag"):
        raise EnrichmentError("CLOSURE_DRIFT")                                  # la politica previa reproducida debe dar EXACTAMENTE el cierre guardado
    for a in added:
        m = members.get(a)
        if (m is None or a in flows or m.get("excluded_before") != "LOADER_FILE_FLAG" or m.get("loader_file_flag") is not True or m.get("semantic_providers")
                or not (set(m.get("semantic_consumers") or []) & old_set)):
            raise EnrichmentError("CLOSURE_DRIFT")                              # no es un target de flujo leido por Modeling / es un flujo / no es hoja / no estaba referenciado


# ═══════════════════════════ v4.C: migracion de la seccion `leaf_materialization` — pool, referencias y revalidacion del Juicio ═══════════════════════════
def _pool_resolver(pool_root: Path | None):
    """Resuelve una referencia (ruta RELATIVA al pool) a su JSON; ``None`` si el archivo ya no existe o no se puede leer. Solo LECTURA; nunca sale de la raiz del pool."""
    def resolve(rel: str) -> Any:
        if pool_root is None:
            return None
        try:
            p = (pool_root / rel).resolve()
            if not _is_within(p, pool_root.resolve()) or not p.is_file():
                return None
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    return resolve


def _materialization_postcheck(doc: dict, res: Resolution) -> None:
    """Antes de escribir NADA: la seccion nueva debe estar EVALUADA sobre el pool LOCAL (misma firma), sin limitaciones de referencia, y TODA referencia debe resolverse contra
    la fuente (recuperable y con el mismo hash). Cualquier falla => abstencion (``EnrichmentError``): el perfil anterior queda intacto; no se reconstruye evidencia desde otras fuentes."""
    sec = ((doc.get("canonical_evidence") or {}).get(_lme.SECTION_KEY))
    if not isinstance(sec, dict):
        raise EnrichmentError("MATERIALIZATION_SECTION_MISSING")
    if sec.get("evaluation_state") != _lme.EVALUATED:
        raise EnrichmentError("MATERIALIZATION_NOT_EVALUATED")
    csn = (sec.get("derivation_inputs") or {}).get("csn") or {}
    if not csn.get("provided"):
        raise EnrichmentError("MATERIALIZATION_CSN_NOT_PROVIDED")
    if csn.get("pool_signature") != res.pool_signature:
        raise EnrichmentError("MATERIALIZATION_POOL_SIGNATURE_MISMATCH")
    if _lme.LIM_REFERENCE_UNAVAILABLE in (csn.get("limitations") or ()):
        raise EnrichmentError("MATERIALIZATION_REFERENCES_INCOMPLETE")
    audit = _lme.audit_section(sec, _pool_resolver(res.pool_root))
    if audit["has_unrecoverable"]:
        raise EnrichmentError("MATERIALIZATION_SOURCE_NOT_RECOVERABLE")
    if audit["references"] and not audit["all_verified"]:
        raise EnrichmentError("MATERIALIZATION_REFERENCE_UNRESOLVED")


# Juicio persistido y cambio de ``profile_signature``: el Juicio de un sobre lleva la firma del perfil que evaluo (``source_assessment``) y su propia ``output_signature``; al migrar el perfil
# (v3 -> v4) esas dos claves cambian aunque la metodologia NO. Estrategia: REVALIDAR, no recalificar. La parte metodologica (todo salvo las claves de enlace al perfil) del Juicio nuevo, derivado
# por el MISMO motor v2, debe ser IDENTICA a la del Juicio persistido; solo entonces se reconoce la nueva firma. Si difiere en algo, NO se reescribe (divergencia: decision humana).
JUDGMENT_PROFILE_BINDING_KEYS = ("source_assessment", "output_signature")
JDG_SIGNATURE_REBOUND, JDG_METHODOLOGY_DIVERGED = "judgment_signature_rebound", "judgment_methodology_diverged"


def judgment_methodology(judgment: dict | None) -> dict | None:
    """La parte METODOLOGICA del Juicio (nivel, estado, cierre, fortalezas, razones, revisiones, limitaciones, calificadores, CTA, evidencia de apoyo...): todo salvo el enlace al perfil evaluado."""
    if not isinstance(judgment, dict):
        return None
    return {k: v for k, v in judgment.items() if k not in JUDGMENT_PROFILE_BINDING_KEYS}


def judgment_methodology_diff(previous: dict | None, fresh: dict | None) -> list[str]:
    """Claves de la parte metodologica que difieren entre dos Juicios (vacio = misma metodologia)."""
    a, b = judgment_methodology(previous) or {}, judgment_methodology(fresh) or {}
    return sorted(k for k in set(a) | set(b) if _judgment_signature(a.get(k)) != _judgment_signature(b.get(k)))


def revalidate_judgment(previous: dict | None, profile: dict | None, structural: dict | None = None) -> tuple[str, dict | None]:
    """(accion, Juicio a persistir). NO recalifica: ``judgment_current`` (identico), ``judgment_signature_rebound`` (misma metodologia, nueva firma de perfil: se persiste el Juicio fresco),
    ``judgment_methodology_diverged`` (la metodologia difiere: NO se reescribe), ``judgment_missing`` (no hay Juicio: no se crea aqui; es ``--backfill-judgment``),
    ``judgment_version_stale`` (contrato de Juicio anterior: se conserva tal cual; es ``--backfill-judgment``) y ``no_profile``."""
    if profile is None:
        return JDG_NO_PROFILE, previous
    if previous is None:
        return JDG_MISSING, None
    if not judgment_is_current_version(previous):
        return JDG_VERSION_STALE, previous
    from webapp.services import judgment_decisions as jd
    fresh = _derive_judgment(profile, jd.consumed(previous), **_se_kw(structural))                   # REPLAY de las MISMAS decisiones que consumio el Juicio previo (revalidar no recalifica ni relee el registro)
    if judgment_methodology_diff(previous, fresh):
        return JDG_METHODOLOGY_DIVERGED, None
    return (JDG_CURRENT if _judgment_signature(previous) == _judgment_signature(fresh) else JDG_SIGNATURE_REBOUND), fresh


def classify_judgment_revalidation(env: dict) -> tuple[str, dict | None]:
    """Clasificacion de un sobre gobernado para el operador ``--revalidate-judgment`` (ver ``revalidate_judgment``)."""
    return revalidate_judgment(env.get("judgment"), env.get("profile_json"), **_se_kw(structural_input(env)))


JUDGMENT_REVALIDATING_MIGRATIONS = frozenset({MATERIALIZATION_MIGRATION, LAYER_BOUNDARY_MIGRATION})      # migraciones que NO recalifican: revalidan el Juicio (misma metodologia, nueva firma de perfil)
JUDGMENT_REDERIVING_MIGRATIONS = frozenset({HARMONIZATION_MIGRATION, SOURCE_APPLICATION_API_MIGRATION})  # migraciones de canonical_evidence que RE-DERIVAN el Juicio (pueden cambiar nivel) con replay de ratificaciones; mismo hook


def _materialization_envelope_hook(doc: dict, previous: dict | None, structural: dict | None = None) -> tuple[dict, dict]:
    """Sobre candidato de una migracion que REVALIDA el Juicio (``evidence_leaf_materialization_v4``, ``signals_layer_boundary_v4``): el Juicio se REVALIDA (misma metodologia, nueva firma) o la migracion se abstiene; los derivados HERMANOS (clasificacion de
    dominio y de negocio) se conservan tal cual (no son parte de esta migracion y no dependen del perfil)."""
    prev = previous or {}
    action, judgment = revalidate_judgment(prev.get("judgment"), doc, **_se_kw(structural))
    if action == JDG_METHODOLOGY_DIVERGED:
        raise EnrichmentError("JUDGMENT_METHODOLOGY_DIVERGED")
    return ({"judgment": judgment, "domain_classification": prev.get("domain_classification"), "business_classification": prev.get("business_classification")},
            {"judgment_action": action, "previous_judgment_level": (prev.get("judgment") or {}).get("level"), "new_judgment_level": (judgment or {}).get("level")})


def _harmonization_envelope_hook(doc: dict, previous: dict | None, structural: dict | None = None) -> tuple[dict, dict]:
    """Sobre candidato de ``evidence_harmonization_nested_projection_v5``: la EVIDENCIA de Armonizacion cambia, asi que el Juicio se RE-DERIVA con el motor vigente y las MISMAS
    ratificaciones que consumio el Juicio anterior (replay: no se relee el registro ni se agregan decisiones). Si alguna deja de aplicarse, la migracion se ABSTIENE (las ratificaciones
    siguen sus propias reglas de vigencia por el flujo gobernado). Los derivados hermanos (dominio, negocio) se conservan tal cual. El cambio de nivel se informa en las notas y el
    resultado PROYECTADO (``ANTERIOR->NUEVO`` nivel/regla) viaja en ``judgment_action``, que ENTRA al digest del plan firmado (mismo criterio que ``--regenerate-selected``): un Juicio derivado
    con una interpretacion distinta bajo el MISMO ruleset no puede aplicarse sin que el aprobador haya firmado ese cambio exacto."""
    from webapp.services import judgment_decisions as jd
    prev = previous or {}
    replay = jd.consumed(prev.get("judgment"))
    fresh = _derive_judgment(doc, replay, **_se_kw(structural))
    if fresh is None or jd.lost_decisions(prev.get("judgment"), fresh):
        raise EnrichmentError("RATIFICATION_NOT_REAPPLIED")
    old = prev.get("judgment") or {}
    same = old.get("output_signature") == fresh.get("output_signature")
    return ({"judgment": fresh, "domain_classification": prev.get("domain_classification"), "business_classification": prev.get("business_classification")},
            {"judgment_action": f"{'judgment_current' if same else 'judgment_rederived'}:{old.get('level') or 'ND'}/{old.get('level_rule')}->{fresh.get('level') or 'ND'}/{fresh.get('level_rule')}",
             "previous_judgment_status": old.get("status"),
             "previous_judgment_level": old.get("level"), "previous_judgment_rule": old.get("level_rule"), "new_judgment_status": fresh.get("status"),
             "new_judgment_level": fresh.get("level"), "new_judgment_rule": fresh.get("level_rule")})


def regenerate_stale_evidence(entry: Any, migration: str) -> RegeneratedAssessment:
    """MIGRACION DE EVIDENCIA: regenera en MEMORIA un assessment gobernado STALE VERSION_ONLY cubierto por ``migration`` (registro ``EVIDENCE_MIGRATIONS``).
    Misma disciplina que el enriquecimiento (mismo nucleo): sin escrituras, sin Datasphere, sin OAuth, sin ``restore()``; cualquier fallo conserva el registro
    previo. Lanza ``EnrichmentError`` con codigo estable."""
    def precondition(previous: dict | None, res: Resolution, versions: dict) -> None:
        if not _readable_previous(previous):
            raise EnrichmentError("PREVIOUS_NOT_READABLE")
        cur = classify_currentness(previous.get("input_pool_signature"), previous.get("assessment_versions"), res.pool_signature, versions)
        stale_targeted = cur.state == STALE and cur.reason == STALE_VERSION_ONLY and cur.targeted == migration
        if not stale_targeted and not (cur.state == CURRENT and cur.pending_migration == migration):
            raise EnrichmentError("PREVIOUS_NOT_TARGETED_VERSION_ONLY_STALE")

    def postcheck(doc: dict, previous: dict | None, res: Resolution, versions: dict) -> None:
        migration_postcheck(migration, doc, previous, versions)
        if migration == MATERIALIZATION_MIGRATION:
            _materialization_postcheck(doc, res)

    return _regenerate_core(entry, precondition=precondition, log_label=f"migración {migration}", postcheck=postcheck,
                            envelope_hook=(_materialization_envelope_hook if migration in JUDGMENT_REVALIDATING_MIGRATIONS
                                           else _harmonization_envelope_hook if migration in JUDGMENT_REDERIVING_MIGRATIONS else None))


def regenerate_current_evidence(entry: Any, snapshot: Any = None, *, _derive: Any = None) -> RegeneratedAssessment:
    """REGENERACION SELECTIVA de un assessment gobernado CURRENT cuya EVIDENCIA quedo atras de una correccion del motor que NO cambia ``assessment_versions`` (p. ej. el parser de B5.6).
    Mismo nucleo seguro que el resto de las regeneraciones controladas (en MEMORIA, sin Datasphere/OAuth/``restore()``, sin escribir). Exige: registro previo legible y CURRENT (misma firma de pool y
    mismo bloque de versiones), Juicio previo en el contrato vigente y MISMO cierre semantico (AM terminal, raiz y conjunto de artefactos; si cambia => ``CLOSURE_DRIFT``). El Juicio se RE-DERIVA con
    el motor vigente y la instantanea de decisiones ``snapshot`` (``None`` = sin decisiones); la clasificacion de dominio y de negocio (derivados hermanos) se conservan tal cual.
    ``_derive`` (interno): ``(doc, previous) -> (Juicio, claves hermanas)``; por defecto la instantánea (semántica del CLI firmado, sin cambios). Ver ``regenerate_current_evidence_replay``."""
    from webapp.services import judgment_decisions as jd
    snap = snapshot if snapshot is not None else jd.empty_snapshot()
    derive = _derive or (lambda doc, prev, structural=None: (jd.derive(doc, str((prev or {}).get("client") or ""), snap, **_se_ev(structural))[0], {}))
    carried_out: dict = {}

    def precondition(previous: dict | None, res: Resolution, versions: dict) -> None:
        if (not _readable_previous(previous) or previous.get("input_pool_signature") != res.pool_signature or previous.get("assessment_versions") != versions):
            raise EnrichmentError("PREVIOUS_NOT_CURRENT")
        if not judgment_is_current_version(previous.get("judgment")):
            raise EnrichmentError("PREVIOUS_JUDGMENT_NOT_CURRENT")

    def postcheck(doc: dict, previous: dict | None, res: Resolution, versions: dict) -> None:
        old_id, new_id = closure_identity((previous or {}).get("profile_json")), closure_identity(doc)
        if old_id is None or new_id != old_id:
            raise EnrichmentError("CLOSURE_DRIFT")

    def hook(doc: dict, previous: dict | None, structural: dict | None = None) -> tuple[dict, dict]:
        prev = previous or {}
        fresh, carried = derive(doc, prev, **_se_kw(structural))
        carried_out.update(carried)
        return ({"judgment": fresh, "domain_classification": prev.get("domain_classification"), "business_classification": prev.get("business_classification")},
                {"previous_judgment_level": (prev.get("judgment") or {}).get("level"), "previous_judgment_rule": (prev.get("judgment") or {}).get("level_rule"),
                 "new_judgment_level": (fresh or {}).get("level"), "new_judgment_rule": (fresh or {}).get("level_rule"),
                 "judgment_action": "judgment_current" if (prev.get("judgment") or {}).get("output_signature") == (fresh or {}).get("output_signature") else "judgment_rederived"})

    cand = _regenerate_core(entry, precondition=precondition, log_label="regeneración selectiva", postcheck=postcheck, envelope_hook=hook)
    cand.envelope.update(carried_out)
    return cand


# ─── Variantes para la ACTUALIZACIÓN GOBERNADA desde el Hub (PR #320): mismo núcleo, Juicio por replay VERIFICADO (contrato P0.1, ``judgment_for_replacement``) ───
# El CLI firmado conserva su semántica (``--decisions registry|none`` → instantánea explícita). El Hub NO tiene instantánea: reaplica SOLO las decisiones que el Juicio
# vigente consumió, reverificadas contra la evidencia nueva y el registro (revocación / reemplazo), o se ABSTIENE (``EnrichmentError`` → ABSTAINED, sin escribir).
# Ambas se llaman en el dry-run Y otra vez en la ejecución asegurada justo antes de escribir (el plan se recalcula): la revalidación no confía en el preview.
def _replay_judgment(doc: dict, previous: dict | None, structural: dict | None = None) -> tuple[dict | None, dict]:
    try:
        return judgment_for_replacement(doc, previous, **_se_kw(structural))
    except ReplacementAbstained as exc:
        raise EnrichmentError(exc.code) from None


def regenerate_current_evidence_replay(entry: Any, _snapshot: Any = None) -> RegeneratedAssessment:
    """``regenerate_current_evidence`` con el Juicio por replay verificado (ignora la instantánea: el Hub no descubre decisiones)."""
    return regenerate_current_evidence(entry, _derive=_replay_judgment)


def regenerate_stale_evidence_replay(entry: Any, migration: str) -> RegeneratedAssessment:
    """``regenerate_stale_evidence`` SIN cambiar sus ganchos (semántica de la migración firmada) + verificación P0.1 del candidato: las decisiones consumidas
    siguen vigentes y con la misma evidencia, y el Juicio del gancho coincide EXACTAMENTE con el replay verificado (si no, ``REPLAY_INCOHERENT``)."""
    cand = regenerate_stale_evidence(entry, migration)
    if (cand.envelope.get("execution_provenance") or {}).get("executor") == "VANHAUS_REMOTE":
        # HCA-4/6B: el Juicio del candidato ES el replay verificado que ejecutó VanHaus (la costura solo admite esa derivación exacta): coherente por
        # construcción, sin re-derivar LOCALMENTE. Se conservan las claves hermanas igual que el replay.
        prev = _load_envelope(cand.client, cand.terminal_am) or {}
        cand.envelope.update({k: prev[k] for k in _SIBLINGS_CARRIED if prev.get(k) is not None})
        return cand
    judgment, carried = _replay_judgment(cand.profile, _load_envelope(cand.client, cand.terminal_am), **_se_kw(structural_input(cand.envelope)))
    if (judgment or {}).get("output_signature") != (cand.envelope.get("judgment") or {}).get("output_signature"):
        raise EnrichmentError("REPLAY_INCOHERENT")
    cand.envelope.update(carried)
    return cand


def commit_stale_migration(candidate: RegeneratedAssessment) -> str:
    """Escribe el candidato de una migracion por el MISMO camino seguro (``commit_regenerated``), pero reverifica antes que el registro gobernado siga siendo el
    que se regenero (p. ej. alguien lo regenero por la UI durante la ventana STALE): si cambio, NO se pisa (``PREVIOUS_CHANGED_DURING_RUN``)."""
    current = _load_envelope(candidate.client, candidate.terminal_am)
    if current is None or current.get("assessment_artifact_signature") != candidate.previous_signature:
        raise EnrichmentError("PREVIOUS_CHANGED_DURING_RUN")
    return commit_regenerated(candidate)


def commit_regenerated(candidate: RegeneratedAssessment) -> str:
    """Reemplaza el registro gobernado de la MISMA llave por el candidato ya validado, por el camino canónico ``_store_envelope`` (archivo atómico +
    write-through a Spaces). Devuelve ``remote`` | ``local`` | ``memory``. Si queda solo en memoria (disco no escribible) el registro previo sigue siendo
    el vigente y la copia en memoria se RESTAURA: no queda un perfil nuevo que nadie podría persistir."""
    key = _key(candidate.client, candidate.terminal_am)
    with _cache_lock:
        previous = _memory.get(key)
    durable = _store_envelope(candidate.envelope)
    if durable == DURABLE_MEMORY:
        with _cache_lock:
            if previous is not None:
                _memory[key] = previous
            else:
                _memory.pop(key, None)
    return durable


def retry_remote_persistence(client: str, am: str) -> bool:
    """Reintento EXPLÍCITO del PUT remoto del registro gobernado (``remote_store.push_path``, la misma API del write-through). True solo si el PUT
    quedó confirmado. No borra ni toca nada remoto si falla."""
    path = governed_path(client, am)
    return bool(path is not None and path.is_file() and remote_store.enabled() and remote_store.push_path(path))


REMOTE_CONFIRMED, REMOTE_PENDING, REMOTE_UNVERIFIABLE = "confirmed", "pending", "unverifiable"


def verify_remote_durability(client: str, am: str) -> str:
    """¿El registro gobernado local YA es el objeto remoto? Verificación por BYTES EXACTOS (``remote_store.read_object_bytes``, lectura pura: no escribe
    ni restaura nada). ``confirmed`` = el objeto remoto es idéntico al archivo local; ``pending`` = ausente o distinto (el local aún no se subió);
    ``unverifiable`` = no se pudo determinar (Spaces deshabilitado, GET irresoluble o archivo local ausente): se trata como NO confirmado.
    Es lo que permite que la seguridad del reinicio sobreviva entre invocaciones del CLI: un perfil local-pero-no-remoto sigue bloqueando."""
    path = governed_path(client, am)
    if path is None or not path.is_file():
        return REMOTE_UNVERIFIABLE
    try:
        remote = remote_store.read_object_bytes(path)
        local = path.read_bytes()
    except (remote_store.RemoteReadError, OSError):
        return REMOTE_UNVERIFIABLE
    if remote is None:
        return REMOTE_PENDING
    return REMOTE_CONFIRMED if remote == local else REMOTE_PENDING


# ═══════════════════════════ exportaciones ═══════════════════════════
def export_json(status: AssessmentStatus) -> str:
    """El perfil canónico validado exacto que usa el UI."""
    return ma_profile.canonical_assessment_json(status.profile)


def export_markdown(status: AssessmentStatus) -> str:
    """Resultado exacto de ``render_markdown(perfil)``; la webapp no mantiene otra plantilla de Markdown."""
    return render_markdown(status.profile)


def export_filename(status: AssessmentStatus, ext: str) -> str:
    return ma_paths.profile_filename(status.terminal_am or "assessment", ext)
