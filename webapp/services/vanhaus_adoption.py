"""Configuración de adopción de VanHaus por CAPACIDAD (HCA-1). Solo lectura de configuración en memoria: sin I/O, sin red, sin importar el cliente.

Capacidades y modos:
  * Assessment: ``VANHAUS_ASSESSMENT_MODE`` (vigente desde API-3.1) + ``VANHAUS_ASSESSMENT_PATHS`` (nuevo; caminos ``AD_HOC`` / ``GOVERNED``).
  * Catalog:    ``VANHAUS_CATALOG_MODE`` (nuevo).
  Modos: vacío / ``LOCAL`` (por defecto) · ``SHADOW`` (comparación) · ``REMOTE`` (NO autorizado en esta etapa). El modo efectivo es SIEMPRE ``LOCAL`` o
  ``SHADOW``: ``REMOTE`` y cualquier valor inválido resuelven a ``LOCAL`` (sin tráfico remoto) con un WARNING explícito, UNA vez por valor: comportamiento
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
    m = _mode("VANHAUS_ASSESSMENT_MODE", config.VANHAUS_ASSESSMENT_MODE, ASSESSMENT)
    if m.effective == SHADOW:
        _paths, problem = assessment_paths()
        if problem:
            return CapabilityMode(ASSESSMENT, m.declared, LOCAL, problem)
    return m


def catalog_mode() -> CapabilityMode:
    """Modo de Catalog. En HCA-1 se LEE y valida; ningún circuito del Catálogo lo consume todavía (HCA-2)."""
    return _mode("VANHAUS_CATALOG_MODE", getattr(config, "VANHAUS_CATALOG_MODE", ""), CATALOG)


def assessment_path_shadow(path: str) -> bool:
    """¿SHADOW efectivo de Assessment para ``path``? (solo configuración; la selección técnica de clientes se evalúa aparte)."""
    m = assessment_mode()
    if m.effective != SHADOW:
        return False
    paths, _problem = assessment_paths()
    return bool(paths) and path in paths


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
            "hooks": {"assessment_ad_hoc": True, "assessment_governed": True, "catalog": False}}
