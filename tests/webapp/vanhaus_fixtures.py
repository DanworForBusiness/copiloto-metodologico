"""Piezas compartidas de las pruebas del consumidor del servicio metodológico (CIS-01). Sin red, sin engine.vanhaus.co, sin SAP, sin credenciales reales.

El "remoto" simulado (``httpx.MockTransport``) ejecuta el MISMO motor institucional sobre los archivos que viajan en el cuerpo (así se verifica de punta a
punta que la petición preserva bytes, rutas y contexto) y devuelve la forma ``assessment-operation/v1``. ``transport_for`` emula la modalidad GOBERNADA
del servicio (``governed-execution/v1``: autorización con ``Idempotency-Key`` + ``Content-Digest`` de los bytes enviados, 202, estado, resultado,
``REPLAY``) alrededor del ``handler``, que sigue respondiendo la OPERACIÓN como antes (recibe la solicitud ya decodificada con la ruta de la operación).
``seen`` registra las operaciones EJECUTADAS; ``seen.governed`` el ciclo completo (autorizaciones, replays, consumos, liberaciones).
Extraído del módulo de pruebas SHADOW AD_HOC (API-3.1), retirado con el mecanismo SHADOW en CIS-01.
"""
from __future__ import annotations

import base64
import copy
import gzip
import hashlib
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

VH_SECRET = "vhk_SYNTHETIC0000000000000000secret"                     # API Key de aplicación SINTÉTICA (forma vhk_)
VH_URL = "https://engine.vanhaus.co"
CONN_EXTRA = {"host": "SYNTH-HOST-SHOULD-NOT-TRAVEL.invalid", "technicalUser": "SYNTH_TECH_USER", "description": "ficha sintética"}
MIB = 1024 * 1024


def caps_doc(*, gzip_ok: bool = True, max_body: int = 16 * MIB, max_decoded: int = 44 * MIB, max_files: int = 5000,
             max_file: int = 8 * MIB) -> dict:
    return {"contract": "service-capabilities/v1",
            "transport": {"request_content_encodings": ["identity", "gzip"] if gzip_ok else ["identity"], "max_body_bytes": max_body,
                          "max_decoded_body_bytes": max_decoded, "max_files": max_files, "max_file_bytes": max_file}}


def set_integration(monkeypatch, url: str = VH_URL, key: str = VH_SECRET) -> None:
    """Configuración de integración (las ÚNICAS dos variables: destino y API Key). Vacías = LOCAL."""
    monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", url)
    monkeypatch.setattr(config, "VANHAUS_API_KEY", key)


def clear_integration(monkeypatch) -> None:
    set_integration(monkeypatch, "", "")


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
    """Operaciones EJECUTADAS (``list``); ``governed`` = eventos del ciclo gobernado; ``caps`` = consultas de capacidades (ninguna esperada)."""

    def __init__(self):
        super().__init__()
        self.caps: list[httpx.Request] = []
        self.governed: list[tuple] = []
        self.executions: dict[str, dict] = {}
        self.keys: dict[str, str] = {}

    def events(self, kind: str) -> list[tuple]:
        return [e for e in self.governed if e[0] == kind]


GOVERNED_OP = {"assessment": vh.ASSESSMENT_ENDPOINT, "catalog": vh.CATALOG_ENDPOINT}


def _service_error(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"contract": "service-error/v1", "execution_id": "x", "error": {"code": code, "reason": None}})


def transport_for(handler, *, caps=None, governed=None) -> tuple[httpx.MockTransport, Seen]:
    """MockTransport que emula la modalidad GOBERNADA (``governed-execution/v1``) y delega la OPERACIÓN a ``handler`` (como el Engine: decodifica gzip,
    verifica ``Content-Digest`` sobre los bytes recibidos y exige ``Idempotency-Key``). La respuesta del handler decide el desenlace: 200 con el
    contrato ⇒ SUCCEEDED (CONSUMED), REJECTED o FAILED → TECHNICAL_FAILURE (RELEASED, sin consumo) según ``operation.execution.status``; cualquier
    otro status ⇒ respuesta de la autorización SIN ejecución (ocupación, rechazo, 5xx de borde). ``governed`` (opcional): callable
    ``(kind, request) -> httpx.Response | None`` para inyectar fallos en ``post``/``status``/``result``."""
    seen = Seen()

    def h(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == vh.CAPABILITIES_ENDPOINT:
            seen.caps.append(request)
            c = caps_doc() if caps is None else caps
            if callable(c) and not isinstance(c, httpx.Response):
                return c(request)
            return c if isinstance(c, httpx.Response) else httpx.Response(200, json=c)
        path = request.url.path
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer vhk_"):
            return _service_error(401, "UNAUTHORIZED")
        if request.method == "POST" and path.startswith(vh.GOVERNED_PREFIX + "/") and path.rsplit("/", 1)[1] in GOVERNED_OP:
            service = path.rsplit("/", 1)[1]
            inj = governed and governed("post", request)
            if inj is not None:
                return inj
            idem = request.headers.get("idempotency-key")
            dig = request.headers.get("content-digest", "")
            if not idem or not dig.startswith("sha-256=:"):
                return _service_error(400, "REQUEST_INVALID")
            raw = request.content
            if base64.b64decode(dig[len("sha-256=:"):-1]) != hashlib.sha256(raw).digest():
                return _service_error(400, "REQUEST_INVALID")
            if (service, idem) in seen.keys:                                  # REPLAY: no lee el cuerpo, no ejecuta
                xid = seen.keys[(service, idem)]
                seen.governed.append(("replay", service, xid))
                return httpx.Response(200, json={"contract": "governed-execution/v1", "replay": True,
                                                  "execution": {"execution_id": xid, "state": seen.executions[xid]["state"]}})
            body = gzip.decompress(raw) if request.headers.get("content-encoding") == "gzip" else raw
            op_req = httpx.Request("POST", str(request.url.copy_with(path=GOVERNED_OP[service])), headers=request.headers, content=body)
            seen.append(op_req)
            resp = handler(op_req)
            resp.read()
            if resp.status_code != 200:                                      # sin ejecución: ocupación, rechazo o fallo ANTES de autorizar
                seen.governed.append(("refused", service, resp.status_code))
                return resp
            xid = f"exe_synth_{len(seen.executions) + 1}"
            seen.keys[(service, idem)] = xid
            try:
                status = ((json.loads(resp.content).get("operation") or {}).get("execution") or {}).get("status")
            except (ValueError, AttributeError):
                status = "SUCCEEDED"                                         # cuerpo no utilizable: lo detecta el consumidor (RESPONSE_INVALID)
            outcome = {"REJECTED": "REJECTED", "FAILED": "TECHNICAL_FAILURE"}.get(status, "SUCCEEDED")
            state = "CONSUMED" if outcome == "SUCCEEDED" else "RELEASED"
            seen.executions[xid] = {"service": service, "state": state, "outcome": outcome, "content": resp.content}
            seen.governed.append(("authorized", service, xid))
            seen.governed.append(("consumed" if state == "CONSUMED" else "released", service, xid))
            return httpx.Response(202, json={"contract": "governed-execution/v1", "replay": False,
                                             "execution": {"execution_id": xid, "service_code": service, "state": "EXECUTING"}})
        if request.method == "GET" and path.startswith(vh.GOVERNED_PREFIX + "/executions/"):
            parts = path[len(vh.GOVERNED_PREFIX + "/executions/"):].split("/")
            xid, kind = parts[0], ("result" if parts[1:] == ["result"] else "status")
            inj = governed and governed(kind, request)
            if inj is not None:
                return inj
            ex = seen.executions.get(xid)
            if ex is None:
                return _service_error(404, "EXECUTION_UNKNOWN")
            if kind == "status":
                seen.governed.append(("status", ex["service"], xid))
                return httpx.Response(200, json={"contract": "governed-execution/v1",
                                                 "execution": {"execution_id": xid, "state": ex["state"], "outcome": ex["outcome"]}})
            seen.governed.append(("result", ex["service"], xid))
            digest = base64.b64encode(hashlib.sha256(ex["content"]).digest()).decode()
            return httpx.Response(200, content=ex["content"], headers={"Content-Type": "application/json", "Content-Digest": f"sha-256=:{digest}:",
                                                                       "X-VanHaus-Governed-Outcome": ex["outcome"]})
        seen.append(request)
        return handler(request)
    return httpx.MockTransport(h), seen


def _transport(monkeypatch, handler, *, caps=None, governed=None) -> Seen:
    """Sustituye el cliente por uno con transporte simulado (también el que usa la validación temprana). El registro de ejecuciones en curso
    queda bajo ``config.BASE_DIR``, que ``tests/conftest.py`` redirige a un temporal por prueba; el seguimiento no espera (``_sleep``)."""
    mock, seen = transport_for(handler, caps=caps, governed=governed)
    monkeypatch.setattr(vh, "_sleep", lambda s: None)
    monkeypatch.setattr(vh, "VanHausClient", lambda s, transport=None: _REAL_CLIENT(s, transport=mock))
    return seen


_REAL_CLIENT = vh.VanHausClient


def _persisted(out) -> dict:
    return svc.load_result(out.result_id)
