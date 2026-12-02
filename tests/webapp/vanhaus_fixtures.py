"""Piezas compartidas de las pruebas del consumidor del servicio metodológico (CIS-01). Sin red, sin engine.vanhaus.co, sin SAP, sin credenciales reales.

El "remoto" simulado (``httpx.MockTransport``) ejecuta el MISMO motor institucional sobre los archivos que viajan en el cuerpo (así se verifica de punta a
punta que la petición preserva bytes, rutas y contexto) y devuelve la forma ``assessment-operation/v1``. Toda operación REMOTE consulta primero
``GET /api/v1/capabilities`` (negociación automática, CIS-01 C): ``transport_for`` lo responde con capacidades sintéticas (gzip anunciado, límites
amplios) salvo que el handler lo atienda. ``seen`` registra solo las operaciones; ``seen.caps`` las consultas de capacidades.
Extraído del módulo de pruebas SHADOW AD_HOC (API-3.1), retirado con el mecanismo SHADOW en CIS-01.
"""
from __future__ import annotations

import base64
import copy
import gzip
import json
import tempfile
from pathlib import Path

import httpx
import pytest

import config
from tests.webapp.test_datasphere_assessment import SECRET, VALID, fake_export  # noqa: F401  (fixture reutilizado)
from tools.catalog.methodological_judgment import evaluate_judgment
from tools.catalog.modeling_assessment import shadow as ma_shadow
from webapp.services import assessment_service as asvc
from webapp.services import datasphere_assessment_service as svc
from webapp.services import vanhaus_client as vh

VH_SECRET = "vh-SYNTHETIC-secret-000"
VH_URL, VH_ID = "https://engine.vanhaus.co", "danwor-hub-test"
CONN_EXTRA = {"host": "SYNTH-HOST-SHOULD-NOT-TRAVEL.invalid", "technicalUser": "SYNTH_TECH_USER", "description": "ficha sintética"}
MIB = 1024 * 1024


def caps_doc(*, gzip_ok: bool = True, max_body: int = 16 * MIB, max_decoded: int = 44 * MIB, max_files: int = 5000,
             max_file: int = 8 * MIB) -> dict:
    return {"contract": "service-capabilities/v1",
            "transport": {"request_content_encodings": ["identity", "gzip"] if gzip_ok else ["identity"], "max_body_bytes": max_body,
                          "max_decoded_body_bytes": max_decoded, "max_files": max_files, "max_file_bytes": max_file}}


def set_integration(monkeypatch, url: str = VH_URL, cid: str = VH_ID, secret: str = VH_SECRET) -> None:
    """Configuración de integración (las ÚNICAS tres variables). Vacías = LOCAL."""
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", url)
    monkeypatch.setattr(config, "VANHAUS_CLIENT_ID", cid)
    monkeypatch.setattr(config, "VANHAUS_CLIENT_SECRET", secret)


def clear_integration(monkeypatch) -> None:
    set_integration(monkeypatch, "", "", "")


def _vals():
    return svc.FormValues(host=VALID["host"], token_url=VALID["token_url"], client_id=VALID["datasphere_client_id"], space=VALID["space"],
                          root_object=VALID["datasphere_root_object"], client=VALID["client"])


@pytest.fixture()
def remote_env(monkeypatch, fake_export):  # noqa: F811
    """REMOTE (configuración completa) + fichas de conexión sintéticas COMPLETAS materializadas en el workspace (como lo hace el Hub en vivo)."""
    set_integration(monkeypatch)

    def materialize(pool_dir, values, client_secret):
        d = Path(pool_dir) / "Conexiones"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"conn_space_{values.space}.json").write_text(json.dumps([{"name": "S4PREM", "typeId": "SAPS4HANAOP", **CONN_EXTRA}, 7]), encoding="utf-8")
        (d / f"conn_space_{values.space}_S4PREM.json").write_text(json.dumps({"name": "S4PREM", "typeId": "SAPS4HANAOP", **CONN_EXTRA}), encoding="utf-8")
        return 2
    monkeypatch.setattr(svc, "_materialize_live_connections", materialize)
    return fake_export


def _remote_operation(body: bytes) -> dict:
    """Remoto SIMULADO: reconstruye el pool desde el cuerpo y aplica el MISMO motor (paridad esperada). Forma ``assessment-operation/v1``."""
    req = json.loads(body)
    pool = req["pool"]
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        for f in pool["files"]:
            p = root / f["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(base64.b64decode(f["content_b64"]))
        ext: dict = {}
        prof, code = asvc.assess_evidence_root(root, pool["client"], pool["root_object"], pool["domain"], evidence_scope=pool.get("evidence_scope"),
                                               root_type=pool.get("root_type"), extensions_out=ext)
        _k, group = ma_shadow.select_pool(root, pool["client"], pool["domain"])
        sig = ma_shadow.pool_signature(root, [*group["jsons"], *group["txts"]])
    assert code is None
    j = evaluate_judgment(copy.deepcopy(prof), ruleset=req["ruleset"])
    return {"operation_version": "assessment-operation/v1", "mode": "BASELINE_PARITY", "path": "AD_HOC",
            "execution": {"status": "SUCCEEDED", "stage": "JUDGMENT", "error_code": None, "error_detail": None},
            "assessment": {"execution": {"status": "SUCCEEDED"}, "assessment": prof, "meta": {"pool_signature": sig, "evidence_extensions": ext}},
            "judgment_invoked": True, "judgment": {"execution": {"status": "SUCCEEDED"}, "judgment": j}}


def _ok(op: dict, *, status=200) -> httpx.Response:
    return httpx.Response(status, json={"contract": "assessment-response/v1", "execution_id": "exec-synth-1", "operation": op},
                          headers={"X-VanHaus-Execution-Id": "exec-synth-1"})


class Seen(list):
    """Solicitudes de OPERACIÓN observadas (``list``); ``caps`` = consultas de capacidades."""

    def __init__(self):
        super().__init__()
        self.caps: list[httpx.Request] = []


def transport_for(handler, *, caps=None) -> tuple[httpx.MockTransport, Seen]:
    """MockTransport que atiende ``GET /api/v1/capabilities`` (``caps``: dict, ``httpx.Response`` o callable; por defecto ``caps_doc()``) y delega el
    resto a ``handler``."""
    seen = Seen()

    def h(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == vh.CAPABILITIES_ENDPOINT:
            seen.caps.append(request)
            c = caps_doc() if caps is None else caps
            if callable(c) and not isinstance(c, httpx.Response):
                return c(request)
            return c if isinstance(c, httpx.Response) else httpx.Response(200, json=c)
        if request.headers.get("content-encoding") == "gzip":       # el servidor simulado decodifica como VanHaus (el header se conserva)
            request = httpx.Request(request.method, request.url, headers=request.headers, content=gzip.decompress(request.content))
        seen.append(request)
        return handler(request)
    return httpx.MockTransport(h), seen


def _transport(monkeypatch, handler, *, caps=None) -> Seen:
    """Sustituye el cliente por uno con transporte simulado (también el que usa la validación temprana)."""
    mock, seen = transport_for(handler, caps=caps)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: _REAL_CLIENT(s, transport=mock))
    return seen


_REAL_CLIENT = vh.VanHausClient


def _persisted(out) -> dict:
    return svc.load_result(out.result_id)
