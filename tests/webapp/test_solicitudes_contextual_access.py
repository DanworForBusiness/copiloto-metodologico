"""Solicitudes — acceso contextual del colaborador ASIGNADO sin Operaciones (hotfix del incidente #7, «Etapa B»).

A diferencia de `test_solicitudes_permissions.py` (que reemplaza el guard de la vertical `routes._user` y por eso SIEMPRE asumió acceso a
Operaciones: nunca podía detectar este circuito), acá corren los guards REALES: sesión firmada, admisión base al Hub, allowlist de Operaciones y
asignación acreditada por el padrón contra el registro vigente. Microsoft Graph queda simulado; nunca se escribe fuera del doble."""
from __future__ import annotations

import re
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from webapp import access
from webapp.main import app
from webapp.routers import solicitudes as routes
from webapp.services import auth_service, solicitudes_repository as repository, solicitudes_service as service
from webapp.services.reporting_repository import ReportingRepository

ORIGIN = {"Origin": "http://testserver"}
ASSIGNED, OTHER, HEAD, GESTOR, OUTSIDER = ("gabriela@example.com", "otro@example.com", "head@example.com", "gestor@example.com",
                                           "externo@otra.com")
PADRON = {ASSIGNED: "9", OTHER: "10", HEAD: "11", GESTOR: "12"}


def client(email: str) -> TestClient:
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(auth_service.COOKIE_NAME, auth_service.create_session({"email": email, "name": email.split("@")[0].title(),
                                                                          "first_name": "T", "family_name": "U"}))
    return c


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(access, "APP_OWNER", "owner@example.com")
    monkeypatch.setattr(auth_service, "ALLOWED_USERS", f"{ASSIGNED},{OTHER},{HEAD},{GESTOR}")     # OUTSIDER: sin admisión base al Hub
    monkeypatch.setattr(auth_service, "OPERATIONS_ALLOWED_USERS", f"{HEAD},{GESTOR}")               # ASSIGNED / OTHER: SIN Operaciones
    items = {
        "7": {"id": "7", "eTag": '"3"', "createdBy": {"user": {"email": GESTOR}},
              "fields": {"Title": "Integración SAP Ariba", service.STATUS: "Pendiente", service.FUNNEL: "Aprobado",
                         "Prioridad": "Media", service.ASSIGNEES + "LookupId": ["9"]}},
        "8": {"id": "8", "eTag": '"1"', "createdBy": {"user": {"email": GESTOR}},
              "fields": {"Title": "Solicitud ajena", service.STATUS: "Pendiente", service.FUNNEL: "Aprobado",
                         service.ASSIGNEES + "LookupId": ["10"]}},
    }
    writes = []
    monkeypatch.setattr(ReportingRepository, "get_colaboradores_padron", lambda self, token: ({}, dict(PADRON)))
    monkeypatch.setattr(repository, "read_item", lambda token, item_id: deepcopy(items[str(item_id)]))
    monkeypatch.setattr(repository, "lookup_options", lambda *a, **k: {
        service.STATUS: ["Pendiente", "En curso", "Finalizado"], service.ASSIGNEES: {"9": "Gabriela", "10": "Otro"}, service.PROJECT: {},
        repository.FUNNEL_CHOICES: ["Solicitado", "Aprobado"]})
    monkeypatch.setattr(repository, "read_creation_columns", lambda *a: [
        {"name": service.COMMENTS, "readOnly": False, "text": {"allowMultipleLines": True, "appendChangesToExistingText": False, "textType": "richText"}}])
    monkeypatch.setattr(repository, "read_item_versions", lambda *a: {"versions": [], "partial": False})
    monkeypatch.setattr(routes.solicitudes_snapshot, "invalidate", lambda *a: None)
    monkeypatch.setattr(routes.solicitudes_snapshot, "read", lambda *a, **k: [])

    def update(token, item_id, payload, etag):
        writes.append((str(item_id), deepcopy(payload)))
        items[str(item_id)]["fields"].update(payload)
        items[str(item_id)]["eTag"] = '"%d"' % (int(items[str(item_id)]["eTag"].strip('"')) + 1)
    monkeypatch.setattr(repository, "update_item", update)
    monkeypatch.setattr(repository, "delete_item", lambda *a: pytest.fail("eliminación inesperada"))
    return items, writes


def detail(c, item_id="7"):
    return c.post(f"/operaciones/solicitudes/{item_id}/detalle", headers=ORIGIN, data={"graph_token": "t"})


def save(c, item_id="7", **fields):
    return c.post(f"/operaciones/solicitudes/{item_id}/guardar", headers=ORIGIN, data={"graph_token": "t", **fields})


def ticket(html: str) -> str:
    return re.search(r'name="observation_ticket" value="([^"]+)"', html).group(1)


# 1 · 9 — acceso directo (el MISMO enlace de correo y notificación) del asignado sin Operaciones
def test_assigned_collaborator_without_operations_opens_the_linked_request(env):
    c = client(ASSIGNED)
    page = c.get("/operaciones/solicitudes/7/editar")
    assert page.status_code == 200 and 'hx-post="/operaciones/solicitudes/7/detalle"' in page.text
    assert "Solicitud #7" in page.text and "/operaciones/staffing/asignaciones" not in page.text   # nav acotada: ningún link a un 403
    assert "Volver a Solicitudes" not in page.text and "solicitudes-bulk-dialog" not in page.text and "solicitudes-funnel-panel" not in page.text
    body = detail(c).text
    # LA MISMA pantalla de edición: Status Arquitectura y «Nueva observación» editables; el resto de los campos en solo lectura; sin acciones privilegiadas.
    assert "Integración SAP Ariba" in body and f'name="{service.STATUS}"' in body and 'name="new_observation"' in body
    assert all(f'name="{f}"' not in body for f in (service.ASSIGNEES, "Prioridad", service.PLANNED, service.ACTUAL))   # campos de solicitante: solo lectura
    assert "/funnel" not in body and "data-solicitudes-reject-open" not in body and "Eliminar solicitud" not in body  # sin acciones privilegiadas


def test_notification_and_mail_links_point_to_the_same_contextual_route():
    src = open("webapp/services/solicitudes_update_requests.py", encoding="utf-8").read()
    assert src.count('/operaciones/solicitudes/{item_id}/editar') == 1 and "/operaciones/solicitudes/{item['id']}/editar" in src


# 2 · 10 — avance con los campos autorizados, firmado en el historial
def test_assigned_collaborator_records_progress_and_it_reaches_the_history(env):
    items, writes = env
    c = client(ASSIGNED)
    tk = ticket(detail(c).text)
    r = save(c, etag='"3"', observation_ticket=tk, new_observation="Avance: relevamiento terminado",
             **{service.STATUS: "En curso"})                                # editables para el colaborador: SOLO Status + observación
    assert "data-solicitudes-saved" in r.text
    (item_id, payload), = writes
    assert item_id == "7" and payload[service.STATUS] == "En curso" and service.ACTUAL not in payload
    assert "Avance: relevamiento terminado" in payload[service.COMMENTS]
    hist = c.post("/operaciones/solicitudes/7/historial", headers=ORIGIN, data={"graph_token": "t"})
    assert hist.status_code == 200 and "Avance: relevamiento terminado" in hist.text


# 3 — campos privilegiados rechazados aunque la petición esté manipulada
@pytest.mark.parametrize("field,value", [("Prioridad", "Alta"), (service.ASSIGNEES, "9"), (service.PLANNED, "2026-12-01"),
                                         (service.ACTUAL, "2026-12-01"), (service.PROJECT, "1"), (service.DESCRIPTION, "Otro alcance"),
                                         ("Title", "Otro título"), (service.COMMENTS, "Reemplazar historia"), ("confirm_admission", "yes"),
                                         ("new_clarification", "x"), (service.FUNNEL, "Rechazado")])
def test_assigned_collaborator_cannot_touch_privileged_fields(env, field, value):
    _, writes = env
    r = save(client(ASSIGNED), etag='"3"', **{service.STATUS: "En curso", field: value})
    assert r.status_code == 403 and not writes


def test_admission_stays_with_architecture(env):
    items, writes = env
    items["7"]["fields"][service.FUNNEL] = "Solicitado"
    r = save(client(ASSIGNED), etag='"3"', **{service.STATUS: "En curso"})
    assert "Arquitectura e Innovación" in r.text and not writes


# 4 — el acceso derivado NO da Operaciones
@pytest.mark.parametrize("method,path", [("get", "/operaciones/solicitudes"), ("post", "/operaciones/solicitudes/data"),
                                         ("get", "/operaciones/solicitudes/nueva"), ("post", "/operaciones/solicitudes/7/funnel"),
                                         ("post", "/operaciones/solicitudes/7/asignaciones"), ("post", "/operaciones/solicitudes/7/rechazar"),
                                         ("post", "/operaciones/solicitudes/7/eliminar"), ("post", "/operaciones/solicitudes/7/reclasificar"),
                                         ("get", "/operaciones/staffing/asignaciones")])
def test_assignment_never_grants_the_operations_vertical(env, method, path):
    c = client(ASSIGNED)
    r = getattr(c, method)(path, headers=ORIGIN, **({"data": {"graph_token": "t"}} if method == "post" else {}))
    assert r.status_code == 403


# 5 · 6 · 7 — no asignado, otro id y reasignación
def test_not_assigned_collaborator_gets_no_data_nor_writes(env):
    _, writes = env
    c = client(OTHER)                                          # asignado a la #8, no a la #7
    body = detail(c, "7").text
    assert "solo puede abrirla su colaborador asignado" in body and "Integración SAP Ariba" not in body
    assert 'name="new_observation"' not in body and f'name="{service.STATUS}"' not in body            # sin formulario de edición ni datos
    assert "Ya no sos el colaborador asignado" in save(c, "7", etag='"3"', **{service.STATUS: "En curso"}).text and not writes
    assert c.post("/operaciones/solicitudes/7/historial", headers=ORIGIN, data={"graph_token": "t"}).status_code == 403


def test_changing_the_id_in_the_url_does_not_open_another_request(env):
    body = detail(client(ASSIGNED), "8").text
    assert "Solicitud ajena" not in body and "solo puede abrirla su colaborador asignado" in body
    assert "Volver a Solicitudes" not in body and 'href="/operaciones/solicitudes"' not in body   # ningún enlace que termine en 403


def test_reassignment_revokes_the_derived_access(env):
    items, writes = env
    c = client(ASSIGNED)
    tk = ticket(detail(c).text)
    items["7"]["fields"][service.ASSIGNEES + "LookupId"] = ["10"]                      # Arquitectura reasigna la solicitud
    assert "Integración SAP Ariba" not in detail(c).text
    r = save(c, etag='"3"', observation_ticket=tk, new_observation="Tarde", **{service.STATUS: "En curso"})
    assert "Ya no sos el colaborador asignado" in r.text and not writes


def test_without_base_hub_admission_nothing_opens(env):
    c = client(OUTSIDER)
    assert c.get("/operaciones/solicitudes/7/editar").status_code == 403
    assert detail(c).status_code == 403


def test_without_graph_token_history_is_not_shown_to_the_collaborator(env):
    assert client(ASSIGNED).post("/operaciones/solicitudes/7/historial", headers=ORIGIN, data={}).status_code == 403


# 8 — Head de Arquitectura y gestores: comportamiento existente
def test_operations_users_keep_their_existing_experience(env):
    gestor = client(GESTOR)                                    # creador con Operaciones, no asignado
    page = gestor.get("/operaciones/solicitudes/7/editar").text
    assert "Volver a Solicitudes" in page and "/operaciones/staffing/asignaciones" in page and "solicitudes-bulk-dialog" in page
    body = detail(gestor).text
    assert 'name="Prioridad"' in body and "Eliminar solicitud" in body           # formulario de edición de siempre, con acciones de gestión
    head = client(HEAD)                                        # Operaciones, ni creador ni asignado: consulta como siempre
    assert 'name="new_observation"' not in detail(head).text
    assert client(GESTOR).get("/operaciones/solicitudes").status_code == 200
