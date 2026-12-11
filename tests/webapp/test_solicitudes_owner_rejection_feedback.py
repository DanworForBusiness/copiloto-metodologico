"""Solicitudes de Arquitectura — mejoras puntuales:

A. Rechazo / Derivación a Operaciones por APP_OWNER en cualquier estado (remediación administrativa), con restricciones intactas para los
   demás roles; correo solo si la solicitud NO estaba cerrada.
B. Cierre notificado al solicitante con invitación a valorar (transición efectiva a «Finalizado», sin duplicados ni retroactivos) y valoración
   contextual por recurso y acción (solicitante invitado, sin Operaciones), persistida una sola vez y visible en la consulta/edición.
Adendum. «Solicitar feedback» manual (APP_OWNER) con el MISMO servicio, plantilla y registro que el cierre automático.

SharePoint/Graph simulados (fixtures de test_solicitudes_journal); el correo se intercepta en `notifications.emit` (nunca se envía).
"""
from __future__ import annotations

import pytest

from webapp import access
from webapp.routers import solicitudes as routes
from webapp.services import auth_service, notifications
from webapp.services import solicitudes_admission as admission
from webapp.services import solicitudes_bulk as bulk
from webapp.services import solicitudes_repository as repository
from webapp.services import solicitudes_service as service
from webapp.services import solicitudes_valoracion as valoracion
from tests.webapp.test_solicitudes_journal import USER, columns, send, setup  # noqa: F401 — fixtures
from tests.webapp.test_solicitudes_bulk import lab  # noqa: F401 — fixture del listado

OWNER = "owner@example.com"
REQUESTER = {"sub": "solicitante@example.com", "email": "solicitante@example.com", "name": "Sol Icitante"}
STRANGER = {"sub": "otra@example.com", "email": "otra@example.com", "name": "Otra Persona"}
CLOSING = "Entregamos el modelo de stock y la documentación de soporte."


@pytest.fixture
def env(setup, monkeypatch, tmp_path):  # noqa: F811
    """Solicitud #1 con título y solicitante acreditado; correo interceptado; registro de valoraciones aislado."""
    sent = []
    monkeypatch.setattr(valoracion, "ROOT", tmp_path / "valoraciones")
    monkeypatch.setattr(notifications, "enabled", lambda: True)
    monkeypatch.setattr(notifications, "emit", lambda event, key, data, origin=None: sent.append((event, key, data)) or "queued")
    monkeypatch.setattr(notifications, "delivery_status", lambda event, key: {"state": "accepted", "category": "none", "http_status": 202})
    monkeypatch.setattr(repository, "creator_email", lambda token, item: REQUESTER["email"])
    monkeypatch.setattr(repository, "lookup_options", lambda *a, **k: {
        service.STATUS: ["Pendiente", "En curso", "Finalizado", "Suspendido"], service.PROJECT: {}, service.ASSIGNEES: {}})
    setup[1]["fields"]["Title"] = "Modelo de stock"
    setup[1]["lastModifiedDateTime"] = "2026-12-10T18:05:00Z"
    return {"client": setup[0], "current": setup[1], "calls": setup[2], "sent": sent, "setup": setup}


def as_owner(monkeypatch):
    monkeypatch.setitem(USER, "sub", OWNER)
    monkeypatch.setattr(access, "APP_OWNER", OWNER)
    monkeypatch.setattr(auth_service, "session_user", lambda request: USER)      # misma identidad que resuelve el guard de la ruta


def as_architect(monkeypatch):
    """Rol con autorización de Arquitectura sobre la solicitud (asignado), que NO es APP_OWNER."""
    monkeypatch.setattr(access, "APP_OWNER", "alguien-mas@example.com")
    monkeypatch.setattr(repository, "edit_permissions", lambda *a, **k: (True, True))
    monkeypatch.setattr(auth_service, "session_user", lambda request: USER)


def reject(env, decision="derive"):
    return send(env["setup"], path="rechazar", reason="No corresponde a Arquitectura.", confirm_rejection="yes", decision=decision)


# ── A. Rechazo / derivación por APP_OWNER ────────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("funnel,status,mail", [
    (admission.REQUESTED, "Pendiente", True),                 # pendiente: comportamiento de siempre
    (admission.APPROVED, "En curso", True),                   # en curso: remediación, no cerrada → correo existente
    (admission.APPROVED, "Finalizado", False),                # finalizada (cerrada): remediación administrativa, sin correo
])
def test_owner_derives_in_any_state_preserving_history(env, monkeypatch, funnel, status, mail):
    as_owner(monkeypatch)
    env["current"]["fields"].update({service.FUNNEL: funnel, service.STATUS: status})
    original = env["current"]["fields"][service.COMMENTS]
    response = reject(env)
    assert "data-solicitudes-saved" in response.text
    (payload, _etag), = env["calls"]
    assert set(payload) == {service.FUNNEL, service.COMMENTS} and payload[service.FUNNEL] == admission.REJECTED
    assert payload[service.COMMENTS].startswith(original)                        # movimientos previos intactos; justificación anexada
    assert env["current"]["fields"][service.STATUS] == status                     # el estado de Arquitectura no cambia
    events = [e for e, _k, _d in env["sent"]]
    assert events == (["operations.architecture_request.rejected"] if mail else [])
    if not mail:
        assert 'data-solicitudes-notification="skipped_closed"' in response.text


def test_same_decision_is_never_rewritten(env, monkeypatch):
    as_owner(monkeypatch)
    env["current"]["fields"].update({service.FUNNEL: admission.REJECTED, service.STATUS: "Finalizado"})
    assert "data-solicitudes-saved" not in reject(env).text
    assert not env["calls"] and not env["sent"]


@pytest.mark.parametrize("status", ["En curso", "Finalizado"])
def test_other_roles_keep_the_requested_only_restriction(env, monkeypatch, status):
    as_architect(monkeypatch)
    env["current"]["fields"].update({service.FUNNEL: admission.APPROVED, service.STATUS: status})
    response = reject(env)
    assert "data-solicitudes-saved" not in response.text and "ya tiene una decisión de admisión" in response.text
    assert not env["calls"] and not env["sent"]


@pytest.mark.parametrize("owner", [False, True])
def test_edit_screen_offers_the_action_to_owner_only(env, monkeypatch, owner):
    env["current"]["fields"].update({service.FUNNEL: admission.APPROVED, service.STATUS: "Finalizado"})
    (as_owner if owner else as_architect)(monkeypatch)
    page = send(env["setup"], path="detalle").text
    if not owner:
        assert "data-solicitudes-reject-open" not in page and 'id="solicitudes-reject-dialog"' not in page
        return
    assert "data-solicitudes-reject-open" in page and "Derivar a Operaciones" in page and 'id="solicitudes-reject-dialog"' in page and "data-owner-remediation" in page
    assert "no se enviará correo" in page


# ── B1. Correo de cierre ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_effective_finalization_sends_one_closure_mail_with_the_recorded_message(env, monkeypatch):
    as_owner(monkeypatch)
    env["current"]["fields"].update({service.FUNNEL: admission.APPROVED, service.STATUS: "En curso"})
    assert "data-solicitudes-saved" in send(env["setup"], new_observation=CLOSING, **{service.STATUS: "Finalizado"}).text
    (event, key, data), = env["sent"]
    assert event == valoracion.EVENT and key.startswith("1:closed:")
    assert data["requester_email"] == REQUESTER["email"] and data["message"] == CLOSING and data["status"] == "Finalizado"
    assert [r["stars"] for r in data["rating_links"]] == [1, 2, 3, 4, 5]
    assert data["rating_links"][3]["url"].endswith("/operaciones/solicitudes/1/valoracion?estrellas=4")
    # Guardados sucesivos de una solicitud YA finalizada: ningún correo nuevo.
    assert "data-solicitudes-saved" in send(env["setup"], etag='"8"', Prioridad="Alta").text
    assert "data-solicitudes-saved" in send(env["setup"], etag='"8"', new_observation="Nota posterior").text
    assert len(env["sent"]) == 1
    assert [r["movement"] for r in valoracion.history_rows("1")] == [valoracion.MOVEMENT_CLOSURE]


def test_other_transitions_and_rejected_requests_do_not_send_closure(env, monkeypatch):
    as_owner(monkeypatch)
    env["current"]["fields"].update({service.FUNNEL: admission.APPROVED, service.STATUS: "Pendiente"})
    send(env["setup"], **{service.STATUS: "En curso"})
    assert not env["sent"]
    assert not valoracion.attended({service.STATUS: "Finalizado", service.FUNNEL: admission.REJECTED})


def test_closure_mail_renders_with_the_hub_layout(env):
    html = notifications.build_message(valoracion.EVENT, {
        "id": "1", "title": "Modelo de stock", "project": "Kensing", "status": "Finalizado", "closed_at": "10/12/2026 15:05",
        "message": CLOSING, "url": "https://hub/operaciones/solicitudes/1/editar", "requester_email": REQUESTER["email"],
        "rating_links": [{"stars": n, "label": valoracion.SCALE[n], "url": f"https://hub/operaciones/solicitudes/1/valoracion?estrellas={n}"} for n in valoracion.SCALE],
    }, [REQUESTER["email"]])["message"]
    body = html["body"]["content"]
    assert html["subject"].startswith("Solicitud finalizada") and CLOSING in body and "Mensaje de cierre" in body
    assert all(f"valoracion?estrellas={n}" in body for n in range(1, 6)) and "Muy satisfecho" in body
    assert "es opcional y te lleva un minuto" not in body
    assert notifications.recipients_for(notifications.EVENTS[valoracion.EVENT], {"requester_email": REQUESTER["email"]}) == ([REQUESTER["email"]], [])


# ── B2/B3. Valoración contextual ─────────────────────────────────────────────────────────────────────────────────────────────────────
def invite(env, monkeypatch):
    as_owner(monkeypatch)
    env["current"]["fields"].update({service.FUNNEL: admission.APPROVED, service.STATUS: "En curso"})
    send(env["setup"], new_observation=CLOSING, **{service.STATUS: "Finalizado"})
    env["calls"].clear()


def session(monkeypatch, user):
    monkeypatch.setattr(auth_service, "session_user", lambda request: user)
    monkeypatch.setattr(auth_service, "is_authorized", lambda email: True)       # admisión base al Hub (sin Operaciones)


def rate(env, **data):
    return env["client"].post("/operaciones/solicitudes/1/valoracion", headers={"Origin": "http://testserver", "HX-Request": "true"}, data=data)


def test_requester_without_operations_rates_once(env, monkeypatch):
    invite(env, monkeypatch)
    session(monkeypatch, REQUESTER)
    monkeypatch.setattr(routes.operations_access, "is_operations_authorized", lambda request: False)
    page = env["client"].get("/operaciones/solicitudes/1/valoracion?estrellas=4")
    assert page.status_code == 200 and 'value="4" required checked' in page.text and "Modelo de stock" in page.text
    assert valoracion.rating("1") is None                                          # el GET del enlace nunca registra
    # Shell mínimo: sin sidebar ni navegación de Operaciones; escala centrada con la descripción SOLO de la elegida (CSS por valor).
    assert "platform-topbar" not in page.text and "module-link" not in page.text and 'class="glass access-login rating-card"' in page.text
    assert page.text.count('class="rating-sr">') == 6 and '<span data-stars="4">Satisfecho</span>' in page.text
    done = rate(env, stars="4", comment="Muy buena respuesta")
    assert "data-rating-done" in done.text and "¡Gracias por tu valoración!" in done.text
    retry = rate(env, stars="1", comment="otro")                                   # reintento / segundo envío: no duplica ni reescribe
    assert "Ya registraste tu valoración" in retry.text
    stored = valoracion.rating("1")
    assert (stored["stars"], stored["label"], stored["comment"], stored["requester_email"]) == (4, "Satisfecho", "Muy buena respuesta", REQUESTER["email"])
    assert not env["calls"]                                                        # nada se escribe en SharePoint (no reabre ni cambia estado)
    assert [r["movement"] for r in valoracion.history_rows("1")] == [valoracion.MOVEMENT_CLOSURE, valoracion.MOVEMENT_RATING]


@pytest.mark.parametrize("who", [STRANGER, {"sub": OWNER, "email": OWNER, "name": "Owner"}])
def test_non_invited_users_cannot_rate(env, monkeypatch, who):
    invite(env, monkeypatch)
    session(monkeypatch, who)
    assert env["client"].get("/operaciones/solicitudes/1/valoracion?estrellas=5").status_code == 403
    assert "data-rating-denied" in rate(env, stars="5").text
    assert valoracion.rating("1") is None


def test_rating_requires_session_admission_and_valid_input(env, monkeypatch):
    invite(env, monkeypatch)
    monkeypatch.setattr(auth_service, "session_user", lambda request: None)
    assert env["client"].get("/operaciones/solicitudes/1/valoracion", follow_redirects=False).status_code == 303
    session(monkeypatch, REQUESTER)
    monkeypatch.setattr(auth_service, "is_authorized", lambda email: False)
    assert env["client"].get("/operaciones/solicitudes/1/valoracion").status_code == 403
    monkeypatch.setattr(auth_service, "is_authorized", lambda email: True)
    assert "Elegí una valoración" in rate(env, stars="9").text
    assert "campos no permitidos" in rate(env, stars="3", status="Finalizado").text
    assert env["client"].post("/operaciones/solicitudes/1/valoracion", headers={"Origin": "https://evil.example"}, data={"stars": "3"}).status_code == 403
    assert valoracion.rating("1") is None


def test_feedback_is_shown_in_the_existing_edit_screen(env, monkeypatch):
    invite(env, monkeypatch)
    valoracion.submit("1", REQUESTER, 5, "Excelente")
    page = send(env["setup"], path="detalle").text
    assert 'data-service-rating="5"' in page and "Muy satisfecho" in page and "Excelente" in page


# ── Adendum: «Solicitar feedback» manual ─────────────────────────────────────────────────────────────────────────────────────────────
def rows():
    base = {service.FUNNEL: admission.APPROVED}
    return [
        {"id": "10", "fields": {**base, "Title": "Histórica finalizada", service.STATUS: "Finalizado"}, "project_label": "Kensing"},
        {"id": "11", "fields": {**base, "Title": "Vigente", service.STATUS: "En curso"}},
        {"id": "12", "fields": {**base, "Title": "Ya valorada", service.STATUS: "Finalizado"}},
        {"id": "13", "fields": {service.FUNNEL: admission.REJECTED, "Title": "Derivada", service.STATUS: "Finalizado"}},
    ]


def bulk_post(env, action, ids):
    return env["client"].post(f"/operaciones/solicitudes/bulk/{action}", headers={"Origin": "http://testserver", "HX-Request": "true"},
                              data={"graph_token": "fixture-secret", "selected_ids": __import__("json").dumps(ids), "context": "landing"})


def test_manual_feedback_reports_processed_and_skipped_and_reuses_the_same_mail(env, monkeypatch):
    as_owner(monkeypatch)
    monkeypatch.setattr(bulk, "selection", lambda actor, token, ids, **k: [r for r in rows() if r["id"] in ids])
    valoracion.invitation_for  # noqa: B018 — mismo módulo
    valoracion._save("12", {**valoracion.load("12"), "invitations": [{"key": "x", "requester_email": REQUESTER["email"], "at": "2026-12-01T10:00:00+00:00"}],
                             "rating": {"stars": 3, "label": "Neutral", "comment": "", "requester_email": REQUESTER["email"], "at": "2026-12-02T10:00:00+00:00"}})
    dialog = bulk_post(env, "feedback", ["10", "11", "12", "13"]).text
    assert "data-sol-feedback-eligible" in dialog and "#10" in dialog
    for reason in ("No está finalizada", "Ya tiene una valoración registrada", "Rechazada o derivada"):
        assert reason in dialog
    response = bulk_post(env, "feedback-confirmar", ["10", "11", "12", "13"])
    assert "dw-busy-result" in response.headers["HX-Trigger"]
    (event, key, data), = env["sent"]
    assert event == valoracion.EVENT and key.startswith("10:feedback:") and data["requester_email"] == REQUESTER["email"]
    assert set(data) >= {"message", "rating_links", "url", "status", "title"}                                  # MISMO contrato que el automático
    bulk_post(env, "feedback-confirmar", ["10"])                                                                   # reiteración manual explícita
    assert len(env["sent"]) == 2 and env["sent"][0][1] != env["sent"][1][1]
    assert [r["movement"] for r in valoracion.history_rows("10")] == [valoracion.MOVEMENT_REQUEST] * 2
    assert not env["calls"]                                                                                        # sin cambios en SharePoint


def test_manual_feedback_is_owner_only(env, monkeypatch):
    as_architect(monkeypatch)
    monkeypatch.setattr(bulk, "selection", lambda actor, token, ids, **k: rows())
    assert "Solo el owner" in bulk_post(env, "feedback", ["10"]).text
    assert bulk_post(env, "feedback-confirmar", ["10"]).status_code == 403
    assert not env["sent"]


# ── Feedback recibido: correo a Arquitectura + bandeja del owner, una sola vez ───────────────────────────────────────────────────────
def test_registered_rating_notifies_architecture_and_owner_inbox_once(env, monkeypatch):
    from webapp.services import hub_inbox
    invite(env, monkeypatch)
    inbox = []
    monkeypatch.setattr(hub_inbox, "notify", lambda email, **kw: inbox.append((email, kw)) or True)
    session(monkeypatch, REQUESTER)
    env["sent"].clear()
    rate(env, stars="2", comment="Faltó seguimiento")
    rate(env, stars="2", comment="Faltó seguimiento")                         # reintento: sin nueva notificación
    (event, key, data), = env["sent"]
    assert event == valoracion.RATED_EVENT and key == "1:rated"
    assert data["id"] == "1" and data["title"] == "Modelo de stock" and REQUESTER["email"] in data["requester"]
    assert data["rating"].endswith("2/5 · Insatisfecho") and data["comment"] == "Faltó seguimiento"
    assert data["url"].endswith("/operaciones/solicitudes/1/editar")
    assert [(email, kw["key"], kw["url"]) for email, kw in inbox] == [(OWNER, "1:rated", "/operaciones/solicitudes/1/editar")]
    spec = notifications.EVENTS[valoracion.RATED_EVENT]
    assert spec.to_setting == "NOTIFICATIONS_ARQ_RECIPIENTS" and not spec.requester_to
    body = notifications.build_message(valoracion.RATED_EVENT, data, ["arq@example.com"])["message"]["body"]["content"]
    assert "Faltó seguimiento" in body and "2/5 · Insatisfecho" in body and "Ver la solicitud en el Hub" in body


def test_closed_list_marks_requests_with_feedback(lab, monkeypatch, tmp_path):  # noqa: F811
    from bs4 import BeautifulSoup
    monkeypatch.setattr(valoracion, "ROOT", tmp_path / "valoraciones")
    lab["rows"]["3"]["fields"].update({service.FUNNEL: admission.APPROVED, service.STATUS: "Finalizado"})
    lab["rows"]["4"]["fields"].update({service.FUNNEL: admission.APPROVED, service.STATUS: "Finalizado"})
    valoracion._save("3", {**valoracion.load("3"), "rating": {"stars": 5, "label": "Muy satisfecho", "comment": "", "requester_email": "x@example.com",
                                                             "at": "2026-12-11T20:00:00+00:00"}})
    soup = BeautifulSoup(lab["client"].post("/operaciones/solicitudes/data", data={"graph_token": "fake"}).text, "html.parser")
    marks = soup.select("#solicitudes-cerradas [data-sol-rating]")
    assert [m["data-sol-rating"] for m in marks] == ["5"] and "Muy satisfecho" in marks[0].select_one(".chart-tooltip").text
    assert not soup.select("#solicitudes-vigentes [data-sol-rating]")
