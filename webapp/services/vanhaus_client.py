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
"""
from __future__ import annotations

import json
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


def _visible_ascii(v: str) -> bool:
    return bool(v) and all(0x21 <= ord(c) <= 0x7E for c in v)


def settings_from_config() -> tuple[Settings | None, str | None]:
    """(Settings, None) o (None, motivo estable). Valida el destino y que las credenciales sean representables en HTTP Basic."""
    url, cid, secret = config.VANHAUS_API_BASE_URL, config.VANHAUS_CLIENT_ID, config.VANHAUS_CLIENT_SECRET
    if not (url and cid and secret):
        return None, "INCOMPLETE"
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in AUTHORIZED_HOSTS or parts.username or parts.password or parts.port
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        return None, "DESTINATION_NOT_AUTHORIZED"
    if not _visible_ascii(cid) or ":" in cid or not _visible_ascii(secret):
        return None, "CREDENTIALS_NOT_REPRESENTABLE"
    return Settings(base_url=f"https://{parts.hostname}", client_id=cid, client_secret=secret), None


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
    if isinstance(doc, dict) and doc.get("contract") == SERVICE_ERROR_CONTRACT and isinstance(doc.get("error"), dict):
        return BODY_SERVICE_ERROR
    return BODY_JSON_OTHER


def _service_code(doc: Any) -> str | None:
    """Código de servicio SOLO si el cuerpo es un ``service-error/v1`` válido; cualquier otra forma no aporta código (no se infiere)."""
    if isinstance(doc, dict) and doc.get("contract") == SERVICE_ERROR_CONTRACT and isinstance(doc.get("error"), dict):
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

    def post(self, endpoint: str, body: bytes, response_contract: str) -> Response:
        """Transporte compartido. ``endpoint`` y ``response_contract`` deben ser un par de ``ENDPOINTS``; si no, ``CONFIG_INVALID`` SIN conexión."""
        if ENDPOINTS.get(endpoint) != response_contract:
            raise VanHausError(CONFIG_INVALID, reason=ENDPOINT_NOT_ALLOWED)
        s = self._settings
        try:
            with httpx.Client(base_url=s.base_url, auth=httpx.BasicAuth(s.client_id, s.client_secret), verify=True, trust_env=False,
                              follow_redirects=False, timeout=TIMEOUT, transport=self._transport) as client:
                t = time.perf_counter()
                r = client.post(endpoint, content=body, headers={"Content-Type": "application/json"})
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
        return Response(status=200, body=doc, execution_id=header_id or body_id, response_bytes=len(data), rtt_s=rtt)

    def assess(self, body: bytes) -> Response:
        """Fachada Assessment (compatibilidad API-3.1): ``assessment-request/v1`` → ``assessment-response/v1``."""
        return self.post(ASSESSMENT_ENDPOINT, body, RESPONSE_CONTRACT)

    def build_catalog(self, body: bytes) -> Response:
        """Fachada Catalog: verifica la forma ``catalog-request/v1`` ANTES de enviar (``REQUEST_INVALID`` sin conexión) y devuelve
        ``catalog-response/v1`` validado. No construye contexto institucional (HCA-2)."""
        check_catalog_request(_json(body))
        return self.post(CATALOG_ENDPOINT, body, CATALOG_RESPONSE_CONTRACT)


def _is_tls(exc: BaseException) -> bool:
    seen, e = 0, exc
    while e is not None and seen < 8:
        if isinstance(e, ssl.SSLError):
            return True
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False
