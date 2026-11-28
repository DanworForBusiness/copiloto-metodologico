"""Operaciones → Solicitudes → «Otras acciones»: Rechazar / Derivar a Operaciones / Reclasificar.

- Rechazar («Rechazado», valor adicional del Status funnel) y Derivar («Rechazado, Aplica Operaciones», comportamiento de siempre) usan el
  MISMO mecanismo de justificación, verificación y correo; Rechazar notifica al SOLICITANTE acreditado con copia a Operaciones.
- Reclasificar reorganiza la pantalla en contenedores con los formularios existentes; nada se crea hasta guardar cada uno; la procedencia es
  un registro del Hub (solicitante original ≠ quien reclasifica) y se refleja en ambos historiales.
"""
import json
from copy import deepcopy

import pytest

from webapp.routers import solicitudes as routes
from webapp.services import notifications, solicitudes_admission as admission
from webapp.services import solicitudes_creation as creation
from webapp.services import solicitudes_journal as journal
from webapp.services import solicitudes_reclassification as reclassification
from webapp.services import solicitudes_repository as repository, solicitudes_service as service
from webapp.templating import templates
from tests.webapp.test_notifications import graph  # noqa: F401
from tests.webapp.test_solicitudes_journal import setup, send, USER  # noqa: F401

CREATOR = {"user": {"email": "solicitante@example.com", "displayName": "Sol Icitante"}}


@pytest.fixture
def columns():                                                                     # catálogo con «Rechazado» ya agregado en SharePoint
    return [
        {'name': service.COMMENTS, 'readOnly': False, 'text': {'allowMultipleLines': True,
            'appendChangesToExistingText': False, 'textType': 'richText'}},
        {'name': service.FUNNEL, 'readOnly': False, 'choice': {'choices': [
            admission.REQUESTED, admission.APPROVED, admission.REJECTED, admission.DECLINED]}},
    ]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(repository, "edit_permissions", lambda *args: (True, True))
    monkeypatch.setattr(reclassification, "FEEDBACK_LOG_DIR", tmp_path)


def _picker(**ctx):
    base = {"item_id": "1", "is_new": False, "values": {k: "" for k in service.EDITABLE} | {service.PROJECT: "", service.ASSIGNEES: []},
            "current": {}, "fields": service, "original_fields": {}, "options": {service.PROJECT: {}, service.ASSIGNEES: {}},
            "status_choices": ["Pendiente"], "can_edit_architecture": True, "funnel": admission.REQUESTED, "etag": '"7"', "history_rows": [], "project_display": ""}
    return templates.get_template("partials/solicitudes_edit.html").render(**(base | ctx))


def test_other_actions_reuse_the_shared_picker_and_never_reflect_the_last_choice():
    html = _picker(declined_available=True)
    assert 'data-dw-rxp' in html and "<span>Otras acciones</span>" in html and "Rechazar / Derivar a Operaciones" not in html
    for value, label in (("reject", "Rechazar"), ("derive", "Derivar a Operaciones"), ("reclassify", "Reclasificar")):
        assert f'data-rx="{value}"' in html and f'aria-label="{label}"' in html
    assert 'data-decision="reject"' in html and 'data-decision="derive"' in html and "data-solicitudes-reclassify-open" in html
    assert 'id="solicitudes-reclassify-dialog"' in html and 'name="count" value="2" min="2" max="10"' in html
    assert "Cantidad de solicitudes resultantes" in html and "contando la original" in html          # N incluye la original
    assert 'hx-sync="this:drop"' in html and 'data-dw-busy="Preparando la reclasificación…"' in html  # aviso superior «en curso»
    assert 'id="sol-title"' not in html                                   # fuera de Reclasificar, la edición no expone el título
    unavailable = _picker(declined_available=False)
    assert "requiere «Rechazado» en SharePoint" in unavailable                           # nunca se escribe un valor que la columna no admite
    approved = _picker(funnel=admission.APPROVED, declined_available=True)
    assert 'data-rx="reclassify"' in approved and 'data-rx="reject"' not in approved and 'data-rx="derive"' not in approved


def test_reject_closes_as_declined_and_notifies_the_requester_with_operations_in_copy(setup, graph):
    setup[1]["createdBy"] = CREATOR
    response = send(setup, path="rechazar", reason="No corresponde a Arquitectura", confirm_rejection="yes", decision="reject")
    assert "Rechazo confirmado en SharePoint" in response.text
    assert setup[1]["fields"][service.FUNNEL] == admission.DECLINED
    message = graph.calls[0]["body"]["message"]
    assert [r["emailAddress"]["address"] for r in message["toRecipients"]] == ["solicitante@example.com"]
    assert [r["emailAddress"]["address"] for r in message["ccRecipients"]] == ["operaciones@example.com"]
    assert "Solicitud rechazada" in message["subject"]


def test_derive_keeps_the_existing_behavior_and_recipients(setup, graph):
    response = send(setup, path="rechazar", reason="Lo gestiona Operaciones", confirm_rejection="yes", decision="derive")
    assert "Derivación a Operaciones confirmada" in response.text and setup[1]["fields"][service.FUNNEL] == admission.REJECTED
    assert [r["emailAddress"]["address"] for r in graph.calls[0]["body"]["message"]["toRecipients"]] == ["operaciones@example.com"]


def test_reject_is_refused_while_sharepoint_lacks_the_declined_choice(setup, monkeypatch):
    monkeypatch.setattr(repository, "read_creation_columns", lambda *a: [
        {'name': service.COMMENTS, 'readOnly': False, 'text': {'allowMultipleLines': True, 'appendChangesToExistingText': False, 'textType': 'richText'}},
        {'name': service.FUNNEL, 'readOnly': False, 'choice': {'choices': [admission.REQUESTED, admission.APPROVED, admission.REJECTED]}}])
    response = send(setup, path="rechazar", reason="x", confirm_rejection="yes", decision="reject")
    assert "todavía no ofrece «Rechazado»" in response.text and setup[1]["fields"][service.FUNNEL] == admission.REQUESTED


def test_requester_policy_exception_is_scoped_to_the_decline_event():
    declined, rejected = notifications.EVENTS[admission.DECLINED_EVENT], notifications.EVENTS[admission.REJECTED_EVENT]
    assert declined.requester_to and not rejected.requester_to
    assert notifications.recipients_for(rejected, {"requester_email": "x@example.com"})[0] != ["x@example.com"]
    assert notifications.recipients_for(declined, {"requester_email": "no es un correo"})[0] == []


import re
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError

FULL_COLUMNS = [
    {"name": "Title", "text": {"maxLength": 255}},
    {"name": service.STATUS, "choice": {"choices": ["Pendiente", "En curso"]}},
    {"name": "Prioridad", "choice": {"choices": ["Baja", "Media", "Alta"]}},
    {"name": service.PROJECT, "lookup": {"allowMultipleValues": False}},
    {"name": service.ASSIGNEES, "lookup": {"allowMultipleValues": True}},
    {"name": service.PLANNED, "dateTime": {}}, {"name": service.ACTUAL, "dateTime": {}},
    {"name": service.DESCRIPTION, "text": {}},
    {"name": service.COMMENTS, "readOnly": False, "text": {"allowMultipleLines": True, "appendChangesToExistingText": False, "textType": "richText"}},
    {"name": service.FUNNEL, "readOnly": False, "choice": {"choices": [admission.REQUESTED, admission.APPROVED, admission.REJECTED]},
     "defaultValue": {"value": admission.REQUESTED}},
]
HEADERS = {"Origin": "http://testserver", "HX-Request": "true"}


@pytest.fixture
def sharepoint(setup, monkeypatch):
    """SharePoint simulado por ítem (base #1 + altas), con registro de escrituras y de correos emitidos."""
    base = setup[1]
    base.update(createdBy=CREATOR)
    base["fields"].update({"Title": "Demanda combinada", service.PLANNED: "2026-11-27T00:00:00Z", "Prioridad": "Alta"})
    store, log = {"1": base}, {"created": [], "updated": [], "emitted": [], "fail_create": [], "fail_update": []}

    def read_item(token, item_id):
        if item_id not in store:
            raise HTTPError("u", 404, "no", {}, None)
        return deepcopy(store[item_id])

    def create_item(token, body):
        new_id = str(100 + len(log["created"]))
        log["created"].append(deepcopy(body))
        store[new_id] = {"id": new_id, "eTag": '"1"', "createdDateTime": datetime.now(timezone.utc).isoformat(),
                         "createdBy": {"user": {"email": USER["email"]}}, "fields": {service.FUNNEL: admission.REQUESTED, **body["fields"]}}
        if log["fail_create"]:
            raise log["fail_create"].pop(0)                     # SharePoint creó el ítem pero la respuesta se perdió
        return {"id": new_id}

    def update_item(token, item_id, payload, etag):
        if log["fail_update"]:
            raise log["fail_update"].pop(0)
        if etag != store[item_id]["eTag"]:
            raise HTTPError("u", 412, "precondition", {}, None)
        log["updated"].append((item_id, deepcopy(payload)))
        store[item_id]["fields"].update(payload)
        store[item_id]["eTag"] = '"%d"' % (int(store[item_id]["eTag"].strip('"')) + 1)

    def read_comments(token):
        return [{"id": i, "comments": str(it["fields"].get(service.COMMENTS) or "")} for i, it in store.items()]

    monkeypatch.setattr(repository, "read_item", read_item)
    monkeypatch.setattr(repository, "create_item", create_item)
    monkeypatch.setattr(repository, "update_item", update_item)
    monkeypatch.setattr(repository, "read_comments", read_comments)
    monkeypatch.setattr(repository, "read_creation_columns", lambda *a, **k: FULL_COLUMNS)
    monkeypatch.setattr(repository, "lookup_options", lambda *a, **k: {
        service.STATUS: ["Pendiente", "En curso"], service.PROJECT: {"4": "Proyecto"}, service.ASSIGNEES: {"9": "Colaboradora"}})
    monkeypatch.setattr(repository, "creator_email", lambda *a: "solicitante@example.com")
    monkeypatch.setattr(notifications, "emit", lambda event, key, data, origin=None: log["emitted"].append((event, key, data)) or "queued")
    return setup[0], store, log


def _prepare(client, count="2"):
    html = client.post("/operaciones/solicitudes/1/reclasificar", data={"graph_token": "t", "count": count}).text
    return html, re.search(r'id="solicitudes-reclass-token" name="reclass_token" value="([^"]+)"', html).group(1)


def _confirm(client, token, **fields):
    return client.post("/operaciones/solicitudes/1/reclasificar/confirmar", headers=HEADERS,
                       data={"graph_token": "t", "reclass_token": token, **{k.replace("__", "."): v for k, v in fields.items()}})


def test_reclassify_prepares_one_operation_without_individual_actions_or_writes(sharepoint, monkeypatch):
    client, store, log = sharepoint
    html, token = _prepare(client, "3")                                                  # 3 = original + 2 nuevas
    containers = re.findall(r'<details class="dashboard-section" id="solicitudes-reclass-[^"]+"[^>]*>', html)
    assert len(containers) == 3 and not any(" open" in tag for tag in containers)        # todos colapsados
    assert "Crear solicitud" not in html and ">Guardar<" not in html and "Otras acciones" not in html and "Eliminar solicitud" not in html
    assert html.count('data-reclass-form="') == 3 and "hx-post=\"/operaciones/solicitudes/nueva\"" not in html
    assert 'data-dw-busy="Reclasificando solicitudes…"' in html and ">Reclasificar</button>" in html and ">Cancelar</a>" in html
    assert 'name="Status_x0020_Arquitectura"' not in html.split("Solicitud Original", 1)[1].split("Reclasificación #1", 1)[0]
    assert html.count('value="2026-11-27"') == 1                                           # la fecha planificada NO se hereda
    assert 'id="sol-person-r1"' in html and 'id="sol-title-r2"' in html                    # colaborador y título editables
    ids = re.findall(r'\sid="([^"]+)"', html)
    assert not {i for i in ids if ids.count(i) > 1}, "ids duplicados entre contenedores"
    assert not log["created"] and not log["updated"] and len(token) > 40
    for bad in ("1", "11"):
        assert "Indicá entre 2 y 10 solicitudes resultantes" in client.post(
            "/operaciones/solicitudes/1/reclasificar", data={"graph_token": "t", "count": bad}).text


def test_validation_covers_every_container_before_any_write(sharepoint):
    client, store, log = sharepoint
    _, token = _prepare(client, "3")
    response = _confirm(client, token, orig__Title="Alcance A", r1__Title="", r2__Title="Alcance C", r2__Prioridad="Urgente")
    state = json.loads(response.headers["HX-Trigger"])["solicitudes-reclass-state"]
    assert set(state["errors"]) == {"r1", "r2"} and "No se escribió nada" in response.text
    assert not log["created"] and not log["updated"] and not log["emitted"]
    assert reclassification.pending_for("1") is None                                      # sin escrituras: nada durable que retomar


def test_coordinated_operation_creates_updates_traces_and_notifies_once(sharepoint):
    client, store, log = sharepoint
    _, token = _prepare(client)
    response = _confirm(client, token, orig__Title="Alcance A", r1__Title="Alcance B", r1__Prioridad="Media",
                        **{"r1__" + service.ASSIGNEES: "9", "r1__" + service.PLANNED: ""})
    assert json.loads(response.headers["HX-Trigger"])["solicitudes-reclass-done"] == {"url": "/operaciones/solicitudes"}
    [body] = log["created"]
    assert body["fields"]["Title"] == "Alcance B" and body["fields"][service.ASSIGNEES + "LookupId"] == ["9"]
    assert service.PLANNED not in body["fields"]
    base = store["1"]["fields"]
    assert base["Title"] == "Alcance A" and base[service.FUNNEL] == admission.REQUESTED and base[service.STATUS] == "Pendiente"
    assert base[service.PLANNED] == "2026-11-27T00:00:00Z"                                # se conserva; sin regla de admisión
    [movement] = [r for r in journal.history(base[service.COMMENTS], "1") if r["movement"] == reclassification.MOVEMENT]
    assert "#100 «Alcance B»" in movement["text"] and movement["actor"] == USER["email"]
    assert reclassification.history_rows("1") == []                                       # sin duplicar el movimiento firmado
    [own] = reclassification.history_rows("100")
    assert own["movement"] == "Reclasificación" and own["text"] == "Reclasificación de la solicitud base #1"
    assert reclassification.provenance("100")["requester_email"] == "solicitante@example.com"
    [(event, key, data)] = log["emitted"]                                                 # un único correo; ningún «created»
    assert event == reclassification.EVENT and data["requester_email"] == "solicitante@example.com"
    assert [(r["id"], r["title"]) for r in data["requests"]] == [("1", "Alcance A"), ("100", "Alcance B")]
    again = _confirm(client, token, orig__Title="Alcance A", r1__Title="Alcance B")      # reintento: idempotente
    assert "solicitudes-reclass-done" in again.headers["HX-Trigger"] and len(log["created"]) == 1 and len(log["emitted"]) == 1
    message = notifications.build_message(event, data, ["solicitante@example.com"], cc=["operaciones@example.com"])["message"]
    assert message["subject"] == "Solicitud reclasificada | Arquitectura | Solicitud #1"
    assert "Ver solicitudes en el Hub" in message["body"]["content"] and "/operaciones/solicitudes/100/editar" in message["body"]["content"]
    assert notifications.recipients_for(notifications.EVENTS[event], data)[0] == ["solicitante@example.com"]


def test_uncertain_creation_is_recovered_after_restart_without_duplicates(sharepoint, monkeypatch):
    client, store, log = sharepoint
    _, token = _prepare(client, "3")
    original_create = repository.create_item
    calls = {"n": 0}
    def flaky(token_, body):                                                              # la 2.ª alta se crea pero la respuesta se pierde
        calls["n"] += 1
        result = original_create(token_, body)
        if calls["n"] == 2:
            raise URLError("respuesta perdida")
        return result
    monkeypatch.setattr(repository, "create_item", flaky)
    fields = dict(orig__Title="Alcance A", r1__Title="Alcance B", r2__Title="Alcance C")
    partial = _confirm(client, token, **fields)
    assert "quedó incompleta" in partial.text and "creada como" in partial.text
    op = reclassification.pending_for("1")
    assert op["items"]["r1"]["state"] == "created" and op["items"]["r2"]["state"] == "uncertain" and op["original"]["state"] == "pending"
    reclassification._locks.clear()                                                        # «reinicio»: nada en memoria
    resumed, _ = _prepare(client)
    assert "quedó incompleta" in resumed and "Creada · #100" in resumed                   # recarga: se retoma, no se descarta
    done = _confirm(client, token, **fields)
    assert "solicitudes-reclass-done" in done.headers["HX-Trigger"] and calls["n"] == 2   # la incierta se ADOPTÓ: no se volvió a crear
    assert reclassification.provenance("101")["base_id"] == "1" and len(log["emitted"]) == 1


def test_concurrent_changes_are_never_overwritten_silently(sharepoint):
    client, store, log = sharepoint
    _, token = _prepare(client)
    store["1"]["fields"]["Title"] = "Cambio de otro usuario"; store["1"]["eTag"] = '"9"'
    first = _confirm(client, token, orig__Title="Alcance A", r1__Title="Alcance B")
    errors = json.loads(first.headers["HX-Trigger"])["solicitudes-reclass-state"]["errors"]
    assert "Otro usuario modificó Título" in errors["orig"] and not log["created"] and not log["updated"]
    renewed = re.search(r'name="reclass_token" value="([^"]+)" hx-swap-oob', first.text).group(1)
    done = _confirm(client, renewed, orig__Title="Alcance A", r1__Title="Alcance B")       # avisado: se aplica lo que figura en pantalla
    assert "solicitudes-reclass-done" in done.headers["HX-Trigger"] and store["1"]["fields"]["Title"] == "Alcance A"


def test_original_version_conflict_after_creations_keeps_a_recoverable_partial(sharepoint):
    client, store, log = sharepoint
    _, token = _prepare(client)
    log["fail_update"] = [HTTPError("u", 412, "precondition", {}, None)]
    partial = _confirm(client, token, orig__Title="Alcance A", r1__Title="Alcance B")
    assert "quedó incompleta" in partial.text and len(log["created"]) == 1 and "100" in store   # nada se elimina como compensación
    assert reclassification.pending_for("1")["original"]["state"] == "conflict" and not log["emitted"]
    done = _confirm(client, token, orig__Title="Alcance A", r1__Title="Alcance B")
    assert "solicitudes-reclass-done" in done.headers["HX-Trigger"] and len(log["created"]) == 1 and len(log["emitted"]) == 1


def test_uncertain_creation_without_marker_waits_for_explicit_reconciliation(sharepoint, monkeypatch):
    client, store, log = sharepoint
    _, token = _prepare(client)
    # Señuelo: MISMO título, autor y momento, pero SIN la marca de la operación → nunca se adopta por coincidencia.
    store["90"] = {"id": "90", "eTag": '"1"', "createdDateTime": datetime.now(timezone.utc).isoformat(),
                   "createdBy": {"user": {"email": USER["email"]}}, "fields": {"Title": "Alcance B", service.STATUS: "Pendiente"}}
    original_create, calls = repository.create_item, {"n": 0}
    def lost(token_, body):                                                               # el POST falla SIN crear (y sin saberlo)
        calls["n"] += 1
        if calls["n"] == 1:
            raise URLError("sin respuesta")
        return original_create(token_, body)
    monkeypatch.setattr(repository, "create_item", lost)
    fields = dict(orig__Title="Alcance A", r1__Title="Alcance B")
    assert "quedó incompleta" in _confirm(client, token, **fields).text
    again = _confirm(client, token, **fields)                                             # reintento SIN autorización explícita
    assert "pendiente de reconciliación" in again.text and "volver a crear Reclasificación #1" in again.text
    assert calls["n"] == 1 and reclassification.pending_for("1")["items"]["r1"]["state"] == "reconcile"   # no repite el POST
    done = _confirm(client, token, reconcile="r1", **fields)                              # «Verifiqué que no existe: volver a crear»
    assert "solicitudes-reclass-done" in done.headers["HX-Trigger"] and calls["n"] == 2
    new_id = reclassification.load_operation(reclassification.read_token(token, base_id="1", actor=USER["sub"])["op"])["items"]["r1"]["new_id"]
    assert new_id != "90" and reclassification.provenance("90") is None                    # el señuelo nunca se vinculó
    comments = store[new_id]["fields"][service.COMMENTS]
    [marker] = journal.origins(comments)
    assert marker["scope"] == "r1" and marker["attempt"] == 2                              # marca en el MISMO POST: operación + contenedor + intento
    assert journal.history(comments, new_id) == []                                         # identificador técnico fuera del historial visual
