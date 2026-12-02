"""Configuración de adopción de VanHaus por CAPACIDAD (HCA-1). Solo lectura de configuración en memoria: sin I/O, sin red, sin importar el cliente.

Capacidades y modos:
  * Assessment: ``VANHAUS_ASSESSMENT_MODE`` (vigente desde API-3.1) + ``VANHAUS_ASSESSMENT_PATHS`` (nuevo; caminos ``AD_HOC`` / ``GOVERNED``).
  * Catalog:    ``VANHAUS_CATALOG_MODE`` (nuevo).
  Modos: vacío / ``LOCAL`` (por defecto) · ``SHADOW`` (comparación) · ``REMOTE`` (HCA-4/6: SOLO Assessment GOVERNED y SOLO con ``VANHAUS_REMOTE_CLIENTS``
  no vacía — autorización expresa por cliente —; en cualquier otro caso ``REMOTE`` resuelve a ``LOCAL``). Fuera de ese caso el modo efectivo es ``LOCAL`` o
  ``SHADOW``: ``REMOTE`` no habilitado y cualquier valor inválido resuelven a ``LOCAL`` (sin tráfico remoto) con un WARNING explícito, UNA vez por valor: comportamiento
  seguro y nunca silencioso. Activación independiente por capacidad (rollback por capacidad, sin despliegue).
  ``VANHAUS_ASSESSMENT_PATHS`` vacío = ``AD_HOC`` (compatibilidad API-3.1). Un valor inválido deja Assessment en LOCAL (sin tráfico) con WARNING.
  ``GOVERNED`` activa el hook SHADOW GOVERNED de ``assessment_service.generate`` (HCA-3.1); el Catalog no tiene hook en esta capacidad.

Selección técnica ≠ autorización de datos: ``VANHAUS_SHADOW_CLIENTS`` es una SELECCIÓN TÉCNICA de casos sintéticos/controlados para comparar. NO es
autorización de transferencia de datos reales; esa autorización es institucional, explícita y está DIFERIDA (no existe todavía en configuración).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import config

log = logging.getLogger(__name__)

LOCAL, SHADOW, REMOTE = "LOCAL", "SHADOW", "REMOTE"
AD_HOC, GOVERNED = "AD_HOC", "GOVERNED"
ASSESSMENT, CATALOG = "assessment", "catalog"
_MODES = frozenset({"", LOCAL, SHADOW, REMOTE})
_PATHS = frozenset({AD_HOC, GOVERNED})
DEFAULT_PATHS = frozenset({AD_HOC})                       # compatibilidad: API-3.1 solo comparaba AD_HOC

_warned: set[tuple[str, str]] = set()
_warned_lock = threading.Lock()


def _warn_once(variable: str, value: str, message: str) -> None:
    """WARNING explícito y NO repetitivo (una vez por variable y valor en el proceso). Nunca incluye credenciales (solo variables de modo)."""
    key = (variable, value)
    with _warned_lock:
        if key in _warned:
            return
        _warned.add(key)
    log.warning("vanhaus_adoption %s=%r: %s", variable, value, message)


def reset_warnings() -> None:
    """Solo pruebas: olvida los WARNING emitidos."""
    with _warned_lock:
        _warned.clear()


@dataclass(frozen=True)
class CapabilityMode:
    capability: str
    declared: str                 # valor normalizado leído
    effective: str                # LOCAL | SHADOW
    problem: str | None           # REMOTE_NOT_AUTHORIZED | MODE_INVALID | PATHS_INVALID | None


def _mode(variable: str, raw: str | None, capability: str) -> CapabilityMode:
    declared = (raw or "").strip().upper()
    if declared not in _MODES:
        _warn_once(variable, declared, "modo inválido; se usa LOCAL (sin contacto con VanHaus)")
        return CapabilityMode(capability, declared, LOCAL, "MODE_INVALID")
    if declared == REMOTE:
        _warn_once(variable, declared, "REMOTE no está autorizado en esta etapa; se usa LOCAL (sin contacto con VanHaus)")
        return CapabilityMode(capability, declared, LOCAL, "REMOTE_NOT_AUTHORIZED")
    return CapabilityMode(capability, declared, SHADOW if declared == SHADOW else LOCAL, None)


def assessment_paths() -> tuple[frozenset[str] | None, str | None]:
    """(caminos declarados, None) o (None, 'PATHS_INVALID'). Separadores: coma o punto y coma; vacío ⇒ ``AD_HOC``."""
    raw = (getattr(config, "VANHAUS_ASSESSMENT_PATHS", "") or "").strip().upper()
    tokens = [t.strip() for t in raw.replace(";", ",").split(",") if t.strip()]
    if not tokens:
        return DEFAULT_PATHS, None
    if any(t not in _PATHS for t in tokens):
        _warn_once("VANHAUS_ASSESSMENT_PATHS", raw, "caminos inválidos (admitidos: AD_HOC, GOVERNED); Assessment queda en LOCAL")
        return None, "PATHS_INVALID"
    return frozenset(tokens), None


def assessment_mode() -> CapabilityMode:
    declared = (config.VANHAUS_ASSESSMENT_MODE or "").strip().upper()
    if declared == REMOTE and remote_authorized_clients():                     # HCA-4/6: REMOTE controlado (solo GOVERNED, clientes autorizados)
        paths, problem = assessment_paths()
        if problem:
            return CapabilityMode(ASSESSMENT, declared, LOCAL, problem)
        return CapabilityMode(ASSESSMENT, declared, REMOTE, None)               # HCA-4/6B: AD_HOC y GOVERNED (según VANHAUS_ASSESSMENT_PATHS)
    m = _mode("VANHAUS_ASSESSMENT_MODE", config.VANHAUS_ASSESSMENT_MODE, ASSESSMENT)
    if m.effective == SHADOW:
        _paths, problem = assessment_paths()
        if problem:
            return CapabilityMode(ASSESSMENT, m.declared, LOCAL, problem)
    return m


def catalog_mode() -> CapabilityMode:
    """Modo de Catalog. En HCA-1 se LEE y valida; ningún circuito del Catálogo lo consume todavía (HCA-2)."""
    raw = getattr(config, "VANHAUS_CATALOG_MODE", "")
    if (raw or "").strip().upper() == REMOTE and remote_authorized_clients():   # HCA-4/6B: Catalog REMOTE controlado
        return CapabilityMode(CATALOG, REMOTE, REMOTE, None)
    return _mode("VANHAUS_CATALOG_MODE", raw, CATALOG)


def assessment_path_shadow(path: str) -> bool:
    """¿SHADOW efectivo de Assessment para ``path``? (solo configuración; la selección técnica de clientes se evalúa aparte)."""
    m = assessment_mode()
    if m.effective != SHADOW:
        return False
    paths, _problem = assessment_paths()
    return bool(paths) and path in paths


def remote_authorized_clients() -> frozenset[str]:
    """Allowlist de AUTORIZACIÓN REMOTE (``VANHAUS_REMOTE_CLIENTS``): clientes cuya evidencia el owner autorizó EXPRESAMENTE a ejecutarse en VanHaus.
    Distinta de la selección técnica de SHADOW. Vacía (por defecto) ⇒ REMOTE no habilitado (se usa LOCAL con WARNING)."""
    raw = getattr(config, "VANHAUS_REMOTE_CLIENTS", "") or ""
    return frozenset(x.strip() for x in raw.replace(";", ",").split(",") if x.strip())


FALLBACK_NONE, FALLBACK_LOCAL = "NONE", "LOCAL"


def remote_fallback() -> str:
    """Política ante un fallo TÉCNICO en REMOTE (``VANHAUS_REMOTE_FALLBACK``): ``NONE`` (por defecto: contingencia, se conserva el resultado vigente y se
    informa el fallo) o ``LOCAL`` (fallback EXPLÍCITO: ejecuta el motor LOCAL y deja la procedencia ``LOCAL_FALLBACK`` en el sobre). Inválido ⇒ ``NONE``."""
    raw = (getattr(config, "VANHAUS_REMOTE_FALLBACK", "") or "").strip().upper()
    if raw in ("", FALLBACK_NONE):
        return FALLBACK_NONE
    if raw == FALLBACK_LOCAL:
        return FALLBACK_LOCAL
    _warn_once("VANHAUS_REMOTE_FALLBACK", raw, "política inválida (admitidas: NONE, LOCAL); se usa NONE")
    return FALLBACK_NONE


def assessment_path_remote(path: str) -> bool:
    """¿REMOTE efectivo de Assessment para ``path`` (AD_HOC / GOVERNED declarado en ``VANHAUS_ASSESSMENT_PATHS``)? La autorización por cliente se evalúa
    aparte (``remote_authorized_clients``)."""
    if assessment_mode().effective != REMOTE:
        return False
    paths, _problem = assessment_paths()
    return bool(paths) and path in paths


def catalog_remote_effective() -> bool:
    """¿Catalog REMOTE efectivo? (HCA-4/6B) ``VANHAUS_CATALOG_MODE=REMOTE`` + ``VANHAUS_REMOTE_CLIENTS`` no vacía. La autorización por cliente se aplica
    al alcance de cada regeneración (los clientes no autorizados siguen LOCAL)."""
    return catalog_mode().effective == REMOTE


def technical_selection() -> frozenset[str]:
    """Allowlist de SELECCIÓN TÉCNICA (``VANHAUS_SHADOW_CLIENTS``, coma o punto y coma). NO es autorización de transferencia de datos reales."""
    raw = config.VANHAUS_SHADOW_CLIENTS or ""
    return frozenset(x.strip() for x in raw.replace(";", ",").split(",") if x.strip())


def describe() -> dict:
    """Resumen NO sensible de la configuración efectiva (diagnóstico de owner; sin URL, credenciales ni clientes)."""
    a, c = assessment_mode(), catalog_mode()
    paths, pproblem = assessment_paths()
    return {"assessment": {"declared": a.declared, "effective": a.effective, "problem": a.problem,
                           "paths": sorted(paths) if paths else None, "paths_problem": pproblem},
            "catalog": {"declared": c.declared, "effective": c.effective, "problem": c.problem},
            "technical_selection_size": len(technical_selection()),
            "remote": {"authorized_clients": len(remote_authorized_clients()), "fallback": remote_fallback(),
                       "capabilities": ["assessment:AD_HOC", "assessment:GOVERNED", "catalog"], "catalog_effective": catalog_remote_effective()},
            "hooks": {"assessment_ad_hoc": True, "assessment_governed": True, "catalog": False}}
