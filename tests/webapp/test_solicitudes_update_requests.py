"""Solicitudes → «Solicitar actualización» (Etapa A): elegibilidad y agrupamiento por colaborador, un correo por colaborador (destinatario
acreditado por el padrón, sin copias), una notificación del Hub por solicitud y destinatario, y el movimiento durable en el historial.
Nunca escribe en SharePoint."""
from pathlib import Path

import pytest

from core import microsoft365
from webapp.services import hub_inbox, notifications, solicitudes_bulk as bulk
from webapp.services import solicitudes_repository as repository, solicitudes_service as service
from webapp.services import solicitudes_update_requests as update_requests
from webapp.services.reporting_repository import ReportingRepository

@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    """La capacidad se homologa ENCENDIDA; en producción queda apagada hasta la Etapa B (ver test de protección)."""
    import config
    monkeypatch.setattr(config, "SOLICITUDES_UPDATE_REQUESTS_ENABLED", True)


USER = {"sub": "arquitecto@example.com", "email": "arquitecto@example.com", "name": "Arqui Tecto"}


def _row(item_id, title, *, assignees=(), funnel="Solicitado", status="En curso"):
    return {"id": item_id, "project_label": "Proyecto X", "fields": {
        "Title": title, service.FUNNEL: funnel, service.STATUS: status,
        service.ASSIGNEES + "LookupId": [str(a) for a, _ in assignees], service.ASSIGNEES: [{"LookupId": a, "LookupValue": n} for a, n in assignees]}}


@pytest.fixture
def world(monkeypatch, tmp_path):
    rows = {
        "1": _row("1", "Integración Ariba", assignees=[(9, "Colab Uno")]),
        "2": _row("2", "Modelo de costos", assignees=[(9, "Colab Uno")]),
        "3": _row("3", "Dashboard", assignees=[(10, "Colab Dos")]),
        "4": _row("4", "Sin asignar"),
        "5": _row("5", "Cerrada", assignees=[(10, "Colab Dos")], status="Finalizado"),
        "6": _row("6", "Ajena", assignees=[(11, "Colab Tres")]),
    }
    monkeypatch.setattr(bulk, "selection", lambda actor, token, ids, **k: [rows[i] for i in ids])
    monkeypatch.setattr(ReportingRepository, "get_colaboradores_padron",
                        lambda self, token: ({}, {"uno@example.com": "9", "dos@example.com": "10", "tres@example.com": "11"}))
    monkeypatch.setattr(repository, "edit_permissions", lambda token, item, user, **k: (True, item["id"] != "6"))
    monkeypatch.setattr(update_requests, "ROOT", tmp_path / "actualizaciones")
    sent, inbox = [], []
    monkeypatch.setattr(notifications, "emit", lambda event, key, data, origin=None: sent.append((event, key, data)) or "queued")
    monkeypatch.setattr(hub_inbox, "notify", lambda email, **kw: inbox.append((email, kw)) or True)
    for name in ("graph_patch_json", "graph_post_json", "graph_delete"):
        monkeypatch.setattr(microsoft365, name, lambda *a, **k: pytest.fail("no escribe en SharePoint"))
    return sent, inbox


def test_eligibility_groups_by_collaborator_and_reports_exclusions(world):
    result = update_requests.plan(USER, "t", ["1", "2", "3", "4", "5", "6"], confirm=True)
    assert {g["email"]: [i["id"] for i in g["items"]] for g in result["groups"]} == {"uno@example.com": ["1", "2"], "dos@example.com": ["3"]}
    assert {e["id"]: e["reason"] for e in result["excluded"]} == {
        "4": "Sin colaborador asignado", "5": "Cerrada: ya no requiere seguimiento", "6": "Sin autorización de Arquitectura sobre la solicitud"}


def test_execute_sends_one_mail_per_collaborator_one_notification_per_request_and_records_history(world):
    sent, inbox = world
    result = update_requests.execute(USER, "t", ["1", "2", "3", "4"], origin="https://hub.example")
    assert [(e, d["collaborator_email"], [r["id"] for r in d["requests"]]) for e, _, d in sent] == [
        (update_requests.EVENT, "uno@example.com", ["1", "2"]), (update_requests.EVENT, "dos@example.com", ["3"])]
    assert [(email, kw["source"], kw["url"]) for email, kw in inbox] == [
        ("uno@example.com", "solicitudes", "/operaciones/solicitudes/1/editar"), ("uno@example.com", "solicitudes", "/operaciones/solicitudes/2/editar"),
        ("dos@example.com", "solicitudes", "/operaciones/solicitudes/3/editar")]
    assert sent[0][2]["requests"][0]["url"] == "https://hub.example/operaciones/solicitudes/1/editar"   # misma URL que la notificación
    [row] = update_requests.history_rows("1")
    assert row["movement"] == "Solicitud de actualización" and row["actor"] == "Arqui Tecto"
    assert row["text"] == "Se solicitó una actualización al colaborador asignado: Colab Uno"
    assert update_requests.history_rows("4") == [] and result["batch"]


def test_mail_goes_only_to_the_credited_collaborator_with_the_corporate_template(world):
    sent, _ = world
    update_requests.execute(USER, "t", ["1", "2"], origin="https://hub.example")
    event, _, data = sent[0]
    spec = notifications.EVENTS[event]
    assert notifications.recipients_for(spec, data) == (["uno@example.com"], [])
    assert notifications.recipients_for(spec, {"collaborator_email": "no es un correo"})[0] == []
    message = notifications.build_message(event, data, ["uno@example.com"])["message"]
    assert message["subject"] == "Solicitud de actualización | Arquitectura e Innovación"
    html = message["body"]["content"]
    assert "<strong>Actualizar</strong>" in html and "<strong>Nueva observación de Arquitectura</strong>" in html
    assert "Si ya completaste el trabajo y no quedan pendientes, hacénoslo saber también." in html
    assert html.count(">Actualizar</a>") == 2 and "white-space:nowrap;padding:6px 12px" in html and "/operaciones/solicitudes/2/editar" in html and "Arqui Tecto" in html


def test_dialog_renders_recipients_exclusions_and_confirmation(world):
    """El diálogo REAL (`solicitudes_bulk.html`) se renderiza en ambos modos (regresión: `g.items` resolvía a `dict.items`)."""
    from collections import Counter
    from webapp.templating import templates
    result = update_requests.plan(USER, "t", ["1", "2", "3", "4"])
    template = templates.get_template("partials/solicitudes_bulk.html")
    ctx = {"fields": service, "bulk_fields": bulk.FIELDS, "status_labels": bulk.LABELS, "counts": Counter(), "selected_ids": '["1","2","3","4"]'}
    html = template.render(mode="update", update=result, **ctx)
    assert "Colab Uno" in html and "#1 Integración Ariba; #2 Modelo de costos" in html and "Sin colaborador asignado" in html
    assert 'name="selected_ids" value="[&#34;1&#34;,&#34;2&#34;,&#34;3&#34;,&#34;4&#34;]"' in html and 'data-dw-busy="Solicitando actualizaciones…"' in html
    assert 'data-sol-update-intro="multiple"' in html and "3 solicitudes · 2 colaboradores. Cada colaborador recibirá un único correo" in html
    assert "No se modifican estados ni asignaciones" not in html
    single = template.render(mode="update", update=update_requests.plan(USER, "t", ["1"]), **ctx)
    assert 'data-dw-busy="Solicitando actualización…"' in single and 'hx-swap="none"' in single and "data-sol-update-form" in single
    assert 'data-sol-update-intro="single"' in single and "Se enviará una solicitud de actualización al colaborador asignado. Por favor, validá" in single
    assert "1 solicitud ·" not in single and "único correo" not in single and "Colab Uno" in single and "#1 Integración Ariba" in single
    one_to_many = template.render(mode="update", update=update_requests.plan(USER, "t", ["1", "2"]), **ctx)
    assert "2 solicitudes · 1 colaborador. Cada colaborador" in one_to_many        # cardinalidad efectiva, concordancia singular/plural
    done = template.render(mode="update_done", update={**result, "batch": "b"}, **ctx)
    assert "Se pidió la actualización de 3 solicitudes a 2 colaboradores" in done


def test_edit_screen_offers_the_same_action_with_the_current_request_only():
    """«Otras acciones» en la edición: cuarta opción con el MISMO disparador del landing (`data-sol-action`, `/bulk/actualizacion`), la
    selección fija en la solicitud abierta y el contexto «edición»; el historial se refresca al confirmar."""
    from tests.webapp.test_solicitudes_other_actions import _picker
    html = _picker(declined_available=True)
    option = html.split('data-rx="update"', 1)[1].split(">", 1)[0]
    assert 'aria-label="Solicitar actualización"' in option and 'data-sol-action="actualizacion"' in option
    assert 'hx-post="/operaciones/solicitudes/bulk/actualizacion"' in option and "&#34;context&#34;: &#34;edit&#34;" in option
    assert "[\&#34;1\&#34;]" in option                                                 # selected_ids = ["1"] (la solicitud abierta)
    assert 'hx-trigger="solicitudes-update-requested from:body"' in html and 'data-sol-update-history' in html
    assert 'data-rx="update"' not in _picker(can_edit_architecture=False)               # misma autorización que el resto de Arquitectura


def test_preparing_reuses_the_landing_snapshot_and_confirming_revalidates_everything(world, monkeypatch):
    """Preparar el diálogo NO relee la lista ni (para el owner) el padrón; confirmar relee la lista, resuelve la identidad acreditada en UNA
    lectura del padrón y la reutiliza para autorizar todas las solicitudes."""
    from webapp import access
    calls = {"refresh": [], "padron": 0, "people": []}
    original = bulk.selection
    monkeypatch.setattr(bulk, "selection", lambda actor, token, ids, **k: calls["refresh"].append(k.get("refresh")) or original(actor, token, ids))
    real_padron = ReportingRepository.get_colaboradores_padron
    def padron(self, token):
        calls["padron"] += 1
        return real_padron(self, token)
    monkeypatch.setattr(ReportingRepository, "get_colaboradores_padron", padron)
    monkeypatch.setattr(repository, "edit_permissions", lambda token, item, user, people=None: calls["people"].append(people is not None) or (True, True))
    monkeypatch.setattr(access, "is_owner_user", lambda user: True)
    prepared = update_requests.plan(USER, "t", ["1", "2", "3"])
    assert calls == {"refresh": [False], "padron": 0, "people": [False, False, False]}
    assert [(g["name"], [i["id"] for i in g["items"]]) for g in prepared["groups"]] == [("Colab Uno", ["1", "2"]), ("Colab Dos", ["3"])]
    calls.update(refresh=[], padron=0, people=[])
    confirmed = update_requests.plan(USER, "t", ["1", "2", "3"], confirm=True)
    assert calls == {"refresh": [True], "padron": 1, "people": [True, True, True]}
    assert [g["email"] for g in confirmed["groups"]] == ["uno@example.com", "dos@example.com"]


def test_a_request_assigned_to_the_requester_is_not_excluded(world, monkeypatch):
    """Sin exclusión funcional por autoasignación: si el colaborador asignado es quien solicita, también recibe el pedido."""
    monkeypatch.setattr(ReportingRepository, "get_colaboradores_padron", lambda self, token: ({}, {"arquitecto@example.com": "9"}))
    result = update_requests.plan(USER, "t", ["1"], confirm=True)
    assert [g["email"] for g in result["groups"]] == ["arquitecto@example.com"] and result["excluded"] == []


def test_landing_and_picker_share_the_single_update_icon_definition():
    """«Solicitar actualización»: el landing y el picker de «Otras acciones» consumen la MISMA definición (`dw_icon('update')`)."""
    from tests.webapp.test_solicitudes_other_actions import _picker
    from webapp.templating import templates
    icons = templates.get_template("partials/dw_icons.html").module
    expected = icons.DW_ICONS["update"]
    assert f'd="{expected}"' in _picker(declined_available=True).split('data-rx="update"', 1)[1]
    panel = Path("webapp/templates/partials/solicitudes_panel.html").read_text(encoding="utf-8")
    assert "{{ dw_icon('update', 'dw-ic dw-ic--action') }}Solicitar actualización" in panel and "<svg" not in panel.split('data-sol-action="actualizacion"', 1)[1].split("</button>", 1)[0]


def test_outcome_reports_the_effective_result_without_claiming_total_success():
    """El aviso final distingue correo y notificación del Hub: éxito SOLO si todo se procesó; si el correo no salió, se informa como parcial."""
    one = {"eligible": [{"id": "7"}], "groups": [{"email": "g@example.com", "name": "Gabriela Perez", "items": [{"id": "7"}]}], "excluded": [],
           "notified": 1, "expected_notifications": 1}
    assert update_requests.outcome({**one, "mail": {"g@example.com": "queued"}}) == {
        "tone": "success", "text": "Actualización solicitada correctamente a Gabriela Perez"}
    failed = update_requests.outcome({**one, "mail": {"g@example.com": "error"}})
    assert failed["tone"] == "punch" and "el correo no se pudo enviar a Gabriela Perez" in failed["text"]
    assert update_requests.outcome({**one, "mail": {"g@example.com": "disabled"}})["tone"] == "punch"     # servicio deshabilitado ≠ enviado
    many = {"eligible": [{"id": "1"}, {"id": "2"}, {"id": "3"}], "excluded": [], "notified": 3, "expected_notifications": 3,
            "groups": [{"email": "a@x.com", "name": "A", "items": [1, 2]}, {"email": "b@x.com", "name": "B", "items": [3]}],
            "mail": {"a@x.com": "queued", "b@x.com": "duplicate"}}
    assert update_requests.outcome(many) == {"tone": "success", "text": "Se solicitó la actualización de 3 solicitudes a 2 colaboradores"}
    partial = update_requests.outcome({**many, "notified": 2, "excluded": [{"id": "9", "reason": "Cerrada"}]})
    assert partial["tone"] == "punch" and "notificaciones del Hub" in partial["text"] and "1 solicitud no se procesó" in partial["text"]
    assert update_requests.outcome({"eligible": [], "groups": [], "excluded": [{"id": "4", "reason": "Sin colaborador asignado"}]})["tone"] == "warn"


def test_notification_opens_with_a_brief_contextual_transition(world, tmp_path, monkeypatch):
    """La notificación declara su transición breve («Abriendo solicitud…»), nunca el texto de la notificación ni un cambio de vertical."""
    import config
    from webapp.routers import hub_notifications
    sent, inbox = world
    update_requests.execute(USER, "t", ["1"], origin="https://hub.example")
    assert inbox[0][1]["open_label"] == "Abriendo solicitud…"
    monkeypatch.undo()                                                       # notify REAL sobre un directorio temporal
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    assert hub_inbox.notify("uno@example.com", source="solicitudes", feature="update_request", key="k", text="largo texto", url="/x",
                            open_label="Abriendo solicitud…")
    [n] = [n for n in hub_inbox.items({"sub": "uno@example.com"}) if n["id"] == "solicitudes:k"]
    assert hub_notifications._view(n)["open_label"] == "Abriendo solicitud…"
    assert hub_notifications._view({**n, "open_label": ""})["open_label"] == "Abriendo notificación…"
    js = Path("webapp/static/hub_transition.js").read_text(encoding="utf-8")
    assert 'DECLARED_SELECTOR = "a[href][data-hub-transition-text]"' in js
    assert "data-hub-transition-text" in Path("webapp/static/hub_notifications.js").read_text(encoding="utf-8")


def test_capability_stays_protected_until_stage_b(monkeypatch):
    """Apagada (valor por defecto hasta el acceso contextual del colaborador): no se ofrece en el landing ni en «Otras acciones» y sus
    endpoints responden 404. No cambia la elegibilidad ni las otras acciones."""
    import config
    from fastapi.testclient import TestClient
    from tests.webapp.test_solicitudes_other_actions import _picker
    from webapp.main import app
    from webapp.routers import solicitudes as routes
    monkeypatch.setattr(config, "SOLICITUDES_UPDATE_REQUESTS_ENABLED", False)
    html = _picker(declined_available=True)
    assert 'data-rx="update"' not in html and "data-sol-update-history" not in html and 'data-rx="reclassify"' in html
    panel = Path("webapp/templates/partials/solicitudes_panel.html").read_text(encoding="utf-8")
    assert "{% if config.SOLICITUDES_UPDATE_REQUESTS_ENABLED %}" in panel.split('data-sol-action="actualizacion"', 1)[0][-400:]
    monkeypatch.setattr(routes, "_user", lambda request: {"sub": "arquitecto@example.com"})
    client = TestClient(app)
    for action in ("actualizacion", "actualizacion-confirmar"):
        response = client.post(f"/operaciones/solicitudes/bulk/{action}", headers={"Origin": "http://testserver", "HX-Request": "true"},
                               data={"selected_ids": '["1"]', "graph_token": "t"})
        assert response.status_code == 404
