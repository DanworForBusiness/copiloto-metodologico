"""Cliente HTTP del VanHaus Methodological Engine (API-3.1 → HCA-1). ÚNICO punto de contacto del Hub con VanHaus, compartido por capacidades.

Endpoints ADMITIDOS (cerrados; nunca derivados de evidencia, parámetros del usuario ni configuración de cliente):
  * ``POST /api/v1/assessment``: ``assessment-request/v1`` → ``assessment-response/v1`` (envuelve ``assessment-operation/v1``);
  * ``POST /api/v1/catalog``: ``catalog-request/v1`` → ``catalog-response/v1`` (envuelve ``catalog-operation/v1`` → ``catalog-build/v2``).
Errores de servicio: ``service-error/v1`` (``{"contract","execution_id","error":{"code","reason"}}``); header ``X-VanHaus-Execution-Id``.
Contrastado con VanHaus @ 9f77764d (``app/service/transport.py``, ``app/service/catalog_transport.py``, ``app/api/v1/{assessment,catalog}.py``,
``app/kernel/assessment/operation.py``, ``app/application/catalog_operation.py``, ``app/kernel/catalog/core.py``).

Seguridad (fail closed, nunca compromete el motor LOCAL):
  * destino SOLO desde configuración (``VANHAUS_API_BASE_URL``): exactamente ``https://<host autorizado>`` (sin userinfo, puerto, path, query ni
    fragmento) con el host en ``AUTHORIZED_HOSTS``; el endpoint sale de ``ENDPOINTS`` (otro valor ⇒ ``CONFIG_INVALID`` sin abrir conexión);
  * HTTP Basic sobre HTTPS con TLS verificado, ``trust_env=False`` (sin proxies ni certificados del entorno), ``follow_redirects=False``
    (un 3xx es un fallo: las credenciales nunca se reenvían), timeouts explícitos y SIN reintentos (una solicitud por llamada);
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

CAP-01.B / CIS-01 — negociación AUTOMÁTICA del transporte (``Content-Encoding: gzip``; los contratos JSON ``v1`` NO cambian):
  * el cliente consulta SIEMPRE ``GET /api/v1/capabilities`` (``service-capabilities/v1``, autenticado) ANTES de construir el request y fija un
    ``TransportPlan``: gzip si el servidor lo declara, identity si no. Los límites son EXACTAMENTE los anunciados por el servicio (cuerpo transmitido,
    cuerpo decodificado, cantidad y tamaño de archivos): el consumidor no fija ni recorta dimensionamiento. Un servidor sin el endpoint (404) es
    identity-only sin límites locales (el servicio decide). El plan se decide ANTES de enviar y se registra: no hay reintentos, ni downgrade tras un
    fallo, ni doble ejecución;
  * el cuerpo JSON (y por lo tanto ``request_digest`` y las firmas) es el MISMO en ambas representaciones; gzip es determinista
    (``mtime=0``, nivel 6). Rechazo local por capacidad: ``LIMIT_EXCEEDED`` (``DECODED_BODY_TOO_LARGE`` / ``BODY_TOO_LARGE``) sin conexión.
"""
from __future__ import annotations

import gzip
import json
import logging
import re
import ssl
import time
from collections.abc import Mapping
from dataclasses import dataclass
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

# CAP-01.B — transporte (negociado; CIS-01)
ENCODING_IDENTITY, ENCODING_GZIP = "identity", "gzip"
MIB = 1024 * 1024
GZIP_LEVEL = 6
CAP_GZIP, CAP_NO_GZIP, CAP_ABSENT = "GZIP_ADVERTISED", "GZIP_NOT_ADVERTISED", "CAPABILITIES_ABSENT"

# Motivos (``reason``) estables
NOT_JSON, CONTRACT_MISMATCH, OPERATION_MISSING = "NOT_JSON", "CONTRACT_MISMATCH", "OPERATION_MISSING"
OPERATION_CONTRACT_MISMATCH, EXECUTION_STATUS_INVALID, EXECUTION_ID_MISMATCH = "OPERATION_CONTRACT_MISMATCH", "EXECUTION_STATUS_INVALID", "EXECUTION_ID_MISMATCH"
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
    client_id: str
    client_secret: str

    def __repr__(self) -> str:                                            # nunca expone el secret
        return f"Settings(base_url={self.base_url!r}, client_id={self.client_id!r}, client_secret=<redacted>)"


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
    """(Settings, None) o (None, motivo estable). Valida el destino (producción, o loopback de desarrollo explícito) y que las credenciales sean
    representables en HTTP Basic. Las credenciales M2M se exigen SIEMPRE (también en desarrollo) y se configuran por entorno."""
    url, cid, secret = config.VANHAUS_API_BASE_URL, config.VANHAUS_CLIENT_ID, config.VANHAUS_CLIENT_SECRET
    if not (url and cid and secret):
        return None, "CONFIG_INCOMPLETE"
    base = _destination(url)
    if base is None:
        return None, "DESTINATION_NOT_AUTHORIZED"
    if not _visible_ascii(cid) or ":" in cid or not _visible_ascii(secret):
        return None, "CREDENTIALS_NOT_REPRESENTABLE"
    return Settings(base_url=base, client_id=cid, client_secret=secret), None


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
        return httpx.Client(base_url=s.base_url, auth=httpx.BasicAuth(s.client_id, s.client_secret), verify=True, trust_env=False,
                            follow_redirects=False, timeout=TIMEOUT, transport=self._transport)

    def capabilities(self) -> dict | None:
        """``service-capabilities/v1`` validado, o ``None`` si el servidor no publica el endpoint (404: identity-only). Una solicitud, sin
        reintentos; cualquier otro fallo es un ``VanHausError`` (la operación NO se envía)."""
        try:
            with self._client() as client:
                r = client.get(CAPABILITIES_ENDPOINT)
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
        if r.status_code == 404:
            return None
        if r.status_code == 401:
            raise VanHausError(UNAUTHORIZED, **meta)
        if r.status_code != 200:
            raise VanHausError(HTTP_ERROR, **meta)
        tr = doc.get("transport") if isinstance(doc, dict) else None
        ints = ("max_body_bytes", "max_decoded_body_bytes", "max_files", "max_file_bytes")
        if (not isinstance(doc, dict) or doc.get("contract") != CAPABILITIES_CONTRACT or not isinstance(tr, dict)
                or not isinstance(tr.get("request_content_encodings"), list)
                or any(not isinstance(tr.get(k), int) or isinstance(tr.get(k), bool) or tr.get(k) <= 0 for k in ints)):
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason="CAPABILITIES_INVALID")
        return doc

    def transport_plan(self) -> TransportPlan:
        """Plan de transporte NEGOCIADO (CIS-01): una consulta autenticada de capacidades; gzip si el servidor lo declara, identity si no; límites =
        los anunciados (sin techos del consumidor). Sin endpoint (404) ⇒ ``ABSENT_PLAN``. Lanza ``VanHausError`` si la consulta falla (401, 5xx,
        red, respuesta inválida): sirve también de validación temprana de autenticación y disponibilidad."""
        caps = self.capabilities()
        if caps is None:
            return ABSENT_PLAN
        tr = caps["transport"]
        wire, files, file_bytes = tr["max_body_bytes"], tr["max_files"], tr["max_file_bytes"]
        if ENCODING_GZIP in tr["request_content_encodings"]:
            return TransportPlan(ENCODING_GZIP, wire, max(wire, tr["max_decoded_body_bytes"]), CAP_GZIP, files, file_bytes)
        return TransportPlan(ENCODING_IDENTITY, wire, wire, CAP_NO_GZIP, files, file_bytes)

    def post(self, endpoint: str, body: bytes, response_contract: str, *, plan: TransportPlan | None = None) -> Response:
        """Transporte compartido. ``endpoint`` y ``response_contract`` deben ser un par de ``ENDPOINTS``; si no, ``CONFIG_INVALID`` SIN conexión.
        ``plan`` (CAP-01.B): ``None`` = camino histórico (identity, sin verificaciones nuevas); con plan, límites decodificado/wire verificados
        ANTES de conectar (``LIMIT_EXCEEDED``) y gzip si el plan lo fija. El cuerpo JSON recibido es el mismo en ambas representaciones."""
        if ENDPOINTS.get(endpoint) != response_contract:
            raise VanHausError(CONFIG_INVALID, reason=ENDPOINT_NOT_ALLOWED)
        headers = {"Content-Type": "application/json"}
        wire, stats = body, None
        if plan is not None:
            stats = {**plan.record(), "decoded_bytes": len(body), "wire_bytes": None, "compress_s": None}
            self.last_transport = stats
            if plan.max_decoded_bytes is not None and len(body) > plan.max_decoded_bytes:
                stats["rejected"] = "DECODED_BODY_TOO_LARGE"
                raise VanHausError(LIMIT_EXCEEDED, reason="DECODED_BODY_TOO_LARGE")
            if plan.encoding == ENCODING_GZIP:
                tc = time.perf_counter()
                wire = gzip.compress(body, compresslevel=GZIP_LEVEL, mtime=0)
                stats["compress_s"] = round(time.perf_counter() - tc, 4)
                headers["Content-Encoding"] = ENCODING_GZIP
            stats["wire_bytes"] = len(wire)
            if plan.max_wire_bytes is not None and len(wire) > plan.max_wire_bytes:
                stats["rejected"] = "BODY_TOO_LARGE"
                raise VanHausError(LIMIT_EXCEEDED, reason="BODY_TOO_LARGE")
        try:
            with self._client() as client:
                t = time.perf_counter()
                r = client.post(endpoint, content=wire, headers=headers)
                del wire
                data = r.content
                rtt = time.perf_counter() - t
        except httpx.TimeoutException:
            raise VanHausError(TIMEOUT_ERROR) from None
        except httpx.ConnectError as exc:
            raise VanHausError(TLS_ERROR if _is_tls(exc) else TRANSPORT_ERROR) from None
        except httpx.HTTPError:
            raise VanHausError(TRANSPORT_ERROR) from None
        header_id = r.headers.get("x-vanhaus-execution-id")
        retry_after = "retry-after" in r.headers
        if 300 <= r.status_code < 400:
            raise VanHausError(REDIRECT_REFUSED, http_status=r.status_code, retry_after_present=retry_after)
        doc = _json(data)
        shape, service_code = _body_shape(data, doc), _service_code(doc)
        meta = {"http_status": r.status_code, "service_code": service_code, "body_shape": shape, "retry_after_present": retry_after,
                "execution_id": header_id}
        if r.status_code == 401:
            raise VanHausError(UNAUTHORIZED, **meta)
        if r.status_code == 503 and service_code == ENGINE_BUSY:                # ocupación ACREDITADA por contrato válido
            raise VanHausError(ENGINE_BUSY, **meta)
        if r.status_code != 200:                                                 # p. ej. 504 + Retry-After: HTTP_ERROR, nunca ENGINE_BUSY
            raise VanHausError(HTTP_ERROR, **meta)
        if not isinstance(doc, dict):
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=NOT_JSON if shape in (BODY_NON_JSON, BODY_EMPTY) else CONTRACT_MISMATCH,
                               execution_id=header_id)
        if doc.get("contract") != response_contract:
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=CONTRACT_MISMATCH, execution_id=header_id)
        _VALIDATORS[response_contract](doc)
        body_id = doc.get("execution_id")
        if header_id and body_id and header_id != body_id:
            raise VanHausError(RESPONSE_INVALID, http_status=200, reason=EXECUTION_ID_MISMATCH, execution_id=header_id)
        return Response(status=200, body=doc, execution_id=header_id or body_id, response_bytes=len(data), rtt_s=rtt, transport=stats)

    def assess(self, body: bytes, *, plan: TransportPlan | None = None) -> Response:
        """Fachada Assessment (compatibilidad API-3.1): ``assessment-request/v1`` → ``assessment-response/v1``."""
        return self.post(ASSESSMENT_ENDPOINT, body, RESPONSE_CONTRACT, plan=plan)

    def build_catalog(self, body: bytes, *, plan: TransportPlan | None = None, shape_checked: bool = False) -> Response:
        """Fachada Catalog: verifica la forma ``catalog-request/v1`` ANTES de enviar (``REQUEST_INVALID`` sin conexión) y devuelve
        ``catalog-response/v1`` validado. No construye contexto institucional (HCA-2). ``shape_checked`` (CAP-01.B): el constructor
        ``catalog_request_adapter`` YA aplicó ``check_catalog_request`` sobre este mismo cuerpo; evita re-parsear un cuerpo grande."""
        if not shape_checked:
            check_catalog_request(_json(body))
        return self.post(CATALOG_ENDPOINT, body, CATALOG_RESPONSE_CONTRACT, plan=plan)


def _is_tls(exc: BaseException) -> bool:
    seen, e = 0, exc
    while e is not None and seen < 8:
        if isinstance(e, ssl.SSLError):
            return True
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False


# ─────────────────────────── Installation (incremento 1: SOLO lectura) ───────────────────────────
# Superficie ``/api/v1/governed/installation`` del Engine. Credencial PROPIA: API Key de aplicación ``vhk_`` (Bearer) con alcance ``installation``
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
INSTALLATION_KEY_PATTERN = r"^vhk_[\x21-\x7e]{20,196}$"                  # forma que valida el Engine (``installation_commercial.API_KEY``)
SUPPLY_ID_PATTERN = r"^sup_[0-9a-f]{16}$"
SUPPLIES_INVALID = "SUPPLIES_INVALID"
# Recorrido guiado (contrato desplegado Engine e7f66cb): rutas CERRADAS, nada fuera de esta lista. Sin herramientas de desarrollo (``interrupt``).
_IID, _EID = r"ins_[0-9a-z]{1,28}", r"exe_[0-9a-z_]{1,64}"
FLOW_ROUTES = (
    ("GET", r"/installations"), ("POST", r"/installations"), ("GET", rf"/installations/{_IID}"),
    *(("POST", rf"/installations/{_IID}/{v}") for v in ("space", "location", "decisions", "approve", "execute", "stop", "inventory", "scope")),
    ("POST", rf"/installations/{_IID}/executions/{_EID}/resume"),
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
    key = getattr(config, "VANHAUS_INSTALLATION_API_KEY", "") or ""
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


class _Bearer(httpx.Auth):
    def __init__(self, token: str):
        self._token = token

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request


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
