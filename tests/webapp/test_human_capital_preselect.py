"""test_human_capital_preselect.py — «Preseleccionar» desde Candidatos (ficha y selección múltiple): incorpora candidatos a una búsqueda con la MISMA operación que «Agregar candidato» del
detalle de la búsqueda (`add_candidate_to_busqueda`). Cubre: individual, múltiple con resultados parciales, ya asociados, no duplicación, elegibilidad («No reconsiderar»), búsquedas que no
admiten candidatos (cerrada / solicitud no tomada), permisos y no regresión del flujo original desde Búsquedas."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import config
from webapp.main import app
from webapp.services import auth_service, busqueda_repository, human_capital_service, profile_repository

_EMAIL = "hc-preselect-test@danwor.com"
_ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(auth_service, "ALLOWED_USERS", "ALL")
    monkeypatch.setattr(auth_service, "HUMAN_CAPITAL_ALLOWED_USERS", _EMAIL)
    monkeypatch.setattr(auth_service, "OPERATIONS_ALLOWED_USERS", "")
    monkeypatch.setattr(auth_service, "COMMERCIAL_ALLOWED_USERS", "")
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(busqueda_repository.remote_store, "push_path", lambda path: True)
    monkeypatch.setattr(busqueda_repository.remote_store, "delete_path", lambda path: True)
    monkeypatch.setattr(busqueda_repository.remote_store, "enabled", lambda: False)
    monkeypatch.setattr(profile_repository.remote_store, "push_path", lambda path: True)
    monkeypatch.setattr(profile_repository.remote_store, "enabled", lambda: False)


def _client(email: str = _EMAIL) -> TestClient:
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(auth_service.COOKIE_NAME, auth_service.create_session({"email": email, "name": "P T", "first_name": "P", "family_name": "T"}))
    return c


def _profile(first: str, mark: str | None = None) -> str:
    return profile_repository.create({"first_name": first, "last_name": "Test", "email": f"{first.lower()}@danwor.com", "potential_mark": mark})["profile_id"]


def _busqueda(nombre: str = "Consultor SAP") -> str:
    return human_capital_service.create_busqueda({"nombre_puesto": nombre, "fecha_apertura": "2026-11-01"})["busqueda_id"]


def _apps(bid: str) -> list[dict]:
    return human_capital_service.get_busqueda(bid)["candidatos"]


def _preselect(c, bid, ids):
    return c.post(f"/cchh/candidatos/preseleccionar/{bid}", data={"profile_ids": ids}, headers=_ORIGIN)


# ── individual ──────────────────────────────────────────────────────────────

def test_single_preselect_adds_in_preseleccion_with_history_and_offers_link():
    c, pid, bid = _client(), _profile("Ana"), _busqueda()
    r = _preselect(c, bid, [pid])
    assert r.status_code == 200
    apps = _apps(bid)
    assert len(apps) == 1 and apps[0]["profile_id"] == pid and apps[0]["etapa"] == busqueda_repository.ETAPA_INICIAL
    assert "Se incorporó a <strong>Ana Test</strong> en Preselección." in r.text
    assert f'href="/cchh/busquedas/{bid}"' in r.text and "Ir a la búsqueda" in r.text
    # mismo evento de historial que el flujo original (asociado, con actor)
    hist = human_capital_service.proceso_historial_view(human_capital_service.get_busqueda(bid))
    assert hist  # el historial del proceso registra la asociación


def test_picker_lists_only_active_managed_busquedas_and_marks_already_included():
    c, pid = _client(), _profile("Ana")
    activa, cerrada, pendiente = _busqueda("Activa"), _busqueda("Cerrada"), _busqueda("Pendiente")
    human_capital_service.close_busqueda(cerrada)
    busqueda_repository._mutate(pendiente, lambda d: d.__setitem__("solicitud", {"estado": busqueda_repository.SOLICITUD_ENVIADA}))
    otra = _busqueda("Otra")
    human_capital_service.add_candidate_to_busqueda(otra, pid)
    r = c.post("/cchh/candidatos/preseleccionar", data={"profile_ids": [pid]}, headers=_ORIGIN)
    assert r.status_code == 200
    assert f'data-preselect-busqueda="{activa}"' in r.text and f'data-preselect-busqueda="{otra}"' in r.text
    assert f'data-preselect-busqueda="{cerrada}"' not in r.text and f'data-preselect-busqueda="{pendiente}"' not in r.text
    assert "Ya incluido" in r.text
    assert f"/cchh/candidatos/preseleccionar/{otra}" not in r.text   # sin acción para la búsqueda donde ya está
    assert f"/cchh/candidatos/preseleccionar/{activa}" in r.text
    assert human_capital_service.get_busqueda(activa)["candidatos"] == []   # abrir el selector no incorpora a nadie


# ── múltiple / resultados parciales / duplicados ───────────────────────────

def test_multi_preselect_reports_added_already_and_rejected_without_duplicates():
    c, bid = _client(), _busqueda()
    a, b, ya, bloqueado = _profile("Ana"), _profile("Beto"), _profile("Ciro"), _profile("Dora", mark="No reconsiderar")
    human_capital_service.add_candidate_to_busqueda(bid, ya)
    r = _preselect(c, bid, [a, b, ya, bloqueado, a, "no-existe"])
    assert r.status_code == 200
    ids = [x["profile_id"] for x in _apps(bid)]
    assert sorted(ids) == sorted([ya, a, b]) and len(ids) == len(set(ids))
    assert 'data-preselect-added="2"' in r.text
    assert 'data-preselect-already="1"' in r.text and "Ciro Test ya estaba asociado" in r.text
    assert 'data-preselect-problems="2"' in r.text and "No reconsiderar" in r.text
    # reintento: nada nuevo, todos «ya asociados», sin duplicar
    r2 = _preselect(c, bid, [a, b, ya])
    assert 'data-preselect-already="3"' in r2.text and "data-preselect-added" not in r2.text
    assert len(_apps(bid)) == 3


def test_finalized_application_allows_new_association_same_as_original_contract():
    bid, pid = _busqueda(), _profile("Ana")
    app_id = human_capital_service.add_candidate_to_busqueda(bid, pid)["candidatos"][0]["application_id"]
    human_capital_service.move_application_stage(bid, app_id, busqueda_repository.ETAPA_FINAL, busqueda_repository.RESULTADOS_FINALES[0])
    res = human_capital_service.preselect_candidates(bid, [pid])
    assert [x["profile_id"] for x in res["added"]] == [pid] and len(_apps(bid)) == 2


def test_no_large_selection_cap_from_download():
    c, bid = _client(), _busqueda()
    ids = [_profile(f"C{i}") for i in range(30)]
    r = _preselect(c, bid, ids)
    assert r.status_code == 200 and len(_apps(bid)) == 30 and 'data-preselect-added="30"' in r.text


# ── estados de la búsqueda ────────────────────────────────────────────────

@pytest.mark.parametrize("estado", ["cerrada", "pendiente"])
def test_busqueda_that_does_not_accept_candidates_is_rejected_without_changes(estado):
    c, pid, bid = _client(), _profile("Ana"), _busqueda()
    if estado == "cerrada":
        human_capital_service.close_busqueda(bid)
    else:
        busqueda_repository._mutate(bid, lambda d: d.__setitem__("solicitud", {"estado": busqueda_repository.SOLICITUD_ENVIADA}))
    r = _preselect(c, bid, [pid])
    assert r.status_code == 200 and "data-preselect-error" in r.text and "no admite nuevos candidatos" in r.text
    assert _apps(bid) == []


def test_unknown_busqueda_reports_error():
    r = _preselect(_client(), "no-existe", [_profile("Ana")])
    assert r.status_code == 200 and "La búsqueda elegida ya no existe." in r.text


# ── permisos ───────────────────────────────────────────────────────────────

def test_requires_cchh_authorization_and_same_origin():
    pid, bid = _profile("Ana"), _busqueda()
    assert _client("otro@danwor.com").post(f"/cchh/candidatos/preseleccionar/{bid}", data={"profile_ids": [pid]}, headers=_ORIGIN).status_code in (302, 303, 403)
    assert _client().post(f"/cchh/candidatos/preseleccionar/{bid}", data={"profile_ids": [pid]}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert _client().post("/cchh/candidatos/preseleccionar", data={"profile_ids": [pid]}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert TestClient(app, follow_redirects=False).post(f"/cchh/candidatos/preseleccionar/{bid}", data={"profile_ids": [pid]}, headers=_ORIGIN).status_code in (302, 303, 401)
    assert _apps(bid) == []


# ── UI + no regresión del flujo original ──────────────────────────────────

def test_ui_entry_points_present():
    c, pid = _client(), _profile("Ana")
    edit = c.get(f"/cchh/candidatos/{pid}/editar").text
    assert "data-hc-preselect-single" in edit and 'id="hc-preselect-dialog"' in edit
    assert edit.index("data-hc-preselect-single") < edit.index("Dar de baja")
    listing = c.get("/cchh/candidatos").text
    assert "data-hc-preselect-open" in listing and 'id="hc-preselect-dialog"' in listing


def test_original_add_from_busqueda_still_works_and_detail_keeps_picker_search():
    c, pid, bid = _client(), _profile("Ana"), _busqueda()
    r = c.post(f"/cchh/busquedas/{bid}/candidatos", data={"profile_id": pid}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and len(_apps(bid)) == 1
    c.post(f"/cchh/busquedas/{bid}/candidatos", data={"profile_id": pid}, headers={"HX-Request": "true"})
    assert len(_apps(bid)) == 1
    detail = c.get(f"/cchh/busquedas/{_busqueda('Otra')}").text
    assert "__hcPickerWired" in detail and "data-picker-q" in detail
