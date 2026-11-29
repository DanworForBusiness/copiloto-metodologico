"""Cliente HTTP del VanHaus Methodological Engine (API-3.1). ÚNICO punto de contacto del Hub con ``POST /api/v1/assessment``.

Contrato: ``assessment-request/v1`` → ``assessment-response/v1`` (envuelve ``assessment-operation/v1``) | ``service-error/v1``
(``{"contract","execution_id","error":{"code","reason"}}``); header ``X-VanHaus-Execution-Id``. Contrastado con VanHaus @ 2e9dca28
(``app/service/transport.py``, ``app/api/v1/assessment.py``).

Seguridad (fail closed, nunca compromete el motor LOCAL):
  * destino SOLO desde configuración (``VANHAUS_API_BASE_URL``), nunca desde parámetros del usuario; debe ser exactamente
    ``https://<host autorizado>`` (sin userinfo, puerto, path, query ni fragmento) y el host debe estar en ``AUTHORIZED_HOSTS``;
  * HTTP Basic sobre HTTPS con TLS verificado, ``trust_env=False`` (sin proxies ni certificados del entorno), ``follow_redirects=False``
    (un 3xx es un fallo: las credenciales nunca se reenvían), timeouts explícitos y SIN reintentos;
  * jamás registra credenciales, headers ni cuerpos; los errores se reportan con códigos estables.
Las pruebas inyectan un transporte simulado (``httpx.MockTransport``) sin relajar estas validaciones.
"""
from __future__ import annotations

import json
import ssl
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

import config

AUTHORIZED_HOSTS = frozenset({"engine.vanhaus.co"})
ENDPOINT = "/api/v1/assessment"
REQUEST_CONTRACT = "assessment-request/v1"
RESPONSE_CONTRACT = "assessment-response/v1"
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


class VanHausError(Exception):
    """Fallo técnico de integración. ``code`` estable; ``http_status``/``service_code`` si existen. Nunca contiene credenciales ni cuerpos."""

    def __init__(self, code: str, *, http_status: int | None = None, service_code: str | None = None):
        super().__init__(code)
        self.code, self.http_status, self.service_code = code, http_status, service_code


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


class VanHausClient:
    """Cliente sincrónico, una solicitud por llamada, sin reintentos. ``transport`` solo para pruebas (simulado)."""

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None):
        self._settings = settings
        self._transport = transport

    def assess(self, body: bytes) -> Response:
        s = self._settings
        try:
            with httpx.Client(base_url=s.base_url, auth=httpx.BasicAuth(s.client_id, s.client_secret), verify=True, trust_env=False,
                              follow_redirects=False, timeout=TIMEOUT, transport=self._transport) as client:
                t = time.perf_counter()
                r = client.post(ENDPOINT, content=body, headers={"Content-Type": "application/json"})
                data = r.content
                rtt = time.perf_counter() - t
        except httpx.TimeoutException:
            raise VanHausError(TIMEOUT_ERROR) from None
        except httpx.ConnectError as exc:
            raise VanHausError(TLS_ERROR if _is_tls(exc) else TRANSPORT_ERROR) from None
        except httpx.HTTPError:
            raise VanHausError(TRANSPORT_ERROR) from None
        if 300 <= r.status_code < 400:
            raise VanHausError(REDIRECT_REFUSED, http_status=r.status_code)
        doc = _json(data)
        service_code = ((doc.get("error") or {}).get("code") if isinstance(doc, dict) else None)
        if r.status_code == 401:
            raise VanHausError(UNAUTHORIZED, http_status=401, service_code=service_code)
        if r.status_code == 503 and service_code == ENGINE_BUSY:
            raise VanHausError(ENGINE_BUSY, http_status=503, service_code=service_code)
        if r.status_code != 200:
            raise VanHausError(HTTP_ERROR, http_status=r.status_code, service_code=service_code)
        if not isinstance(doc, dict) or doc.get("contract") != RESPONSE_CONTRACT or not isinstance(doc.get("operation"), dict):
            raise VanHausError(RESPONSE_INVALID, http_status=200)
        return Response(status=200, body=doc, execution_id=r.headers.get("x-vanhaus-execution-id"), response_bytes=len(data), rtt_s=rtt)


def _is_tls(exc: BaseException) -> bool:
    seen, e = 0, exc
    while e is not None and seen < 8:
        if isinstance(e, ssl.SSLError):
            return True
        e, seen = e.__cause__ or e.__context__, seen + 1
    return False


def _json(data: bytes) -> Any:
    try:
        return json.loads(data)
    except ValueError:
        return None
