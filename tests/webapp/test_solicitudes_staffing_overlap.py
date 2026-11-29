"""Warning «Posible redundancia con un servicio activo»: índice de asignaciones Activas vigentes hoy por colaborador × cliente (ids
gobernados), carga diferida fuera del camino crítico de la edición y lectura de Staffing compartida con el panel Asignaciones."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from webapp.main import app
from webapp.routers import solicitudes as routes
from webapp.services import solicitudes_repository as repository, solicitudes_service as service, solicitudes_snapshot
from webapp.services.staffing_service import StaffingOverviewRow


def srow(consultant, project, client, hours, status="Activo", start="2025-01-01", end=None, name="Darío Stegman"):
    return StaffingOverviewRow(assignment_id=f"{consultant}-{project}-{status}", consultant_id=consultant, consultant_name=name,
                               project_id=project, project_name=project, allocation_value=hours, allocation_unit="hours_per_month",
                               capacity_percentage=None, status=status, start_date=date.fromisoformat(start) if start else None,
                               end_date=date.fromisoformat(end) if end else None, client_id=client, client_name={"138": "Tenaris", "53": "AYSA"}.get(client))


ROWS = [srow("31", "358", "138", 80), srow("31", "208", "53", 1),
        srow("31", "400", "138", 40, status="Tentativo"),                     # Tentativa: no es servicio activo
        srow("31", "401", "138", 20, start="2027-01-01"),                     # futura
        srow("31", "402", "138", 30, end="2026-10-31")]                       # vencida
PROJECT_CLIENTS = {"358": ("138", "Tenaris"), "208": ("53", "AYSA"), "999": ("138", "Tenaris"), "777": (None, None)}


def test_index_keeps_only_active_assignments_in_force_today_by_governed_ids():
    index = service.staffing_overlap_index(ROWS, PROJECT_CLIENTS, "2026-11-28")
    assert index["active"] == {"31": {"name": "Darío Stegman", "clients": {"138": {"client": "Tenaris", "hours": 80.0, "count": 1},
                                                                           "53": {"client": "AYSA", "hours": 1.0, "count": 1}}}}
    assert index["clients"] == {"358": "138", "208": "53", "999": "138"}       # proyecto sin asignaciones también resuelve su cuenta


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(routes, "_user", lambda request: {"sub": "arq@danwor.com"})
    monkeypatch.setattr(repository, "read_item", lambda *a: {"id": "6", "fields": {}})
    monkeypatch.setattr(repository, "edit_permissions", lambda *a, **k: (True, True))
    monkeypatch.setattr(repository, "update_item", lambda *a, **k: pytest.fail("el warning nunca escribe"))
    return TestClient(app)


def test_overlap_endpoint_returns_the_index_and_degrades_silently(client, monkeypatch):
    monkeypatch.setattr(routes, "_staffing_bundle", lambda *a: (ROWS, PROJECT_CLIENTS))
    data = client.post("/operaciones/solicitudes/6/superposicion", data={"graph_token": "t"}).json()
    assert data["state"] == "ok" and data["active"]["31"]["clients"]["138"]["hours"] == 80 and data["clients"]["358"] == "138"
    monkeypatch.setattr(routes, "_staffing_bundle", lambda *a: None)              # Staffing no disponible: sin conclusiones
    assert client.post("/operaciones/solicitudes/6/superposicion", data={"graph_token": "t"}).json() == {"state": "unavailable"}
    monkeypatch.setattr(repository, "edit_permissions", lambda *a, **k: (True, False))
    assert client.post("/operaciones/solicitudes/6/superposicion", data={"graph_token": "t"}).status_code == 403


def test_staffing_bundle_is_shared_with_the_assignments_panel_and_never_caches_a_failure(monkeypatch):
    import base64, json, time
    claims = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
    token = f"h.{claims}.s"
    calls = []
    assert solicitudes_snapshot.cached("a@d.com", token, "staffing-test", lambda: calls.append(1)) is None
    assert solicitudes_snapshot.cached("a@d.com", token, "staffing-test", lambda: calls.append(1) or "rows") == "rows"
    assert solicitudes_snapshot.cached("a@d.com", token, "staffing-test", lambda: pytest.fail("segunda lectura")) == "rows"
    assert calls == [1, 1]                                                     # la falla no quedó guardada; el éxito sí se reutiliza
    solicitudes_snapshot.invalidate("a@d.com")
