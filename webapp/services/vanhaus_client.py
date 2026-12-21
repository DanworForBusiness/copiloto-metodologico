"""Cliente HTTP del VanHaus Methodological Engine (API-3.1 → HCA-1). ÚNICO punto de contacto del Hub con VanHaus, compartido por capacidades.

CREDENCIAL ÚNICA (unificación 2026-12): la API Key de APLICACIÓN ``vhk_…`` de la organización (``VANHAUS_API_KEY``, Bearer) para Assessment,
Catalog e Installation. No hay HTTP Basic ni fallback: la modalidad Direct ya no se usa.

Assessment y Catalog por la modalidad GOBERNADA del Engine (``governed-execution/v1``, contrastada con Engine 1751fa1 ``app/api/v1/governed.py``
y Control Plane 33cd9bb ``ControlPlane.authorize/access``):
  * ``POST /api/v1/governed/{assessment|catalog}`` con ``Idempotency-Key`` y ``Content-Digest`` (sha-256 de los bytes EFECTIVAMENTE enviados, gzip)
    → 202 (o 200 ``replay``) con ``execution_id``. El Control Plane autoriza, RESERVA una unidad de la organización y el Engine ejecuta;
  * ``GET /api/v1/governed/executions/{id}`` hasta un estado concluyente (``CONSUMED`` | ``RELEASED``) y ``GET …/result``: el MISMO cuerpo
    ``assessment-response/v1`` / ``catalog-response/v1`` de siempre (se valida igual). Consume SOLO un éxito; REJECTED, TECHNICAL_FAILURE y
    NOT_STARTED liberan la unidad. Leer el resultado nunca consume;
  * RECUPERACIÓN: la identidad de la solicitud (``Idempotency-Key`` + digest) y la ejecución se registran ANTES de enviar
    (``vanhaus-governed/``). Ante un resultado incierto (corte, timeout, 5xx) NO se crea una ejecución nueva: el próximo intento reutiliza esa
    misma identidad (el servicio responde ``REPLAY`` sin ejecutar) y retoma el seguimiento. Un rechazo definitivo (4xx) la descarta;
  * RESULTADO YA CONSUMIDO: el servicio lo custodia por un tiempo acotado (``ENGINE_GOVERNED_RESULT_TTL_S``, 600 s por defecto). Quien necesite
    sobrevivir a un reinicio pasa ``keep`` y el resultado queda en ``vanhaus-governed/results/`` ANTES de cerrar la identidad (Catálogo: un
    resultado por cliente hasta que el Catálogo completo esté confirmado).
Endpoints de operación ADMITIDOS (cerrados; nunca derivados de evidencia, parámetros del usuario ni configuración de cliente): los de arriba;
``ASSESSMENT_ENDPOINT`` / ``CATALOG_ENDPOINT`` siguen nombrando la OPERACIÓN (contrato de request/respuesta) para los llamadores.
Errores de servicio: ``service-error/v1`` (``{"contract","execution_id","error":{"code","reason"}}``); header ``X-VanHaus-Execution-Id``.
Contrastado con VanHaus @ 9f77764d (``app/service/transport.py``, ``app/service/catalog_transport.py``, ``app/api/v1/{assessment,catalog}.py``,
``app/kernel/assessment/operation.py``, ``app/application/catalog_operation.py``, ``app/kernel/catalog/core.py``).

Seguridad (fail closed, nunca compromete el motor LOCAL):
  * destino SOLO desde configuración (``VANHAUS_API_BASE_URL``): exactamente ``https://<host autorizado>`` (sin userinfo, puerto, path, query ni
    fragmento) con el host en ``AUTHORIZED_HOSTS``; el endpoint sale de ``ENDPOINTS`` (otro valor ⇒ ``CONFIG_INVALID`` sin abrir conexión);
  * Bearer ``vhk_`` sobre HTTPS con TLS verificado, ``trust_env=False`` (sin proxies ni certificados del entorno), ``follow_redirects=False``
    (un 3xx es un fallo: las credenciales nunca se reenvían), timeouts explícitos y SIN reintentos de envío (el seguimiento solo LEE);
  * jamás registra credenciales, headers ni cuerpos; los errores se reportan con códigos estables y metadatos no sensibles.

Taxonomía técnica del consumidor (API-D09, solo clasificación; NO resuelve el contrato externo):
  ``CONFIG_INVALID`` · ``TRANSPORT_ERROR`` · ``TIMEOUT`` · ``TLS_ERROR`` · ``REDIRECT_REFUSED`` · ``UNAUTHORIZED`` (autenticación M2M rechazada) ·
  ``ENGINE_BUSY`` (SOLO 503 con cuerpo ``service-error/v1`` válido y ``error.code == ENGINE_BUSY``) · ``HTTP_ERROR`` (cualquier otro status, incluido
  un 504 con ``Retry-After``) · ``RESPONSE_INVALID`` (200 no utilizable; ``reason``: ``NOT_JSON`` · ``CONTRACT_MISMATCH`` · ``OPERATION_MISSING`` ·
  ``OPERATION_CONTRACT_MISMATCH`` · ``EXECUTION_STATUS_INVALID`` · ``EXECUTION_ID_MISMATCH``) · ``REQUEST_INVALID`` (request de Catálogo fuera de
  ``catalog-request/v1``, detectado ANTES de enviar). Los resultados estructurados del motor (``SUCCEEDED`` / ``REJECTED`` / ``FAILED``) NO son
  errores de transporte: los expone ``operation_outcome`` y su interpretación (comparación, NOT_EVALUABLE) pertenece a cada capacidad.
  Ningún fallo técnico es un juicio ni un ND.
Las pruebas inyectan un transporte simulado (``httpx.MockTransport``) sin relajar estas validaciones.

CAP-01.B / CIS-01 — HISTÓRICO (modalidad Direct). En la modalidad gobernada ``/api/v1/capabilities`` no admite la API Key, así que el plan es
fijo: gzip (que la modalidad gobernada admite) y límites NO DETERMINABLES por el consumidor (``None``): los aplica el servicio, que rechaza un
exceso con 413 ANTES de autorizar (sin reserva). Texto original (negociación retirada con la modalidad Direct), para trazabilidad:
negociación AUTOMÁTICA del transporte (``Content-Encoding: gzip``; los contratos JSON ``v1`` NO cambian):
  * el cliente consulta SIEMPRE ``GET /api/v1/capabilities`` (``service-capabilities/v1``, autenticado) ANTES de construir el request y fija un
    ``TransportPlan``: gzip si el servidor lo declara, identity si no. Los límites son EXACTAMENTE los anunciados por el servicio (cuerpo transmitido,
    cuerpo decodificado, cantidad y tamaño de archivos): el consumidor no fija ni recorta dimensionamiento. Un servidor sin el endpoint (404) es
    identity-only sin límites locales (el servicio decide). El plan se decide ANTES de enviar y se registra: no hay reintentos, ni downgrade tras un
    fallo, ni doble ejecución;
  * el cuerpo JSON (y por lo tanto ``request_digest`` y las firmas) es el MISMO en ambas representaciones; gzip es determinista
    (``mtime=0``, nivel 6). Rechazo local por capacidad: ``LIMIT_EXCEEDED`` (``DECODED_BODY_TOO_LARGE`` / ``BODY_TOO_LARGE``) sin conexión.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import uuid
import logging
import re
import ssl
import time
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

import config

AUTHORIZED_HOSTS = frozenset({"engine.vanhaus.co"})

ASSESSMENT_ENDPOINT = "/api/v1/assessment"
CATALOG_ENDPOINT = "/api/v1/catalog"
CAPABILITIES_ENDPOINT = "/api/v1/capabilities"                           # CAP-01.B (GET; nunca derivado de datos)
CAPABILITIES_CONTRACT = "service-capabilities/v1"
ENDPOINT = ASSESSMENT_ENDPOINT                                            # compatibilidad (API-3.1)
REQUEST_CONTRACT = "assessment-request/v1"
RESPONSE_CONTRACT = "assessment-response/v1"
ASSESSMENT_OPERATION = "assessment-operation/v1"
CATALOG_REQUEST_CONTRACT = "catalog-request/v1"
CATALOG_RESPONSE_CONTRACT = "catalog-response/v1"
CATALOG_OPERATION = "catalog-operation/v1"
CATALOG_BUILD_CONTRACT = "catalog-build/v2"
SERVICE_ERROR_CONTRACT = "service-error/v1"
# Endpoints admitidos → contrato de respuesta esperado. Cerrado: ningún otro destino es posible.
ENDPOINTS: Mapping[str, str] = {ASSESSMENT_ENDPOINT: RESPONSE_CONTRACT, CATALOG_ENDPOINT: CATALOG_RESPONSE_CONTRACT}
# Modalidad GOBERNADA (governed-execution/v1): operación → servicio del Control Plane (= ruta ``/api/v1/governed/<servicio>``). Cerrado.
GOVERNED_PREFIX = "/api/v1/governed"
GOVERNED_CONTRACT = "governed-execution/v1"
GOVERNED_SERVICES: Mapping[str, str] = {ASSESSMENT_ENDPOINT: "assessment", CATALOG_ENDPOINT: "catalog"}
GOVERNED_CONCLUSIVE = frozenset({"CONSUMED", "RELEASED"})                 # estados liquidados del Control Plane
GOVERNED_PENDING = frozenset({"RESERVED", "EXECUTING", "UNRESOLVED"})
GOVERNED_DELIVERABLE_RELEASED = frozenset({"REJECTED", "TECHNICAL_FAILURE"})   # liberadas SIN consumo cuyo resultado se entrega
API_KEY_PATTERN = r"^vhk_[\x21-\x7e]{20,196}$"                         # forma que valida el Engine (credencial de APLICACIÓN)
# Seguimiento: espera máxima por ejecución (lectura de estado, nunca reenvío) y espaciado de consultas. Pasado el plazo, la ejecución NO se
# abandona: queda registrada y el próximo intento la retoma con la misma identidad.
GOVERNED_WAIT_S = 1800.0
GOVERNED_POLL_S = (1.0, 2.0, 3.0, 5.0)
EXECUTION_STATUSES = frozenset({"SUCCEEDED", "REJECTED", "FAILED"})

# Parámetros INICIALES de homologación (API-3.1), no SLA ni límite absoluto de duración: se revisarán con evidencia de pools reales.
TIMEOUT = httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0)

# Códigos técnicos (nunca juicios metodológicos)
CONFIG_INVALID = "CONFIG_INVALID"
TRANSPORT_ERROR = "TRANSPORT_ERROR"
TIMEOUT_ERROR = "TIMEOUT"
TLS_ERROR = "TLS_ERROR"
REDIRECT_REFUSED = "REDIRECT_REFUSED"
UNAUTHORIZED = "UNAUTHORIZED"
ENGINE_BUSY = "ENGINE_BUSY"
HTTP_ERROR = "HTTP_ERROR"
RESPONSE_INVALID = "RESPONSE_INVALID"
REQUEST_INVALID = "REQUEST_INVALID"
LIMIT_EXCEEDED = "LIMIT_EXCEEDED"                                          # CAP-01.B: rechazo LOCAL por capacidad, antes de conectar
GOVERNED_REFUSED = "GOVERNED_REFUSED"          # el Control Plane/Engine RECHAZÓ autorizar (alcance, créditos, organización): nada se reservó ni consumió
NOT_STARTED = "NOT_STARTED"                    # rechazada antes de ejecutar (cuerpo, digest, tamaño): sin consumo (liberada si llegó a reservarse)
EXECUTION_FAILED = "EXECUTION_FAILED"          # TECHNICAL_FAILURE del motor: liberada sin consumo
EXECUTION_PENDING = "EXECUTION_PENDING"        # resultado INCIERTO: la ejecución sigue registrada y se retoma con la misma identidad
RESULT_UNAVAILABLE = "RESULT_UNAVAILABLE"      # hay una solicitud anterior cuyo resultado ya no puede recuperarse: se DETIENE (otra ejecución exige habilitarla)
REQUEST_CHANGED, IDENTITY_UNREADABLE, STORED_RESULT_UNREADABLE = "REQUEST_CHANGED", "IDENTITY_UNREADABLE", "STORED_RESULT_UNREADABLE"
# Veredictos del servicio que acreditan una ejecución ANTERIOR que este intento no puede recuperar (no son un rechazo de créditos ni de alcance).
PRIOR_EXECUTION_CODES = frozenset({"RESULT_GONE", "EXECUTION_UNKNOWN", "IDEMPOTENCY_CONFLICT", "RESULT_IDENTITY_MISMATCH", "EXECUTION_ALREADY_CLAIMED"})

# CAP-01.B — transporte (negociado; CIS-01)
ENCODING_IDENTITY, ENCODING_GZIP = "identity", "gzip"
MIB = 1024 * 1024
GZIP_LEVEL = 6
CAP_GZIP, CAP_NO_GZIP, CAP_ABSENT = "GZIP_ADVERTISED", "GZIP_NOT_ADVERTISED", "CAPABILITIES_ABSENT"
CAP_GOVERNED = "GOVERNED_GZIP"                 # modalidad gobernada: gzip fijo, límites no anunciados a la API Key (los aplica el servicio)

# Motivos (``reason``) estables
NOT_JSON, CONTRACT_MISMATCH, OPERATION_MISSING = "NOT_JSON", "CONTRACT_MISMATCH", "OPERATION_MISSING"
OPERATION_CONTRACT_MISMATCH, EXECUTION_STATUS_INVALID, EXECUTION_ID_MISMATCH = "OPERATION_CONTRACT_MISMATCH", "EXECUTION_STATUS_INVALID", "EXECUTION_ID_MISMATCH"
RESULT_DIGEST_MISMATCH = "RESULT_DIGEST_MISMATCH"
ENDPOINT_NOT_ALLOWED = "ENDPOINT_NOT_ALLOWED"

# Forma del cuerpo de una respuesta de error (diagnóstico API-D09; nunca el contenido)
BODY_EMPTY, BODY_NON_JSON, BODY_SERVICE_ERROR, BODY_JSON_OTHER = "empty", "non_json", "service_error", "json_other"


class VanHausError(Exception):
    """Fallo técnico de integración. ``code`` estable; ``http_status``/``service_code`` si existen y son válidos; ``reason`` estable;
    ``body_shape`` y ``retry_after_present`` como metadatos de diagnóstico. Nunca contiene credenciales, headers ni cuerpos."""

    def __init__(self, code: str, *, http_status: int | None = None, service_code: str | None = None, reason: str | None = None,
                 body_shape: str | None = None, retry_after_present: bool | None = None, execution_id: str | None = None):
        super().__init__(code)
        self.code, self.http_status, self.service_code, self.reason = code, http_status, service_code, reason
        self.body_shape, self.retry_after_present, self.execution_id = body_shape, retry_after_present, execution_id

    def as_record(self) -> dict:
        """Metadatos NO sensibles del fallo, para telemetría."""
        return {"code": self.code, "http_status": self.http_status, "service_code": self.service_code, "reason": self.reason,
                "body_shape": self.body_shape, "retry_after_present": self.retry_after_present}


@dataclass(frozen=True)
class Settings:
    base_url: str
    api_key: str

    def __repr__(self) -> str:                                            # nunca expone la clave
        return f"Settings(base_url={self.base_url!r}, api_key=<redacted>)"


@dataclass(frozen=True)
class Response:
    status: int
    body: dict
    execution_id: str | None
    response_bytes: int
    rtt_s: float
    transport: dict | None = None                                         # CAP-01.B: tamaños/encoding efectivos (None = camino histórico)


@dataclass(frozen=True)
class TransportPlan:
    """Representación y límites decididos ANTES de construir y enviar, tal como los anuncia el servicio (CIS-01). ``max_decoded_bytes`` limita el
    cuerpo JSON; ``max_wire_bytes`` los bytes transmitidos; ``max_files`` / ``max_file_bytes`` el pool. ``None`` = el servicio no anunció límites
    (sin capacidades): el consumidor no inventa uno y el servicio decide."""
    encoding: str
    max_wire_bytes: int | None
    max_decoded_bytes: int | None
    capability: str
    max_files: int | None = None
    max_file_bytes: int | None = None

    def record(self) -> dict:
        return {"encoding": self.encoding, "capability": self.capability, "max_wire_bytes": self.max_wire_bytes,
                "max_decoded_bytes": self.max_decoded_bytes}


ABSENT_PLAN = TransportPlan(ENCODING_IDENTITY, None, None, CAP_ABSENT)
GOVERNED_PLAN = TransportPlan(ENCODING_GZIP, None, None, CAP_GOVERNED)


def _visible_ascii(v: str) -> bool:
    return bool(v) and all(0x21 <= ord(c) <= 0x7E for c in v)


# HCA-4/6B — destinos por entorno (sin cambiar código): A) Hub local → VanHaus local (loopback), B) Hub local → engine.vanhaus.co, C) Hub DO → engine.vanhaus.co.
# PRODUCCIÓN (por defecto, B y C): exactamente ``https://<AUTHORIZED_HOSTS>`` sin puerto/path/userinfo/query. DESARROLLO (A): SOLO con
# ``VANHAUS_DEV_LOOPBACK_HTTP`` explícito (apagado por defecto) se admite ADEMÁS ``http(s)://<loopback>:<puerto>``; jamás otro host por HTTP.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


log = logging.getLogger(__name__)
_LOOPBACK_IGNORED_WARNED = False


def dev_loopback_enabled() -> bool:
    """El flag de desarrollo SOLO vale con persistencia ``local``: en producción (``DANWOR_PERSISTENCE`` = remote / read-only) se IGNORA aunque esté
    definido, para que una configuración de desarrollo filtrada al entorno productivo jamás habilite un destino loopback (se advierte una vez)."""
    global _LOOPBACK_IGNORED_WARNED
    if (getattr(config, "VANHAUS_DEV_LOOPBACK_HTTP", "") or "").strip().lower() not in ("1", "true", "yes"):
        return False
    if str(getattr(config, "PERSISTENCE_MODE", "local")) != "local":
        if not _LOOPBACK_IGNORED_WARNED:
            _LOOPBACK_IGNORED_WARNED = True
            log.warning("VANHAUS_DEV_LOOPBACK_HTTP ignorado: solo se admite con DANWOR_PERSISTENCE=local (desarrollo)")
        return False
    return True


def _destination(url: str) -> str | None:
    """Base URL normalizada si el destino está autorizado; ``None`` si no."""
    try:
        parts = urlsplit(url)
        port = parts.port                                                  # puerto inválido ⇒ ValueError
    except ValueError:
        return None
    if parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    if parts.scheme == "https" and parts.hostname in AUTHORIZED_HOSTS and port is None:
        return f"https://{parts.hostname}"                                 # producción
    if dev_loopback_enabled() and parts.scheme in ("http", "https") and parts.hostname in LOOPBACK_HOSTS and port is not None:
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        return f"{parts.scheme}://{host}:{port}"                           # desarrollo: SOLO loopback, puerto explícito
    return None


def settings_from_config() -> tuple[Settings | None, str | None]:
    """(Settings, None) o (None, motivo estable). Valida el destino (producción, o loopback de desarrollo explícito) y la FORMA de la API Key
    (``vhk_``); su validez, organización y alcances los decide el Control Plane en cada autorización. Se exige SIEMPRE (también en desarrollo)."""
    url, key = config.VANHAUS_API_BASE_URL, getattr(config, "VANHAUS_API_KEY", "") or ""
    if not (url and key):
        return None, "CONFIG_INCOMPLETE"
    base = _destination(url)
    if base is None:
        return None, "DESTINATION_NOT_AUTHORIZED"
    if not re.match(API_KEY_PATTERN, key):
        return None, "CREDENTIALS_NOT_REPRESENTABLE"
    return Settings(base_url=base, api_key=key), None


class _Bearer(httpx.Auth):
    def __init__(self, token: str):
        self._token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


# ─────────────────────────── validación de respuestas ───────────────────────────
def _json(data: bytes) -> Any:
    try:
        return json.loads(data)
    except ValueError:
        return None


def _body_shape(data: bytes, doc: Any) -> str:
    if not data:
        return BODY_EMPTY
    if doc is None and data.strip() != b"null":
        return BODY_NON_JSON
    if isinstance(doc, dict) and doc.get("contract") in _ERROR_CONTRACTS and isinstance(doc.get("error"), dict):
        return BODY_SERVICE_ERROR
    return BODY_JSON_OTHER


# Contratos publicados que transportan ``error.code``: el error de servicio genérico y la lectura pública de Spaces de Installation
# (``installation-spaces/v1``: 422 con el diagnóstico SAP sanitizado, p. ej. ``SOURCE_AUTHORIZATION_FAILED`` cuando SAP rechaza el listado).
_ERROR_CONTRACTS = (SERVICE_ERROR_CONTRACT, "installation-spaces/v1")


def _service_code(doc: Any) -> str | None:
    """Código de servicio SOLO si el cuerpo es un contrato de error publicado; cualquier otra forma no aporta código (no se infiere)."""
    if isinstance(doc, dict) and doc.get("contract") in _ERROR_CONTRACTS and isinstance(doc.get("error"), dict):
        code = doc["error"].get("code")
        return code if isinstance(code, str) and code else None
    return None


def _check_execution(op: dict) -> None:
    ex = op.get("execution")
    if not isinstance(ex, dict) or ex.get("status") not in EXECUTION_STATUSES:
        raise VanHausError(RESPONSE_INVALID, http_status=200, reason=EXECUTION_STATUS_INVALID)


def _validate_assessment(doc: dict) -> None:
    op = doc.get("operation")
    if not isinstance(op, dict):
        raise VanHausError(RESPONSE_INVALID, http_status=200, reason=OPERATION_MISSING)
    if op.get("operation_version") != ASSESSMENT_OPERATION:
        raise VanHausError(RESPONSE_INVALID, http_status=200, reason=OPERATION_CONTRACT_MISMATCH)
    _check_execution(op)


def _validate_catalog(doc: dict) -> None:
    op = doc.get("operation")
    if not isinstance(op, dict):
        raise VanHausError(RESPONSE_INVALID, http_status=200, reason=OPERATION_MISSING)
    if op.get("operation_version") != CATALOG_OPERATION or op.get("catalog_contract") != CATALOG_BUILD_CONTRACT:
        raise VanHausError(RESPONSE_INVALID, http_status=200, reason=OPERATION_CONTRACT_MISMATCH)
    _check_execution(op)
    adm, cat = op.get("admissibility"), op.get("catalog")
    if not isinstance(adm, dict) or adm.get("status") not in ("ADMITTED", "REJECTED"):
        raise VanHausError(RESPONSE_INVALID, http_status=200, reason=OPERATION_CONTRACT_MISMATCH)
    if cat is not None and (not isinstance(cat, dict) or cat.get("contract") != CATALOG_BUILD_CONTRACT):
        raise VanHausError(RESPONSE_INVALID, http_status=200, reason=OPERATION_CONTRACT_MISMATCH)


_VALIDATORS = {RESPONSE_CONTRACT: _validate_assessment, CATALOG_RESPONSE_CONTRACT: _validate_catalog}


def operation_outcome(operation: dict) -> dict:
    """Resultado ESTRUCTURADO del motor (no es un error de transporte): ``{status, stage, error_code}`` de ``operation.execution``.
    ``REJECTED`` / ``FAILED`` son resultados funcionales del motor; su tratamiento (NOT_EVALUABLE, nunca ND) es de la capacidad."""
    ex = (operation or {}).get("execution") or {}
    return {"status": ex.get("status"), "stage": ex.get("stage"), "error_code": ex.get("error_code")}


# ─────────────────────────── request de Catálogo (solo transporte) ───────────────────────────
_CATALOG_TOP = frozenset({"contract", "pool", "context", "client_ref"})
_CATALOG_CONTEXT = {"governed_names": dict, "curation": dict, "retired": dict, "previous_outputs": list, "reactivate": list, "only_clients": list}


def check_catalog_request(doc: Any) -> None:
    """Forma de ``catalog-request/v1`` (esquema cerrado de nivel superior y de ``context``, tipos contenedores): misma frontera que el transporte
    de VanHaus (``app/service/catalog_transport.py``). El contenido del contexto y del pool lo valida el motor (REJECTED). Lanza ``REQUEST_INVALID``."""
    def bad(reason: str) -> VanHausError:
        return VanHausError(REQUEST_INVALID, reason=reason)
    if not isinstance(doc, dict) or set(doc) - _CATALOG_TOP or not {"contract", "pool"} <= set(doc):
        raise bad("REQUEST_SCHEMA")
    if doc["contract"] != CATALOG_REQUEST_CONTRACT:
        raise bad("CONTRACT_UNSUPPORTED")
    pool = doc["pool"]
    if not isinstance(pool, dict) or set(pool) != {"files"} or not isinstance(pool["files"], list):
        raise bad("POOL_SCHEMA")
    if any(not isinstance(f, dict) or set(f) != {"path", "content_b64"} or not isinstance(f["path"], str) or not isinstance(f["content_b64"], str)
           for f in pool["files"]):
        raise bad("FILE_SCHEMA")
    ctx = doc.get("context")
    if ctx is not None:
        if not isinstance(ctx, dict) or set(ctx) - set(_CATALOG_CONTEXT):
            raise bad("CONTEXT_SCHEMA")
        for key, kind in _CATALOG_CONTEXT.items():
            if ctx.get(key) is not None and not isinstance(ctx[key], kind):
                raise bad(f"CONTEXT_{key.upper()}_TYPE")
    ref = doc.get("client_ref")
    if ref is not None and not (isinstance(ref, str) and 1 <= len(ref) <= 64 and all(c.isascii() and (c.isalnum() or c in "._-") for c in ref)):
        raise bad("CLIENT_REF_FORMAT")


# ─────────────────────────── cliente ───────────────────────────
class VanHausClient:
    """Cliente sincrónico, una solicitud por llamada, sin reintentos. ``transport`` solo para pruebas (simulado)."""

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None):
        self._settings = settings
        self._transport = transport
        self.last_transport: dict | None = None                           # CAP-01.B: tamaños del último envío (también si falló)

    def _client(self) -> httpx.Client:
        s = self._settings
        return httpx.Client(base_url=s.base_url, auth=_Bearer(s.api_key), verify=True, trust_env=False,
                            follow_redirects=False, timeout=TIMEOUT, transport=self._transport)

    def transport_plan(self) -> TransportPlan:
        """Plan de transporte de la modalidad GOBERNADA: gzip, límites no determinables por el consumidor (``GOVERNED_PLAN``). Sin red: la
        capacidad ``/api/v1/capabilities`` no admite la API Key y no se hace ninguna autorización de prueba; un exceso lo rechaza el servicio con 413
        ANTES de autorizar (sin reserva). La autenticación se valida en la primera autorización real."""
        return GOVERNED_PLAN

    def post(self, endpoint: str, body: bytes, response_contract: str, *, plan: TransportPlan | None = None,
             keep: Callable[[dict, bytes], bool] | None = None, client_ref: str | None = None, label: str | None = None) -> Response:
        """Operación por la modalidad GOBERNADA. ``endpoint`` nombra la operación (par de ``ENDPOINTS``; otro valor ⇒ ``CONFIG_INVALID`` sin
        conexión). Envía gzip con ``Content-Digest`` de los bytes enviados e ``Idempotency-Key`` REGISTRADA antes de enviar; sigue el estado hasta
        uno concluyente y recupera el resultado (mismo contrato de respuesta, validado igual). Ante un resultado incierto la identidad queda
        registrada y el próximo intento la reutiliza (``REPLAY``): nunca se crea una ejecución nueva. Un rechazo definitivo la descarta.
        ``keep(identidad, bytes del resultado)``: guarda un resultado CONSUMIDO antes de cerrar; si no confirma (``False``), la identidad queda.
        ``client_ref`` (con ``label`` legible): la operación del Hub. Si ya hay una solicitud suya sin resultado recuperable, o sin confirmar y con
        otro contenido, se detiene con ``RESULT_UNAVAILABLE`` SIN enviar nada: otra ejecución exige habilitarla (``GovernedLedger.discard``)."""
        if ENDPOINTS.get(endpoint) != response_contract or endpoint not in GOVERNED_SERVICES:
            raise VanHausError(CONFIG_INVALID, reason=ENDPOINT_NOT_ALLOWED)
        service = GOVERNED_SERVICES[endpoint]
        plan = plan or GOVERNED_PLAN
        stats = {**plan.record(), "encoding": ENCODING_GZIP, "decoded_bytes": len(body), "wire_bytes": None, "compress_s": None, "mode": "GOVERNED",
                 "recovered": False, "replay": False, "governed_execution_id": None, "governed_state": None, "governed_outcome": None}
        self.last_transport = stats
        if plan.max_decoded_bytes is not None and len(body) > plan.max_decoded_bytes:
            stats["rejected"] = "DECODED_BODY_TOO_LARGE"
            raise VanHausError(LIMIT_EXCEEDED, reason="DECODED_BODY_TOO_LARGE")
        tc = time.perf_counter()
        wire = gzip.compress(body, compresslevel=GZIP_LEVEL, mtime=0)            # determinista: mismo cuerpo ⇒ mismos bytes ⇒ misma identidad
        stats["compress_s"] = round(time.perf_counter() - tc, 4)
        stats["wire_bytes"] = len(wire)
        if plan.max_wire_bytes is not None and len(wire) > plan.max_wire_bytes:
            stats["rejected"] = "BODY_TOO_LARGE"
            raise VanHausError(LIMIT_EXCEEDED, reason="BODY_TOO_LARGE")
        digest = hashlib.sha256(wire).digest()
        ledger = GovernedLedger.for_config()
        entry = ledger.open(service, digest.hex(), client_ref=client_ref, label=label)   # identidad REGISTRADA antes de enviar (o la ya pendiente)
        if entry.get("blocked"):
            stats["governed_execution_id"] = entry.get("execution_id")
            raise VanHausError(RESULT_UNAVAILABLE, reason=entry["blocked"], execution_id=entry.get("execution_id"))
        stats["recovered"] = bool(entry.get("execution_id")) or int(entry.get("attempts") or 0) > 0
        headers = {"Content-Type": "application/json", "Content-Encoding": ENCODING_GZIP, "Idempotency-Key": entry["idempotency_key"],
                   "Content-Digest": f"sha-256=:{base64.b64encode(digest).decode('ascii')}:", "Accept": "application/json"}
        t = time.perf_counter()
        with self._client() as client:
            xid = entry.get("execution_id")
            if not xid:
                ledger.attempt(entry)
                doc, r = self._governed_send(client, "POST", f"{GOVERNED_PREFIX}/{service}", ledger, entry, content=wire, headers=headers)
                ex = doc.get("execution")
                xid = ex.get("execution_id") if isinstance(ex, dict) else None
                if doc.get("contract") != GOVERNED_CONTRACT or not isinstance(xid, str) or not xid:
                    raise VanHausError(RESPONSE_INVALID, http_status=r.status_code, reason=CONTRACT_MISMATCH)   # incierto: la identidad queda
                ledger.bind(entry, xid)
                stats["replay"] = bool(doc.get("replay"))
            del wire
            stats["governed_execution_id"] = xid
            view = self._follow(client, xid, ledger, entry)
            state, outcome = view.get("state"), view.get("outcome")
            stats["governed_state"], stats["governed_outcome"] = state, outcome
            if state == "RELEASED" and outcome not in GOVERNED_DELIVERABLE_RELEASED:
                ledger.close(entry)                                              # NOT_STARTED / liberada: nada se consumió; un intento nuevo es legítimo
                raise VanHausError(NOT_STARTED, service_code=view.get("release_reason") or outcome, execution_id=xid)
            data, r = self._governed_get_raw(client, f"{GOVERNED_PREFIX}/executions/{xid}/result", ledger, entry)
            rtt = time.perf_counter() - t
        declared = r.headers.get("content-digest", "")
        if declared and declared.strip() != f"sha-256=:{base64.b64encode(hashlib.sha256(data).digest()).decode('ascii')}:":
            # integridad del resultado custodiado: una lectura dañada no se acepta; la identidad queda para volver a LEER (nunca reejecutar)
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=RESULT_DIGEST_MISMATCH, execution_id=xid)
        if keep is None or state != "CONSUMED" or keep(entry, data):
            ledger.close(entry)                                                  # resultado obtenido: la ejecución queda cerrada para el Hub
        doc = _json(data)
        if outcome == "TECHNICAL_FAILURE" and (not isinstance(doc, dict) or doc.get("contract") != response_contract):
            # falla del motor SIN respuesta de operación (``service-error/v1``): liberada sin consumo. Con respuesta de operación (``FAILED``) se
            # devuelve tal cual: su interpretación es de cada capacidad, como siempre (``operation_outcome``).
            raise VanHausError(EXECUTION_FAILED, http_status=200, service_code=_service_code(doc) or "TECHNICAL_FAILURE", execution_id=xid,
                               body_shape=_body_shape(data, doc))
        if doc is None:
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=NOT_JSON, execution_id=xid)
        if not isinstance(doc, dict) or doc.get("contract") != response_contract:
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=CONTRACT_MISMATCH, execution_id=xid)
        _VALIDATORS[response_contract](doc)
        return Response(status=200, body=doc, execution_id=doc.get("execution_id") or xid, response_bytes=len(data), rtt_s=rtt, transport=stats)

    # --- modalidad gobernada: solicitudes individuales (sin reintentos de envío; el seguimiento solo lee) ---
    def _governed_send(self, client: httpx.Client, method: str, path: str, ledger: "GovernedLedger", entry: dict, **kw) -> tuple[dict, httpx.Response]:
        """UNA solicitud de autorización. Decide la identidad registrada según el contrato: un rechazo DEFINITIVO (4xx: autenticación, alcance,
        créditos, cuerpo) la descarta —nada quedó ejecutándose ni consumido—; un resultado INCIERTO (red, timeout, 5xx salvo ocupación acreditada)
        la conserva para que el próximo intento la reutilice.

        En un REINTENTO (la identidad ya se envió antes, con desenlace incierto) solo los veredictos del Control Plane sobre ESA clave
        (403/404/409/422, posteriores a la consulta de idempotencia) la descartan —salvo los que acreditan una ejecución anterior
        (``PRIOR_EXECUTION_CODES``), que la BLOQUEAN—: un rechazo previo a la autorización (conexión, ocupación,
        credencial, forma o tamaño) no dice nada del envío anterior, que pudo haberse ejecutado, y la identidad se conserva."""
        first = int(entry.get("attempts") or 0) <= 1

        def drop(*, verdict_on_key: bool = False) -> None:
            if first or verdict_on_key:
                ledger.close(entry)
        try:
            r = client.request(method, path, **kw)
            data = r.content
        except httpx.TimeoutException:
            raise VanHausError(TIMEOUT_ERROR, reason=EXECUTION_PENDING) from None
        except httpx.ConnectError as exc:
            if not _is_tls(exc):
                drop()                                                           # no hubo conexión: ESTA solicitud no llegó (sin reserva)
            raise VanHausError(TLS_ERROR if _is_tls(exc) else TRANSPORT_ERROR) from None
        except httpx.HTTPError:
            raise VanHausError(TRANSPORT_ERROR, reason=EXECUTION_PENDING) from None
        doc = _json(data)
        meta = {"http_status": r.status_code, "service_code": _service_code(doc), "body_shape": _body_shape(data, doc),
                "retry_after_present": "retry-after" in r.headers, "execution_id": r.headers.get("x-vanhaus-execution-id") or None}
        if 300 <= r.status_code < 400:
            raise VanHausError(REDIRECT_REFUSED, **meta)
        if r.status_code in (200, 202):
            if not isinstance(doc, dict):
                raise VanHausError(RESPONSE_INVALID, http_status=r.status_code, reason=NOT_JSON)
            return doc, r
        if r.status_code == 503 and meta["service_code"] == ENGINE_BUSY:
            drop()                                                               # ocupación ANTES de autorizar: nada reservado
            raise VanHausError(ENGINE_BUSY, **meta)
        if r.status_code == 401:
            drop()
            raise VanHausError(UNAUTHORIZED, **meta)
        if 400 <= r.status_code < 500 and meta["service_code"] in PRIOR_EXECUTION_CODES:
            ledger.block(entry, meta["service_code"])
            raise VanHausError(RESULT_UNAVAILABLE, reason=meta["service_code"], **{**meta, "execution_id": entry.get("execution_id") or meta["execution_id"]})
        if 400 <= r.status_code < 500:
            drop(verdict_on_key=r.status_code in (403, 404, 409, 422))           # rechazo definitivo: sin reserva, o liberada como NOT_STARTED
            code = GOVERNED_REFUSED if r.status_code in (403, 409) else (NOT_STARTED if r.status_code in (400, 413, 415) else HTTP_ERROR)
            raise VanHausError(code, **meta)
        raise VanHausError(HTTP_ERROR, reason=EXECUTION_PENDING, **meta)         # 5xx u otro: incierto, la identidad se conserva

    def _governed_get_raw(self, client: httpx.Client, path: str, ledger: "GovernedLedger", entry: dict) -> tuple[bytes, httpx.Response]:
        """UNA lectura (estado o resultado). Nunca reserva, ejecuta ni consume. Un fallo deja la ejecución registrada; si el servicio la declara
        inexistente para esta aplicación (404) o su resultado ya no está en custodia (410), queda BLOQUEADA: no se reemplaza por otra ejecución."""
        xid = entry.get("execution_id")
        try:
            r = client.get(path, headers={"Accept": "application/json"})
            data = r.content
        except httpx.TimeoutException:
            raise VanHausError(TIMEOUT_ERROR, reason=EXECUTION_PENDING, execution_id=xid) from None
        except httpx.ConnectError as exc:
            raise VanHausError(TLS_ERROR if _is_tls(exc) else TRANSPORT_ERROR, reason=EXECUTION_PENDING, execution_id=xid) from None
        except httpx.HTTPError:
            raise VanHausError(TRANSPORT_ERROR, reason=EXECUTION_PENDING, execution_id=xid) from None
        if r.status_code == 200:
            return data, r
        doc = _json(data)
        meta = {"http_status": r.status_code, "service_code": _service_code(doc), "body_shape": _body_shape(data, doc),
                "retry_after_present": "retry-after" in r.headers, "execution_id": xid}
        if r.status_code in (404, 410):
            why = meta["service_code"] if meta["service_code"] in PRIOR_EXECUTION_CODES else ("RESULT_GONE" if r.status_code == 410 else "EXECUTION_UNKNOWN")
            ledger.block(entry, why)
            raise VanHausError(RESULT_UNAVAILABLE, reason=why, **meta)
        raise VanHausError(UNAUTHORIZED if r.status_code == 401 else HTTP_ERROR, reason=EXECUTION_PENDING, **meta)

    def _follow(self, client: httpx.Client, xid: str, ledger: "GovernedLedger", entry: dict) -> dict:
        """Lee el estado hasta uno concluyente. Solo LEE. Pasado ``GOVERNED_WAIT_S`` la ejecución sigue registrada (``TIMEOUT`` /
        ``EXECUTION_PENDING``) y el próximo intento retoma el seguimiento de la MISMA ejecución."""
        deadline, i = time.monotonic() + GOVERNED_WAIT_S, 0
        while True:
            data, _r = self._governed_get_raw(client, f"{GOVERNED_PREFIX}/executions/{xid}", ledger, entry)
            doc = _json(data)
            view = doc.get("execution") if isinstance(doc, dict) else None
            if not isinstance(view, dict) or view.get("execution_id") != xid:
                raise VanHausError(RESPONSE_INVALID, http_status=200, reason=EXECUTION_ID_MISMATCH, execution_id=xid)
            if view.get("state") in GOVERNED_CONCLUSIVE:
                return view
            if view.get("state") not in GOVERNED_PENDING:
                raise VanHausError(RESPONSE_INVALID, http_status=200, reason=EXECUTION_STATUS_INVALID, execution_id=xid)
            if time.monotonic() >= deadline:
                raise VanHausError(TIMEOUT_ERROR, reason=EXECUTION_PENDING, execution_id=xid)
            _sleep(GOVERNED_POLL_S[min(i, len(GOVERNED_POLL_S) - 1)])
            i += 1

    def assess(self, body: bytes, *, plan: TransportPlan | None = None, keep: Callable[[dict, bytes], bool] | None = None,
               client_ref: str | None = None, label: str | None = None) -> Response:
        """Fachada Assessment (compatibilidad API-3.1): ``assessment-request/v1`` → ``assessment-response/v1``."""
        return self.post(ASSESSMENT_ENDPOINT, body, RESPONSE_CONTRACT, plan=plan, keep=keep, client_ref=client_ref, label=label)

    def build_catalog(self, body: bytes, *, plan: TransportPlan | None = None, shape_checked: bool = False,
                      keep: Callable[[dict, bytes], bool] | None = None, client_ref: str | None = None, label: str | None = None) -> Response:
        """Fachada Catalog: verifica la forma ``catalog-request/v1`` ANTES de enviar (``REQUEST_INVALID`` sin conexión) y devuelve
        ``catalog-response/v1`` validado. No construye contexto institucional (HCA-2). ``shape_checked`` (CAP-01.B): el constructor
        ``catalog_request_adapter`` YA aplicó ``check_catalog_request`` sobre este mismo cuerpo; evita re-parsear un cuerpo grande."""
        if not shape_checked:
            check_catalog_request(_json(body))
        return self.post(CATALOG_ENDPOINT, body, CATALOG_RESPONSE_CONTRACT, plan=plan, keep=keep, client_ref=client_ref, label=label)


def _sleep(seconds: float) -> None:                                       # inyectable en pruebas
    time.sleep(seconds)


def operation_ref(*parts: str) -> str:
    """``client_ref`` ESTABLE de una operación (servicio, cliente, modelo…). Viaja en el cuerpo, y el digest del cuerpo es la identidad con la que
    ``GovernedLedger`` reconoce un reintento: nada aleatorio por intento, o un resultado incierto se reejecutaría y consumiría dos veces."""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode("ascii")).hexdigest()[:32]


class GovernedLedger:
    """Ejecuciones gobernadas EN CURSO del Hub: por (servicio, digest de los bytes enviados) la ``Idempotency-Key`` y, cuando se conoce, el
    ``execution_id``. Se escribe ANTES de enviar y se borra al cerrar (resultado obtenido o rechazo definitivo). Sin secretos ni cuerpos de request.
    ``blocked``: el resultado de esa solicitud ya no puede recuperarse; no se borra ni se reemplaza sola: una ejecución nueva (que puede consumir otro
    crédito) exige que una persona la habilite (``discard``).
    ``results/``: resultados YA CONSUMIDOS que el Hub todavía no dejó firmes (uno por ``client_ref``), con la identidad de su ejecución.
    Persistido con el mecanismo genérico del Hub (``remote_store.write_through``) para sobrevivir a un reinicio."""

    FIELDS = ("service", "request_digest", "idempotency_key", "execution_id", "created_at", "attempts", "client_ref", "label", "blocked")

    def __init__(self, root: Path):
        self.root = root

    @classmethod
    def for_config(cls) -> "GovernedLedger":
        return cls(Path(config.BASE_DIR) / getattr(config, "VANHAUS_GOVERNED_NAME", "vanhaus-governed") / "pending")

    def _path(self, service: str, digest_hex: str) -> Path:
        return self.root / f"{service}_{digest_hex}.json"

    def _write(self, entry: dict) -> None:
        self._store(self._path(entry["service"], entry["request_digest"]), {k: entry.get(k) for k in self.FIELDS})

    @staticmethod
    def _store(path: Path, doc: dict) -> bool:
        """Escritura atómica. ``True`` si alcanzó la durabilidad configurada (Spaces confirmado, o local cuando no hay persistencia remota)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(doc, ensure_ascii=False)
        try:
            from core import remote_store
            return remote_store.write_through(path, text) == remote_store.DURABLE_REMOTE or not remote_store.write_enabled()
        except Exception:                                                    # noqa: BLE001 — sin almacén durable: escritura local atómica
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            return False

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
            from core import remote_store
            remote_store.delete_path(path)
        except Exception:                                                    # noqa: BLE001
            pass

    # --- resultados consumidos que el Hub aún no dejó firmes ---
    def _result_path(self, service: str, client_ref: str) -> Path:
        return self.root.parent / "results" / f"{service}_{client_ref}.json"

    def keep_result(self, entry: dict, client_ref: str, operation: str, data: bytes) -> bool:
        """Guarda el resultado de una ejecución consumida con su identidad. ``operation``: huella de lo pedido (solo se reutiliza para lo mismo)."""
        return self._store(self._result_path(entry["service"], client_ref), {
            **{k: entry.get(k) for k in self.FIELDS}, "client_ref": client_ref, "operation": operation,
            "result_digest": hashlib.sha256(data).hexdigest(),
            "result_gzip_b64": base64.b64encode(gzip.compress(data, compresslevel=GZIP_LEVEL, mtime=0)).decode("ascii")})

    def kept_result(self, service: str, client_ref: str, operation: str) -> dict | None:
        """El resultado guardado para ESA operación (``{"entry", "data"}``) o ``None``. Íntegro: se verifica su digest. Ilegible ⇒
        ``RESULT_UNAVAILABLE``: ya se consumió y no puede recuperarse, así que tampoco se vuelve a pedir solo."""
        try:
            doc = json.loads(self._result_path(service, client_ref).read_text(encoding="utf-8"))
            if doc.get("operation") != operation:
                return None
            data = gzip.decompress(base64.b64decode(doc["result_gzip_b64"]))
            if hashlib.sha256(data).hexdigest() != doc["result_digest"]:
                raise ValueError("digest")
        except FileNotFoundError:
            return None
        except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError, zlib.error) as exc:
            log.error("vanhaus-governed: resultado guardado ilegible (%s)", type(exc).__name__)
            raise VanHausError(RESULT_UNAVAILABLE, reason=STORED_RESULT_UNREADABLE) from None
        return {"entry": {k: doc.get(k) for k in self.FIELDS}, "data": data}

    def release_results(self, service: str, client_refs: Any = None, *, operation: str | None = None) -> int:
        """El resultado ya está firme en el Hub: descarta lo guardado (todos los de ``service`` o los de ``client_refs``; con ``operation``, solo si
        lo guardado es de ESA operación)."""
        paths = [self._result_path(service, r) for r in client_refs] if client_refs is not None else \
            list((self.root.parent / "results").glob(f"{service}_*.json"))
        n = 0
        for p in paths:
            if not p.is_file():
                continue
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                if operation is not None and doc["operation"] != operation:
                    continue
                self._remove(self._path(service, str(doc["request_digest"])))
            except (OSError, ValueError, KeyError, TypeError):
                if operation is not None:
                    continue
            self._remove(p)
            n += 1
        return n

    def open(self, service: str, digest_hex: str, *, client_ref: str | None = None, label: str | None = None) -> dict:
        """La identidad pendiente de ESOS bytes, o una nueva. Nunca una nueva si la registrada no puede leerse o si ``client_ref`` tiene otra
        solicitud enviada y sin cerrar (el contenido cambió): se lanza ``RESULT_UNAVAILABLE``."""
        path = self._path(service, digest_hex)
        fresh = {"service": service, "request_digest": digest_hex, "idempotency_key": f"hub-{uuid.uuid4().hex}", "execution_id": None,
                 "created_at": time.time(), "attempts": 0, "client_ref": client_ref, "label": label, "blocked": None}
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            if entry.get("service") == service and entry.get("request_digest") == digest_hex and isinstance(entry.get("idempotency_key"), str):
                return entry
            raise ValueError("identity")
        except FileNotFoundError:
            pass
        except OSError:
            raise VanHausError(RESULT_UNAVAILABLE, reason=IDENTITY_UNREADABLE) from None
        except (ValueError, AttributeError):                                 # había una solicitud y su identidad se dañó: no se sabe si consumió
            self._write({**fresh, "blocked": IDENTITY_UNREADABLE})
            raise VanHausError(RESULT_UNAVAILABLE, reason=IDENTITY_UNREADABLE) from None
        for other in (self.pending() if client_ref else []):
            if other.get("service") == service and other.get("client_ref") == client_ref and self._unresolved(other):
                raise VanHausError(RESULT_UNAVAILABLE, reason=other.get("blocked") or REQUEST_CHANGED, execution_id=other.get("execution_id"))
        self._write(fresh)
        return fresh

    @staticmethod
    def _unresolved(entry: dict) -> bool:
        return bool(entry.get("blocked") or entry.get("execution_id") or int(entry.get("attempts") or 0) > 0)

    def block(self, entry: dict, reason: str) -> None:
        entry["blocked"] = reason
        self._write(entry)

    def attempt(self, entry: dict) -> None:
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        self._write(entry)

    def bind(self, entry: dict, execution_id: str) -> None:
        if entry.get("execution_id") != execution_id:
            entry["execution_id"] = execution_id
            self._write(entry)

    def close(self, entry: dict) -> None:
        self._remove(self._path(entry["service"], entry["request_digest"]))

    def pending(self) -> list[dict]:
        out = []
        for p in (sorted(self.root.glob("*.json")) if self.root.is_dir() else []):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return out


    # --- habilitación CONSCIENTE de una ejecución nueva ---
    def held(self) -> list[dict]:
        """Solicitudes sin cerrar y resultados guardados sin aplicar, para mostrarlos a una persona. Sin claves de idempotencia ni contenidos."""
        out = [{"id": f"{e.get('service')}_{e.get('request_digest')}", "kind": "blocked" if e.get("blocked") else "pending",
                **{k: e.get(k) for k in ("service", "label", "execution_id", "created_at", "blocked")}} for e in self.pending() if self._unresolved(e)]
        results = self.root.parent / "results"
        for p in (sorted(results.glob("*.json")) if results.is_dir() else []):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                doc = doc if isinstance(doc, dict) else {}
            except (OSError, ValueError):
                doc = {}
            out.append({"id": p.stem, "kind": "stored" if doc else "blocked", "service": p.stem.split("_")[0], "label": doc.get("label"),
                        "execution_id": doc.get("execution_id"), "created_at": doc.get("created_at"), "blocked": None if doc else STORED_RESULT_UNREADABLE})
        return out

    def discard(self, held_id: str) -> bool:
        """DECISIÓN de una persona: olvida esa solicitud (y lo guardado de la misma operación). El próximo intento será una ejecución NUEVA, que puede
        consumir otro crédito. Nada del Hub lo llama por su cuenta."""
        if held_id not in {h["id"] for h in self.held()}:
            return False
        service, _, key = held_id.partition("_")
        refs = {key} | {str(e["client_ref"]) for e in self.pending()
                        if f"{e.get('service')}_{e.get('request_digest')}" == held_id and e.get("client_ref")}
        for e in self.pending():
            if e.get("service") == service and (e.get("request_digest") == key or e.get("client_ref") in refs):
                self.close(e)
        for ref in refs:
            if self._result_path(service, ref).is_file():
                self._remove(self._result_path(service, ref))
        return True


def failure_code(exc: "VanHausError") -> str:
    """Código estable de un fallo para registros y mensajes: ``<código>:<status>``; un rechazo de autorización lleva el código de gobierno del
    servicio (``GOVERNED_REFUSED:NO_ENTITLEMENT``, ``…:SCOPE_DENIED``) y un resultado incierto se marca ``…:EXECUTION_PENDING``."""
    if exc.code == GOVERNED_REFUSED and exc.service_code:
        return f"{exc.code}:{exc.service_code}"
    if exc.code == RESULT_UNAVAILABLE:
        return f"{exc.code}:{exc.reason}"
    base = exc.code if exc.http_status is None else f"{exc.code}:{exc.http_status}"
    return f"{base}:{EXECUTION_PENDING}" if exc.reason == EXECUTION_PENDING else base


def _is_tls(exc: BaseException) -> bool:
    seen, e = 0, exc
    while e is not None and seen < 8:
        if isinstance(e, ssl.SSLError):
            return True
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False


# ─────────────────────────── Installation (incremento 1: SOLO lectura) ───────────────────────────
# Superficie ``/api/v1/governed/installation`` del Engine. MISMA credencial única ``VANHAUS_API_KEY`` (``vhk_``, Bearer) con alcance ``installation``
# emitida por el Control Plane; el Engine rechaza Basic ahí (401). Mismo destino y protecciones que arriba (host autorizado o loopback de desarrollo,
# TLS verificado, ``trust_env=False``, sin redirects ni reintentos, errores con códigos estables, jamás registra la clave ni cuerpos).
# Endpoints CERRADOS de lectura; ninguna llamada mutativa existe en este cliente.
INSTALLATION_PREFIX = "/api/v1/governed/installation"
INSTALLATION_SUPPLIES_ENDPOINT = INSTALLATION_PREFIX + "/supplies"
INSTALLATION_READ_ENDPOINTS = frozenset({INSTALLATION_SUPPLIES_ENDPOINT})
# Escritura ÚNICA permitida: entrega de un paquete ``installation-supply/v1`` (recepción de VanHaus, ``POST …/supplies``). Nada de crear/aprobar/ejecutar.
INSTALLATION_WRITE_ENDPOINTS = frozenset({INSTALLATION_SUPPLIES_ENDPOINT})
INSTALLATION_DELIVERY_TIMEOUT = httpx.Timeout(connect=5.0, read=60.0, write=60.0, pool=5.0)
SUPPLY_CONTRACT = "installation-supply/v1"
DELIVERY_INVALID = "DELIVERY_INVALID"
INSTALLATION_TIMEOUT = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0)
INSTALLATION_KEY_PATTERN = API_KEY_PATTERN                              # la MISMA credencial de aplicación
SUPPLY_ID_PATTERN = r"^sup_[0-9a-f]{16}$"
SUPPLIES_INVALID = "SUPPLIES_INVALID"
# Recorrido guiado (contrato desplegado Engine e7f66cb): rutas CERRADAS, nada fuera de esta lista. Sin herramientas de desarrollo (``interrupt``).
_IID, _EID = r"ins_[0-9a-z]{1,28}", r"exe_[0-9a-z_]{1,64}"
FLOW_ROUTES = (
    ("GET", r"/installations"), ("POST", r"/installations"), ("GET", rf"/installations/{_IID}"),
    *(("POST", rf"/installations/{_IID}/{v}") for v in ("space", "location", "decisions", "approve", "execute", "stop", "inventory", "scope", "revisions")),
    ("POST", rf"/installations/{_IID}/revision/cancel"),                                    # cancelar SOLO la ampliación en curso   # revisions: «Agregar componentes»
    ("POST", rf"/installations/{_IID}/executions/{_EID}/resume"),
    # Lecturas de seguimiento: eventos de la operación en curso y detalle de una ejecución terminada (tiempos, espacio, registro de custodia).
    ("GET", rf"/installations/{_IID}/operation/events\?since=[0-9]{{1,9}}"), ("GET", rf"/installations/{_IID}/executions/{_EID}"),
    # Lectura pública de Spaces (``installation-spaces/v1``): listado del tenant y verificación ESPECÍFICA de UN Space, con la conexión del
    # miembro en el cuerpo. Solo lecturas; en desarrollo las responde el arnés local con datos sintéticos.
    ("POST", r"/spaces"), ("POST", r"/spaces/[A-Za-z0-9_]{1,64}"),
)


@dataclass(frozen=True)
class InstallationSettings:
    base_url: str
    api_key: str

    def __repr__(self) -> str:                                            # nunca expone la clave
        return f"InstallationSettings(base_url={self.base_url!r}, api_key=<redacted>)"


def installation_settings_from_config() -> tuple[InstallationSettings | None, str | None]:
    """(InstallationSettings, None) o (None, motivo estable): ``NOT_CONFIGURED`` (sin clave), ``CONFIG_INCOMPLETE`` (clave sin destino),
    ``DESTINATION_NOT_AUTHORIZED`` o ``CREDENTIALS_NOT_REPRESENTABLE`` (la clave no tiene la forma ``vhk_``)."""
    key = getattr(config, "VANHAUS_API_KEY", "") or ""                   # credencial ÚNICA (Assessment, Catalog e Installation)
    if not key:
        return None, "NOT_CONFIGURED"
    url = config.VANHAUS_API_BASE_URL
    if not url:
        return None, "CONFIG_INCOMPLETE"
    base = _destination(url)
    if base is None:
        return None, "DESTINATION_NOT_AUTHORIZED"
    if not re.match(INSTALLATION_KEY_PATTERN, key):
        return None, "CREDENTIALS_NOT_REPRESENTABLE"
    return InstallationSettings(base_url=base, api_key=key), None


class InstallationClient:
    """Cliente de LECTURA de Installation. Una solicitud por llamada, sin reintentos. ``transport`` solo para pruebas (simulado)."""

    def __init__(self, settings: InstallationSettings, *, transport: httpx.BaseTransport | None = None):
        self._settings = settings
        self._transport = transport

    def _client(self) -> httpx.Client:
        s = self._settings
        return httpx.Client(base_url=s.base_url, auth=_Bearer(s.api_key), verify=True, trust_env=False, follow_redirects=False,
                            timeout=INSTALLATION_TIMEOUT, transport=self._transport)

    def _get(self, endpoint: str) -> dict:
        if endpoint not in INSTALLATION_READ_ENDPOINTS:
            raise VanHausError(CONFIG_INVALID, reason=ENDPOINT_NOT_ALLOWED)
        return self._send("GET", endpoint)

    def _send(self, method: str, endpoint: str, body: bytes | None = None) -> dict:
        try:
            with self._client() as client:
                if method == "GET":
                    r = client.get(endpoint, headers={"Accept": "application/json"})
                else:
                    r = client.post(endpoint, content=body, timeout=INSTALLATION_DELIVERY_TIMEOUT,
                                    headers={"Accept": "application/json", "Content-Type": "application/json"})
                data = r.content
        except httpx.TimeoutException:
            raise VanHausError(TIMEOUT_ERROR) from None
        except httpx.ConnectError as exc:
            raise VanHausError(TLS_ERROR if _is_tls(exc) else TRANSPORT_ERROR) from None
        except httpx.HTTPError:
            raise VanHausError(TRANSPORT_ERROR) from None
        doc = _json(data)
        meta = {"http_status": r.status_code, "service_code": _service_code(doc), "body_shape": _body_shape(data, doc),
                "retry_after_present": "retry-after" in r.headers}
        if 300 <= r.status_code < 400:
            raise VanHausError(REDIRECT_REFUSED, **meta)
        if r.status_code == 401:
            raise VanHausError(UNAUTHORIZED, **meta)
        if r.status_code == 503 and meta["service_code"] == ENGINE_BUSY:
            raise VanHausError(ENGINE_BUSY, **meta)
        if r.status_code not in (200, 201):
            raise VanHausError(HTTP_ERROR, **meta)
        if not isinstance(doc, dict):
            raise VanHausError(RESPONSE_INVALID, http_status=r.status_code, reason=NOT_JSON)
        return doc

    def deliver_supply(self, document: dict) -> dict:
        """Entrega UN paquete ``installation-supply/v1`` (``POST …/supplies``) y devuelve ``{supply_id, state}``. El cuerpo es el documento tal cual
        (JSON canónico); la organización la determina VanHaus por la API Key. El ``supply_id`` devuelto debe ser la huella del documento enviado: otra
        cosa es ``RESPONSE_INVALID`` (fail-closed). Una sola solicitud, sin reintentos; reenviar el mismo paquete es idempotente del lado de VanHaus."""
        if not isinstance(document, dict) or document.get("contract") != SUPPLY_CONTRACT:
            raise VanHausError(CONFIG_INVALID, reason=DELIVERY_INVALID)
        endpoint = INSTALLATION_SUPPLIES_ENDPOINT
        if endpoint not in INSTALLATION_WRITE_ENDPOINTS:
            raise VanHausError(CONFIG_INVALID, reason=ENDPOINT_NOT_ALLOWED)
        body = supply_canonical(document)
        doc = self._send("POST", endpoint, body)
        sid = doc.get("supply")
        if not isinstance(sid, str) or sid != supply_id_of(document):
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=DELIVERY_INVALID)
        state = doc.get("state") if isinstance(doc.get("state"), str) else None
        return {"supply_id": sid, "state": state}

    def flow(self, method: str, path: str, body: dict | None = None) -> dict:
        """Recorrido guiado: UNA solicitud a una ruta CERRADA del contrato (``FLOW_ROUTES``). VanHaus conserva planificación, hashes, aprobación
        técnica, ejecución, custodia y medición; esto solo transporta. Un rechazo conserva estado HTTP y código del servicio para mostrarlo tal cual."""
        if not any(m == method and re.fullmatch(rx, path) for m, rx in FLOW_ROUTES):
            raise VanHausError(CONFIG_INVALID, reason=ENDPOINT_NOT_ALLOWED)
        data = None if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self._send(method, INSTALLATION_PREFIX + path, data)

    def supplies(self) -> list[dict]:
        return self.listing()[0]

    def listing(self) -> tuple[list[dict], dict | None]:
        """``(paquetes, derechos)`` de UNA lectura de ``GET …/supplies``. Los derechos salen SOLO del campo explícito ``rights`` de esa respuesta
        (forma ``meter.consumption`` del Control Plane: ``active``, ``rights``, ``available_units``, ``consumed``, ``committed``); nunca se
        deducen de la lista. Ausente ⇒ ``None``; con forma inválida ⇒ ``{"invalid": True}`` (no se lee como derecho)."""
        """Paquetes instalables de la organización de la clave (``GET …/supplies``), validados: ``supply`` exacto y textos acotados. Una forma
        inesperada es ``RESPONSE_INVALID`` (fail-closed: nunca se completa ni se recorta en silencio). Listar NO acredita derechos de ejecución."""
        doc = self._get(INSTALLATION_SUPPLIES_ENDPOINT)
        items = doc.get("supplies")
        rights = _rights(doc.get("rights")) if "rights" in doc else None
        if not isinstance(items, list):
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=SUPPLIES_INVALID)
        out: list[dict] = []
        for it in items:
            if not isinstance(it, dict) or not isinstance(it.get("supply"), str) or not re.match(SUPPLY_ID_PATTERN, it["supply"]):
                raise VanHausError(RESPONSE_INVALID, http_status=200, reason=SUPPLIES_INVALID)
            rec = {"supply_id": it["supply"]}
            for k in ("label", "root", "space", "distribution", "nota"):
                v = it.get(k)
                if v is not None and (not isinstance(v, str) or len(v) > 2000):
                    raise VanHausError(RESPONSE_INVALID, http_status=200, reason=SUPPLIES_INVALID)
                rec[k] = v
            out.append(rec)
        return out, rights


def supply_canonical(document: dict) -> bytes:
    """Bytes canónicos de un paquete: MISMA forma que VanHaus (``productive.canonical``: claves ordenadas, UTF-8, sin espacios)."""
    import json as _json_mod
    return _json_mod.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def supply_id_of(document: dict) -> str:
    """``supply_id`` que VanHaus asigna a un paquete: ``sup_`` + sha256 de sus bytes canónicos [:16] (``productive.supply_id``)."""
    import hashlib as _hashlib
    return "sup_" + _hashlib.sha256(supply_canonical(document)).hexdigest()[:16]


def _rights(raw) -> dict:
    """Derechos comerciales de Installation tal como los informa el Control Plane. Fail-closed: cualquier forma inesperada es ``invalid``."""
    def count(v):
        return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**9
    if not isinstance(raw, dict) or not isinstance(raw.get("rights"), bool) or not count(raw.get("available_units")):
        return {"invalid": True}
    if "active" in raw and not isinstance(raw["active"], bool):
        return {"invalid": True}
    out = {"active": raw.get("active"), "rights": raw["rights"], "available_units": raw["available_units"]}
    for k in ("consumed", "committed"):
        if k in raw:
            if not count(raw[k]):
                return {"invalid": True}
            out[k] = raw[k]
    return out
