"""«Asignaciones» V1 (panel analítico): carga RELATIVA de demandas por colaborador, sin puntajes ni disponibilidad, sin escrituras."""
import pytest
from fastapi.testclient import TestClient

from webapp.main import app
from webapp.routers import solicitudes as routes
from webapp.services import solicitudes_repository as repository, solicitudes_service as service
from webapp.services import solicitudes_snapshot

A = service.ASSIGNEES
ROSTER = {"1": "Ana", "2": "Bruno", "3": "Carla"}


def row(i, funnel, status, people, *, priority="", project="7", planned=None, actual=None):
    fields = {"Title": f"Demanda {i}", service.FUNNEL: funnel, service.STATUS: status, A + "LookupId": people,
              "Prioridad": priority, service.PROJECT + "LookupId": project}
    if planned:
        fields[service.PLANNED] = planned
    if actual:
        fields[service.ACTUAL] = actual
    return {"id": str(i), "fields": fields}


ROWS = [
    row(10, "Aprobado para Arquitectura", "En curso", ["1"], priority="Alta"),
    row(11, "Aprobado para Arquitectura", "Planificado", ["1", "2"], planned="2026-11-01"),     # compartida + inicio demorado
    row(12, "Solicitado", "Pendiente", ["2"], project="9"),                                    # potencial
    row(13, "Rechazado, Aplica Operaciones", "Pendiente", ["3"]),                               # cerrada (derivada)
    row(14, "Aprobado para Arquitectura", "Finalizado", ["3"]),                                 # cerrada
    row(99, "Aprobado para Arquitectura", "En curso", ["3"]),                                   # la propia solicitud
]
CURRENT = {A + "LookupId": ["2"], service.PROJECT + "LookupId": "7"}


def test_effective_potential_and_closed_states():
    assert [service.load_state(r) for r in ROWS] == ["en_curso", "planificado", "por_admitir", None, None, "en_curso"]
    assert service.load_state(row(1, "Aprobado para Arquitectura", "Desconocido", ["1"])) is None   # un estado desconocido no se adivina


def test_relative_load_is_explainable_and_excludes_the_current_request():
    load = service.assignment_load(ROWS, ROSTER, current_id="99", current_fields=CURRENT, today="2026-11-28")
    people = {p["name"]: p for p in load["people"]}
    assert [p["name"] for p in load["people"]] == ["Ana", "Bruno", "Carla"]                 # En curso → Planificadas → … → sin demandas
    assert people["Carla"]["total"] == 0 and people["Carla"]["requests"] == []                # 99 (propia) y cerradas excluidas
    assert people["Ana"]["effective"] == 2 and people["Ana"]["high"] == 1 and people["Ana"]["delayed"] == 1
    assert people["Bruno"]["effective"] == 1 and people["Bruno"]["potential"] == 1 and people["Bruno"]["assigned"]
    assert people["Ana"]["affinity"] == 2 and people["Bruno"]["affinity"] == 1             # mismo proyecto que la actual
    assert load["summary"] == {"requests": 2, "en_curso": 1, "planificado": 1, "pendiente": 0, "potential": 1, "people": 3,
                               "with_effective": 2, "without_effective": 1, "outside": 0}              # solicitudes únicas (11 compartida = 1)
    assert [b["key"] for b in people["Bruno"]["badges"]] == ["planificado", "por_admitir"]    # Arquitectura: conteos por estado, sin horas
    assert people["Ana"]["staffing"] is None and load["staffing_available"] is False
    assert all(len(p["requests"]) == p["total"] for p in load["people"])                       # cada indicador sale del detalle


def test_default_order_groups_by_state_then_count_then_name():
    rows = [row(1, "Aprobado para Arquitectura", "Pendiente", ["1", "1b"]), row(2, "Aprobado para Arquitectura", "Pendiente", ["1b"]),
            row(3, "Solicitado", "Pendiente", ["2"]), row(4, "Aprobado para Arquitectura", "Planificado", ["3"]),
            row(5, "Aprobado para Arquitectura", "En curso", ["4"])]
    roster = {"1": "Ana", "1b": "Zoe", "2": "Bruno", "3": "Carla", "4": "Dario", "5": "Eva"}
    load = service.assignment_load(rows, roster, current_id="99", current_fields={}, today="2026-11-28")
    assert [p["name"] for p in load["people"]] == ["Dario", "Carla", "Zoe", "Ana", "Bruno", "Eva"]


def test_roster_follows_timenotes_rules_plus_part_time_and_explicit_ids():
    roster = {"1": "Ana", "2": "Bruno", "3": "Carla", "4": "Dario", "5": "Eva", "6": "Fede", "136": "X", "161": "Y"}
    padron_ids = {"ana@d.com": "1", "bruno@d.com": "2", "carla@d.com": "3", "dario@d.com": "4", "eva@d.com": "5",
                  "x@d.com": "136", "y@d.com": "161"}
    act = {"Activo"}
    kept, excluded = service.depurate_roster(
        roster, padron_ids=padron_ids, non_collaborator=lambda e: e == "eva@d.com",
        estados={"1": act, "2": act, "3": {"Tentativo"}, "4": act, "5": act, "136": act, "161": act},
        availability={"1": "Full Time", "2": "Part Time", "3": "Full Time", "4": "", "5": "Full Time", "136": "Full Time", "161": "Full Time"})
    assert kept == {"1": "Ana", "2": "Bruno", "4": "Dario"}                                     # Full Time, Part Time y sin modalidad informada
    assert excluded == {"3": "Sin asignación Activa vigente", "5": "No colaborador (Carga de Horas)",
                        "6": "Sin persona resoluble en Colaboradores", "136": "Exclusión expresa", "161": "Exclusión expresa"}
    assert service.depurate_roster({"1": "Ana", "136": "X"})[0] == {"1": "Ana"}
    assert service.depurate_roster({"7": "Z"}, availability={"7": "Otra"})[1] == {"7": "Disponibilidad no reconocida"}
    assert service.depurate_roster({"161": "Y"}, padron_ids={})[1] == {"161": "Exclusión expresa (también: sin persona resoluble en Colaboradores)"}


def test_explicit_exceptions_are_by_governed_id_and_only_for_this_panel():
    pm_cp = {"126", "9", "168", "56", "156", "148", "129"}
    assert {k for k, v in service.ROSTER_EXCLUDED.items() if v == service._PM_CP} == pm_cp and {"136", "161"} <= set(service.ROSTER_EXCLUDED)
    roster = {"109": "José", "126": "Diego", "1": "Ana"}
    kept, excluded = service.depurate_roster(roster, padron_ids={"ana@d.com": "1"}, estados={"1": {"Activo"}}, availability={"1": "Full Time"})
    assert kept == {"109": "José", "1": "Ana"}                                                   # inclusión expresa: omite las reglas de Carga de Horas
    assert excluded == {"126": service._PM_CP + " (también: sin persona resoluble en Colaboradores)"}                 # fuente caída: no se inventan exclusiones


def test_excluded_assignees_do_not_create_ambiguous_figures():
    rows = [row(1, "Aprobado para Arquitectura", "En curso", ["1", "136"]), row(2, "Aprobado para Arquitectura", "En curso", ["136"])]
    load = service.assignment_load(rows, {"1": "Ana"}, current_id="99", current_fields={}, today="2026-11-28")
    assert [p["name"] for p in load["people"]] == ["Ana"] and load["people"][0]["total"] == 1
    assert load["summary"]["requests"] == 1 and load["summary"]["outside"] == 1


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(routes, "_user", lambda request: {"sub": "arq@danwor.com"})
    monkeypatch.setattr(repository, "read_item", lambda *a: {"id": "99", "fields": CURRENT})
    monkeypatch.setattr(repository, "lookup_options", lambda token, fields=None, **k: {A: dict(ROSTER)})
    monkeypatch.setattr(repository, "update_item", lambda *a, **k: pytest.fail("Asignaciones nunca escribe"))
    monkeypatch.setattr(routes, "_roster_sources", lambda *a: (None, None, None, None))
    return TestClient(app)


def test_panel_requires_the_funnel_authorization(client, monkeypatch):
    monkeypatch.setattr(repository, "edit_permissions", lambda *a: (True, False))
    assert client.post("/operaciones/solicitudes/99/asignaciones", data={"graph_token": "t"}).status_code == 403


def test_panel_renders_without_a_cached_snapshot(client, monkeypatch):
    monkeypatch.setattr(repository, "edit_permissions", lambda *a: (True, True))
    calls = []
    monkeypatch.setattr(repository, "read_requests", lambda token: calls.append(token) or ROWS)
    r = client.post("/operaciones/solicitudes/99/asignaciones", data={"graph_token": "token-sin-exp"})   # sin caché: relee la lista
    assert r.status_code == 200 and calls == ["token-sin-exp"]
    html = r.text
    assert "Carga relativa de demandas" in html and "No representa disponibilidad" in html and "%" not in html.split("bar-track")[0]
    assert html.index("Ana") < html.index("Bruno") < html.index("Carla") and "Asignado" in html
    assert "Solicitudes asignadas" in html and "con compromisos · " in html and "Sin compromisos registrados no implica disponibilidad" in html and "Padrón depurado parcialmente" in html
    assert 'href="/operaciones/solicitudes/11/editar"' in html and "Inicio demorado" in html and "Mismo proyecto" in html
    assert "/operaciones/solicitudes/99/editar" not in html                                  # la propia no figura en el detalle


from datetime import date as _date
from webapp.services.staffing_service import REFERENCE_MONTHLY_HOURS, StaffingOverviewRow


def srow(project, hours, status="Activo", start="2026-01-01", end=None, client=None):
    return StaffingOverviewRow(assignment_id=project, consultant_id="4", consultant_name="Darío Stegman", project_id=project,
                               project_name=project, allocation_value=hours, allocation_unit="hours_per_month", capacity_percentage=None,
                               status=status, start_date=_date.fromisoformat(start) if start else None,
                               end_date=_date.fromisoformat(end) if end else None, client_name=client)


DARIO = [srow("AYSA", 1), srow("Ayudín", 80), srow("Tenaris", 80, client="Tenaris SA"),
         srow("Piloto", 40, status="Tentativo"), srow("Futuro", 60, start="2027-01-01"), srow("Viejo", 50, end="2026-10-31")]


def test_staffing_occupancy_mirrors_assignments_today_on_the_common_reference():
    st = service.staffing_occupancy(DARIO, "2026-11-28")
    assert REFERENCE_MONTHLY_HOURS == 160 and st["reference"] == 160
    assert st["active"] == 161 and st["excess"] == 1 and st["residual"] == 0                  # caso Darío: 1 + 80 + 80 Activas vigentes hoy
    assert st["tentative"] == 40 and st["tentative_width"] == 0                               # Tentativas aparte: sin margen no se dibujan ni descuentan
    assert st["active_width"] == 100
    kinds = {a["project"]: a["kind"] for a in st["assignments"]}
    assert kinds["Futuro"] == "proxima" and kinds["Viejo"] == "vencida" and kinds["Tenaris SA - Tenaris"] == "vigente"
    light = service.staffing_occupancy([srow("A", 60), srow("T", 40, status="Tentativo")], "2026-11-28")
    assert light["residual"] == 100 and light["tentative_width"] == 25.0 and light["excess"] == 0   # la Tentativa no descuenta el margen


def test_default_order_is_residual_then_fewer_architecture_commitments():
    roster = {"1": "Ana", "2": "Bruno", "3": "Carla", "4": "Darío"}
    staffing = {"4": DARIO, "1": [srow("X", 80)], "2": [srow("Y", 80)]}
    load = service.assignment_load(ROWS, roster, current_id="99", current_fields=CURRENT, today="2026-11-28", staffing=staffing)
    assert [p["name"] for p in load["people"]] == ["Carla", "Bruno", "Ana", "Darío"]          # 160 margen; 80 (Bruno 1 efectiva < Ana 2); 0
    assert load["staffing_available"] and load["people"][-1]["staffing"]["excess"] == 1


def test_panel_renders_staffing_and_architecture_as_separate_dimensions(client, monkeypatch):
    monkeypatch.setattr(repository, "edit_permissions", lambda *a: (True, True))
    monkeypatch.setattr(repository, "read_requests", lambda token: ROWS)
    monkeypatch.setattr(routes, "_roster_sources", lambda *a: (None, None, None, {"1": DARIO}))
    html = client.post("/operaciones/solicitudes/99/asignaciones", data={"graph_token": "t"}).text
    assert "bar-track--segmented" in html and "161 / 160 h" in html and "Exceso 1 h" in html and "Tentativas 40 h" in html
    assert "Proyectos (Staffing)" in html and "Demandas de Arquitectura" in html and "Próxima" in html
    assert html.count("<p>Staffing: horas Activas vigentes hoy sobre una referencia común de 160 h/mes") == 1   # aclaración general: tooltip único
    assert "solicitudes-assignments__legend" not in html and "¿Cómo interpretar" not in html
    assert "mayor margen de horas, considerando sus compromisos y dedicaciones protegidas" in html and 'x-text="hints[sort]"' in html
    assert "sort: 'residual'" in html and ">Capacidad<" in html and ">Arquitectura<" in html and ">Afinidad<" in html
    assert not any(f">{x}<" in html for x in ("Residual", "Ocupación", "Estado", "Carga", "Prioridad"))   # tres perspectivas


def test_protected_dedication_reserves_the_reference_without_faking_staffing_hours():
    head = service.staffing_occupancy([], "2026-11-28", protected=service.PROTECTED_DEDICATION["109"])
    assert head["active"] == 0 and head["protected_hours"] == 160 and head["residual"] == 0 and head["excess"] == 0
    assert [(b["label"], b["hours"], b["width"]) for b in head["protected"]] == [("Canal protegido", 80, 50.0), ("Canal competitivo", 80, 50.0)]
    busy = service.staffing_occupancy([srow("Cliente", 20)], "2026-11-28", protected=service.PROTECTED_DEDICATION["109"])
    assert busy["active"] == 20 and busy["excess"] == 20 and busy["protected"][1]["width"] == 37.5   # horas reales intactas; la reserva se recorta en la barra
    load = service.assignment_load(ROWS, {"109": "Head", "3": "Carla"}, current_id="99", current_fields={}, today="2026-11-28",
                                   staffing={}, availability={"3": "Part Time"})
    assert [p["name"] for p in load["people"]] == ["Carla", "Head"]                            # Residual contempla la reserva
    assert {p["name"]: p["availability"] for p in load["people"]} == {"Carla": "Part Time", "Head": "Sin dato"}


def test_panel_renders_filters_protected_dedication_and_keeps_the_summary(client, monkeypatch):
    monkeypatch.setattr(repository, "edit_permissions", lambda *a: (True, True))
    monkeypatch.setattr(repository, "read_requests", lambda token: ROWS)
    monkeypatch.setattr(repository, "lookup_options", lambda token, fields=None, **k: {A: {**ROSTER, "109": "Head"}})
    monkeypatch.setattr(routes, "_roster_sources", lambda *a: (None, {"1": "Full Time"}, None, {}))
    html = client.post("/operaciones/solicitudes/99/asignaciones", data={"graph_token": "t"}).text
    assert html.index(">Filtros<") < html.index('<span class="eyebrow">Asignaciones</span>')
    assert "<details class=\"dashboard-section solicitudes-assignments__filters\">" in html                # colapsado por defecto
    assert all(f'<option value="{v}">' in html for v in ("Full Time", "Part Time", "Sin dato")) and 'data-availability="Full Time"' in html
    assert "Canal protegido 80 h" in html and "Canal competitivo 80 h" in html and "Modelo operativo (Funnel Operativo)" in html
    assert "Dedicación protegida" not in html and "no equivale a horas libres garantizadas" not in html
