"""Credencial ÚNICA ``VANHAUS_API_KEY`` — ciclo de vida GOBERNADO del cliente compartido (Assessment y Catalog) e Installation con la misma clave.
Transporte SIMULADO (``transport_for`` emula ``governed-execution/v1`` como el Engine + Control Plane) y evidencia SINTÉTICA.

* consumo: un éxito consume UNA unidad; REJECTED y TECHNICAL_FAILURE se liberan sin consumo y su resultado se entrega igual;
* fallos sin consumo conforme al contrato: rechazos de autorización (403/409) ⇒ ``GOVERNED_REFUSED``; cuerpo/tamaño (400/413) o liberación
  NOT_STARTED ⇒ ``NOT_STARTED``; en todos la identidad registrada se descarta (nada quedó reservado);
* recuperación sin duplicar: ante un resultado INCIERTO la identidad (``Idempotency-Key``) queda registrada y el próximo intento la reutiliza —
  REPLAY del POST o seguimiento directo del mismo ``execution_id``—; un error previo a la autorización en un REINTENTO no la descarta;
* ausencia de secretos en errores, registros del Hub, registro de ejecuciones en curso y representaciones.
"""
from __future__ import annotations

import json

import httpx
import pytest

import config
from tests.webapp.vanhaus_fixtures import VH_SECRET, VH_URL, _service_error, set_integration, transport_for
from webapp.services import vanhaus_client as vh

OP = {"operation_version": "assessment-operation/v1", "execution": {"status": "SUCCEEDED"}}
BODY = json.dumps({"contract": "assessment-request/v1", "path": "AD_HOC", "pool": {"files": []}}).encode()


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(vh, "_sleep", lambda s: None)


def _answer(status="SUCCEEDED"):
    return lambda r: httpx.Response(200, json={"contract": "assessment-response/v1", "execution_id": "op-1",
                                               "operation": {**OP, "execution": {"status": status}}})


class Faults:
    """Envuelve el emulador para perder respuestas o cortar la red en un momento preciso (sin tocar su contabilidad)."""

    def __init__(self, handler=None, governed=None):
        self.mock, self.seen = transport_for(handler or _answer(), governed=governed)
        self.inner = self.mock.handler
        self.plan: list = []                                 # por solicitud: None (normal) o (kind, accion)
        self.requests: list[httpx.Request] = []

    def _handle(self, request):
        self.requests.append(request)
        kind = "post" if request.method == "POST" else ("result" if request.url.path.endswith("/result") else "status")
        step = self.plan.pop(0) if self.plan and self.plan[0][0] == kind else None
        if step and step[1] == "lost":                       # llega, se ejecuta, la respuesta se pierde
            self.inner(request)
            raise httpx.ReadTimeout("respuesta perdida", request=request)
        if step and step[1] == "timeout":                    # no se sabe si llegó (aquí: no llegó)
            raise httpx.ReadTimeout("t", request=request)
        if step and step[1] == "refused":                    # sin conexión
            raise httpx.ConnectError("refused", request=request)
        if step and isinstance(step[1], httpx.Response):
            return step[1]
        return self.inner(request)

    def client(self):
        return vh.VanHausClient(vh.Settings(VH_URL, VH_SECRET), transport=httpx.MockTransport(self._handle))

    @property
    def posts(self):
        return [r for r in self.requests if r.method == "POST"]


def _pending():
    return vh.GovernedLedger.for_config().pending()


# ═══════════════════════════ consumo ═══════════════════════════
def test_a_success_consumes_exactly_once_and_closes_the_identity():
    f = Faults()
    resp = f.client().assess(BODY)
    assert resp.status == 200 and resp.body["operation"]["execution"]["status"] == "SUCCEEDED"
    assert len(f.seen.events("authorized")) == len(f.seen.events("consumed")) == 1 and f.seen.events("released") == []
    assert resp.transport["mode"] == "GOVERNED" and resp.transport["governed_state"] == "CONSUMED" and resp.transport["replay"] is False
    assert _pending() == [] and all(r.headers["authorization"] == f"Bearer {VH_SECRET}" for r in f.requests)


@pytest.mark.parametrize("status,outcome", [("REJECTED", "REJECTED"), ("FAILED", "TECHNICAL_FAILURE")])
def test_rejected_and_technical_failure_are_released_without_consumption_and_delivered(status, outcome):
    f = Faults(_answer(status))
    resp = f.client().assess(BODY)
    assert resp.body["operation"]["execution"]["status"] == status                         # el resultado se entrega igual (lo interpreta cada capacidad)
    assert f.seen.events("consumed") == [] and len(f.seen.events("released")) == 1
    assert resp.transport["governed_state"] == "RELEASED" and resp.transport["governed_outcome"] == outcome and _pending() == []


def test_a_technical_failure_without_an_operation_body_is_execution_failed_without_consumption():
    err = _service_error(500, "INTERNAL")
    err.read()
    f = Faults(_answer("FAILED"), governed=lambda kind, r: httpx.Response(200, content=err.content) if kind == "result" else None)
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert e.value.code == vh.EXECUTION_FAILED and f.seen.events("consumed") == [] and _pending() == []


# ═══════════════════════════ fallos sin consumo conforme al contrato ═══════════════════════════
@pytest.mark.parametrize("status,code", [(403, "NO_ENTITLEMENT"), (403, "SCOPE_DENIED"), (403, "ORGANIZATION_NOT_ACTIVE"), (409, "ENTITLEMENT_BUSY")])
def test_a_refused_authorization_is_governed_refused_without_reservation(status, code):
    f = Faults(governed=lambda kind, r: _service_error(status, code) if kind == "post" else None)
    with pytest.raises(vh.VanHausError) as e:
        f.client().build_catalog(json.dumps({"contract": "catalog-request/v1", "context": None, "pool": {"files": []}}).encode(), shape_checked=True)
    assert (e.value.code, e.value.http_status, e.value.service_code) == (vh.GOVERNED_REFUSED, status, code)
    assert vh.failure_code(e.value) == f"GOVERNED_REFUSED:{code}"
    assert f.seen.executions == {} and f.seen.events("consumed") == [] and _pending() == []


@pytest.mark.parametrize("status,code", [(413, "REQUEST_TOO_LARGE"), (400, "REQUEST_INVALID"), (415, "UNSUPPORTED_MEDIA_TYPE")])
def test_a_body_refused_before_execution_is_not_started(status, code):
    f = Faults(governed=lambda kind, r: _service_error(status, code) if kind == "post" else None)
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert (e.value.code, vh.failure_code(e.value)) == (vh.NOT_STARTED, f"NOT_STARTED:{status}")
    assert f.seen.executions == {} and _pending() == []


def test_a_release_as_not_started_is_not_started_and_frees_the_identity():
    f = Faults(governed=lambda kind, r: httpx.Response(200, json={"contract": "governed-execution/v1", "execution": {
        "execution_id": r.url.path.split("/")[-1], "state": "RELEASED", "outcome": "NOT_STARTED", "release_reason": "BODY_UNREADABLE"}})
        if kind == "status" else None)
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert (e.value.code, e.value.service_code) == (vh.NOT_STARTED, "BODY_UNREADABLE") and _pending() == []
    assert f.seen.events("result") == []                                                       # no hay resultado que leer


# ═══════════════════════════ recuperación sin duplicar ejecuciones ═══════════════════════════
def test_a_lost_post_response_is_resumed_by_replay_with_the_same_identity():
    f = Faults()
    f.plan = [("post", "lost")]
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert vh.failure_code(e.value) == "TIMEOUT:EXECUTION_PENDING"
    [pending] = _pending()
    key = f.posts[0].headers["idempotency-key"]
    assert pending["idempotency_key"] == key and pending["execution_id"] is None
    resp = f.client().assess(BODY)                                                               # mismo cuerpo ⇒ misma identidad ⇒ REPLAY
    assert [p.headers["idempotency-key"] for p in f.posts] == [key, key] and resp.transport["replay"] is True and resp.transport["recovered"]
    assert len(f.seen.executions) == 1 and len(f.seen.events("consumed")) == 1 and len(f.seen.events("replay")) == 1
    assert _pending() == []


def test_a_lost_status_read_resumes_the_same_execution_without_posting_again():
    f = Faults()
    f.plan = [("status", "timeout")]
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert vh.failure_code(e.value) == "TIMEOUT:EXECUTION_PENDING"
    [pending] = _pending()
    assert pending["execution_id"] == "exe_synth_1"
    resp = f.client().assess(BODY)
    assert len(f.posts) == 1 and f.seen.events("replay") == []                                  # sin un segundo POST
    assert resp.transport["governed_execution_id"] == "exe_synth_1" and len(f.seen.events("consumed")) == 1 and _pending() == []


def test_a_service_still_executing_past_the_wait_keeps_the_execution_to_follow(monkeypatch):
    f = Faults(governed=lambda kind, r: httpx.Response(200, json={"contract": "governed-execution/v1", "execution": {
        "execution_id": r.url.path.split("/")[-1], "state": "EXECUTING"}}) if kind == "status" else None)
    monkeypatch.setattr(vh, "GOVERNED_WAIT_S", 0.0)
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert vh.failure_code(e.value) == "TIMEOUT:EXECUTION_PENDING" and _pending()[0]["execution_id"] == "exe_synth_1"


@pytest.mark.parametrize("retry_failure", ["refused", _service_error(503, "ENGINE_BUSY"), _service_error(401, "UNAUTHORIZED"),
                                           _service_error(400, "REQUEST_INVALID")], ids=["connect", "busy", "401", "400"])
def test_a_pre_authorization_error_on_a_retry_keeps_the_identity(retry_failure):
    # El primer envío pudo haberse ejecutado (respuesta perdida). Un rechazo PREVIO a la autorización en el reintento no dice nada de él:
    # descartar la clave haría que un tercer intento creara una ejecución NUEVA.
    f = Faults()
    f.plan = [("post", "lost"), ("post", retry_failure)]
    for _ in range(2):
        with pytest.raises(vh.VanHausError):
            f.client().assess(BODY)
    [pending] = _pending()
    key = f.posts[0].headers["idempotency-key"]
    assert pending["idempotency_key"] == key and pending["attempts"] == 2
    f.client().assess(BODY)
    assert {p.headers["idempotency-key"] for p in f.posts} == {key} and len(f.seen.executions) == 1 and len(f.seen.events("consumed")) == 1


def test_a_first_attempt_that_never_connected_frees_the_identity():
    f = Faults()
    f.plan = [("post", "refused")]
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert e.value.code == vh.TRANSPORT_ERROR and _pending() == [] and f.seen.executions == {}


def test_a_cp_verdict_on_the_retried_key_is_definitive():
    f = Faults()
    f.plan = [("post", "timeout"), ("post", _service_error(403, "NO_ENTITLEMENT"))]
    for _ in range(2):
        with pytest.raises(vh.VanHausError):
            f.client().assess(BODY)
    assert _pending() == [] and f.seen.events("consumed") == []


def test_a_damaged_result_is_read_again_never_executed_again():
    f = Faults()
    f.plan = [("result", httpx.Response(200, content=b'{"contract":"assessment-response/v1"}', headers={"Content-Digest": "sha-256=:AAAA:"}))]
    with pytest.raises(vh.VanHausError) as e:
        f.client().assess(BODY)
    assert e.value.reason == vh.RESULT_DIGEST_MISMATCH and _pending()[0]["execution_id"] == "exe_synth_1"
    resp = f.client().assess(BODY)
    assert len(f.posts) == 1 and resp.body["operation"]["execution"]["status"] == "SUCCEEDED" and _pending() == []


# ═══════════════════════════ ausencia de secretos · credencial única ═══════════════════════════
def test_no_secret_in_errors_ledger_or_representations():
    f = Faults()
    f.plan = [("post", "lost"), ("post", httpx.Response(504, content=b"<html>" + VH_SECRET.encode() + b"</html>"))]
    errors = []
    for _ in range(2):
        with pytest.raises(vh.VanHausError) as e:
            f.client().assess(BODY)
        errors.append(e.value)
    ledger = vh.GovernedLedger.for_config().root
    texts = [json.dumps(x.as_record()) + str(x) + repr(x) + vh.failure_code(x) for x in errors]
    texts += [p.read_text(encoding="utf-8") for p in ledger.rglob("*") if p.is_file()]
    texts += [repr(vh.Settings(VH_URL, VH_SECRET)), repr(vh.InstallationSettings(VH_URL, VH_SECRET))]
    for t in texts:
        assert VH_SECRET not in t and VH_SECRET[4:] not in t and "Bearer" not in t and "assessment-request" not in t


def test_installation_assessment_and_catalog_use_the_same_single_key(monkeypatch):
    set_integration(monkeypatch)
    s, why = vh.settings_from_config()
    i, iwhy = vh.installation_settings_from_config()
    assert why is iwhy is None and s.api_key == i.api_key == VH_SECRET and s.base_url == i.base_url
    for retired in ("VANHAUS_CLIENT_ID", "VANHAUS_CLIENT_SECRET", "VANHAUS_INSTALLATION_API_KEY"):
        assert not hasattr(config, retired)
        monkeypatch.setenv(retired, "ignored")                                                   # definirlas no cambia nada
    assert vh.settings_from_config()[0].api_key == VH_SECRET


@pytest.mark.parametrize("key", ["id:secret", "vhn_" + "x" * 30, "Basic abc", "vhk_" + "x" * 5])
def test_only_an_application_api_key_is_accepted(monkeypatch, key):
    set_integration(monkeypatch, key=key)
    assert vh.settings_from_config() == (None, "CREDENTIALS_NOT_REPRESENTABLE")
    assert vh.installation_settings_from_config() == (None, "CREDENTIALS_NOT_REPRESENTABLE")
