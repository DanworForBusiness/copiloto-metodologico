"""Resolución del EJECUTOR metodológico del Hub (CIS-01, Consumer Integration Simplification). Sin I/O de red salvo ``preflight``.

Configuración de integración: SOLO ``VANHAUS_API_BASE_URL`` y ``VANHAUS_API_KEY`` (API Key de aplicación ``vhk_`` de la organización: la MISMA para
Assessment, Catalog e Installation).
  * ambas ausentes                         ⇒ ``LOCAL``: el motor institucional del Hub (íntegro), sin contacto con el servicio externo;
  * ambas presentes y válidas              ⇒ ``REMOTE``: el servicio ejecuta Assessment AD_HOC, GOVERNED y Catálogo para TODOS los clientes que el Hub ya
                                              gobierna, por la modalidad GOBERNADA del servicio (cada ejecución se autoriza y consume créditos de la
                                              organización según el Control Plane; sin exenciones ni fallback);
  * parcial o inválida (destino no autorizado, clave sin forma ``vhk_``) ⇒ ``INVALID``: error EXPLÍCITO en cada operación (nunca LOCAL ni REMOTE
    implícito).
Ningún fallo REMOTE cae en LOCAL: el servicio configurado pero indisponible es un error explícito que conserva el resultado vigente.

Autoridad por operación: ``operation_scope()`` fija la resolución (y el plan de transporte de ``preflight``) durante TODA una operación transaccional
(AD_HOC, publicación, regeneración administrativa, actualización gobernada, ``generate``): un cambio de configuración a mitad de camino no mezcla motores
ni repite la consulta de capacidades. Los ámbitos anidados reutilizan el exterior.

``preflight()`` (validación temprana): con REMOTE valida la configuración y fija el plan de transporte de la modalidad gobernada (gzip; límites los
aplica el servicio) SIN contactar al servicio: no hay lectura de capacidades para la API Key y no se hace ninguna autorización de prueba. La
autenticación, el alcance y los créditos los decide el Control Plane en la autorización de la operación: un rechazo es un fallo técnico explícito.

Variables de la transición (``VANHAUS_ASSESSMENT_MODE``, ``…_PATHS``, ``VANHAUS_CATALOG_MODE``, ``VANHAUS_REMOTE_CLIENTS``, ``VANHAUS_REMOTE_FALLBACK``,
``VANHAUS_SHADOW_CLIENTS``, ``VANHAUS_TRANSPORT_ENCODING``): NO se leen; si siguen definidas en el entorno solo se informa una vez (``INFO``) que se ignoran.
"""
from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

import config

log = logging.getLogger(__name__)

LOCAL, REMOTE, INVALID = "LOCAL", "REMOTE", "INVALID"
CONFIG_INCOMPLETE = "CONFIG_INCOMPLETE"
CAPABILITIES = ("assessment:AD_HOC", "assessment:GOVERNED", "catalog")
OBSOLETE_VARIABLES = ("VANHAUS_ASSESSMENT_MODE", "VANHAUS_ASSESSMENT_PATHS", "VANHAUS_CATALOG_MODE", "VANHAUS_REMOTE_CLIENTS",
                      "VANHAUS_REMOTE_FALLBACK", "VANHAUS_SHADOW_CLIENTS", "VANHAUS_TRANSPORT_ENCODING")

_once: set[str] = set()
_once_lock = threading.Lock()


def _log_once(key: str, level: int, msg: str, *args: Any) -> None:
    with _once_lock:
        if key in _once:
            return
        _once.add(key)
    log.log(level, msg, *args)


def reset_warnings() -> None:
    """Solo pruebas: olvida los avisos emitidos."""
    with _once_lock:
        _once.clear()


@dataclass(frozen=True)
class Executor:
    kind: str                     # LOCAL | REMOTE | INVALID
    problem: str | None = None    # INVALID: CONFIG_INCOMPLETE | DESTINATION_NOT_AUTHORIZED | CREDENTIALS_NOT_REPRESENTABLE

    @property
    def remote(self) -> bool:
        return self.kind == REMOTE

    @property
    def local(self) -> bool:
        return self.kind == LOCAL

    @property
    def error_code(self) -> str | None:
        """Código estable del error explícito de configuración (``CONFIG_INVALID:<motivo>``); ``None`` si no es INVALID."""
        return f"CONFIG_INVALID:{self.problem}" if self.kind == INVALID else None


@dataclass
class _Scope:
    executor: Executor
    plan: Any = None              # vanhaus_client.TransportPlan negociado por preflight (None = aún no consultado)
    extras: dict = field(default_factory=dict)


_SCOPE: ContextVar[_Scope | None] = ContextVar("vanhaus_operation_scope", default=None)


def _obsolete_present() -> list[str]:
    return [n for n in OBSOLETE_VARIABLES if os.environ.get(n, "").strip()]


def _resolve_config() -> Executor:
    url, key = (getattr(config, n, "") or "" for n in ("VANHAUS_API_BASE_URL", "VANHAUS_API_KEY"))
    present = [bool(v.strip()) for v in (url, key)]
    obsolete = _obsolete_present()
    if obsolete:
        _log_once("obsolete:" + ",".join(obsolete), logging.INFO,
                  "vanhaus_adoption: variables de la transición ignoradas (pueden retirarse): %s", ", ".join(obsolete))
    if not any(present):
        return Executor(LOCAL)
    if not all(present):
        missing = [n for n, ok in zip(("VANHAUS_API_BASE_URL", "VANHAUS_API_KEY"), present) if not ok]
        _log_once("incomplete:" + ",".join(missing), logging.ERROR,
                  "vanhaus_adoption: configuración PARCIAL (faltan %s): las operaciones metodológicas fallan con error explícito", ", ".join(missing))
        return Executor(INVALID, CONFIG_INCOMPLETE)
    from webapp.services import vanhaus_client as vh
    settings, why = vh.settings_from_config()
    if settings is None:
        _log_once("invalid:" + str(why), logging.ERROR,
                  "vanhaus_adoption: configuración INVÁLIDA (%s): las operaciones metodológicas fallan con error explícito", why)
        return Executor(INVALID, why)
    return Executor(REMOTE)


def resolve() -> Executor:
    """Ejecutor efectivo: el fijado por el ámbito de la operación en curso o, fuera de un ámbito, el de la configuración."""
    scope = _SCOPE.get()
    return scope.executor if scope is not None else _resolve_config()


@contextmanager
def operation_scope() -> Iterator[_Scope]:
    """Fija el ejecutor (y, si ``preflight`` corre adentro, el plan de transporte) durante TODA la operación. Anidado: reutiliza el ámbito exterior."""
    current = _SCOPE.get()
    if current is not None:
        yield current
        return
    scope = _Scope(_resolve_config())
    token = _SCOPE.set(scope)
    try:
        yield scope
    finally:
        _SCOPE.reset(token)


class PreflightError(Exception):
    """El ejecutor REMOTE no puede usarse para esta operación (configuración, autenticación o disponibilidad). ``code`` estable (sin datos sensibles)."""

    def __init__(self, code: str, *, error: dict | None = None):
        super().__init__(code)
        self.code, self.error = code, error


def preflight(*, transport: Any = None) -> Executor:
    """Validación temprana. LOCAL ⇒ no hace nada. INVALID ⇒ ``PreflightError(CONFIG_INVALID:<motivo>)``. REMOTE ⇒ fija el plan de transporte de la
    modalidad gobernada en el ámbito (sin red)."""
    ex = resolve()
    if ex.kind == INVALID:
        raise PreflightError(ex.error_code)
    if ex.kind == LOCAL:
        return ex
    transport_plan(transport=transport)
    return ex


def transport_plan(*, transport: Any = None) -> Any:
    """Plan de transporte de la operación: el negociado por ``preflight`` en el ámbito, o una consulta nueva (y se guarda en el ámbito si existe).
    Lanza ``PreflightError`` si la configuración no es válida o la consulta falla. Solo para REMOTE."""
    scope = _SCOPE.get()
    if scope is not None and scope.plan is not None and transport is None:
        return scope.plan
    from webapp.services import vanhaus_client as vh
    settings, why = vh.settings_from_config()
    if settings is None:
        raise PreflightError(f"CONFIG_INVALID:{why}")
    try:
        plan = vh.VanHausClient(settings, transport=transport).transport_plan()
    except vh.VanHausError as exc:
        code = exc.code if exc.http_status is None else f"{exc.code}:{exc.http_status}"
        raise PreflightError(f"CAPABILITIES:{code}", error=exc.as_record()) from None
    if scope is not None:
        scope.plan = plan
    return plan


def describe() -> dict:
    """Resumen NO sensible del ejecutor efectivo (diagnóstico de owner; sin URL, credenciales ni clientes)."""
    ex = resolve()
    return {"executor": ex.kind, "problem": ex.problem, "capabilities": list(CAPABILITIES) if ex.remote else [],
            "obsolete_variables_present": _obsolete_present()}
