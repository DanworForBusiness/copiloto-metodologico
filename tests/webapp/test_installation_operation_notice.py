"""
test_installation_operation_notice.py — la ejecución de una instalación aparece en el aviso global de operaciones (como Assessment y Catálogo).

Contrato: el Hub solo SIGUE la ejecución del servicio (lee la vista; no ejecuta, reanuda ni detiene); una sola operación por instalación en curso;
cierra con el resultado real (completada, en pausa o con atención), nunca con uno inventado; acotada al usuario; «Ver ejecución» y el resultado
llevan a la página propia de la instalación. Sin servicio real (la vista se sustituye).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from webapp import main
from webapp.services import auth_service
from webapp.services import installation_operations as iops
from webapp.services import operation_registry as reg

PAGE = "/catalog/flow/installation/page?flow=f1&pack=datasphere_core&iid=ins_abc"
KW = dict(client="Kensing", model="AM_X", space="SP_DESTINO", pack="datasphere_core", page_url=PAGE, start_thread=False)


@pytest.fixture(autouse=True)
def clean():
    reg._OPERATIONS.clear()
    iops._TRACKED.clear()
    yield
    reg._OPERATIONS.clear()
    iops._TRACKED.clear()


def _client(email):
    c = TestClient(main.app)
    c.cookies.set(auth_service.COOKIE_NAME, auth_service.create_session({"email": email, "name": "T", "first_name": "T", "family_name": "U"}))
    return c


def _views(*items):
    seq = list(items)

    def read(iid):
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return None, item
    return read


RUNNING = lambda done, total: {"installation_id": "ins_abc", "operation": {"kind": "EXECUTE", "progress": {"done": done, "total": total}}}  # noqa: E731


def test_track_is_idempotent_per_installation():
    a = iops.track("owner@danwor.com", "ins_abc", **KW)
    assert a and iops.track("owner@danwor.com", "ins_abc", **KW) == a
    ops = reg.list_operations("owner@danwor.com")
    assert len(ops) == 1 and ops[0]["state"] == "RUNNING" and ops[0]["meta"]["kind"] == "installation"
    assert reg.list_operations("otro@danwor.com") == []


@pytest.mark.parametrize("life,state", [("completed", "SUCCESS"), ("paused", "PAUSED"), ("attention", "FAILED")])
def test_watch_closes_with_the_service_outcome(monkeypatch, life, state):
    from webapp.services import installation_flow as flow
    run_id = iops.track("owner@danwor.com", "ins_abc", **KW)
    final = {"installation_id": "ins_abc", "operation": None, "executions": [{"outcome": "X"}]}
    monkeypatch.setattr(flow, "lifecycle", lambda client, v: life)
    iops._watch(run_id, "ins_abc", PAGE, read=_views(RUNNING(1, 4), RuntimeError("corte"), RUNNING(3, 4), final), sleep=lambda s: None)
    op = reg.list_operations("owner@danwor.com")[0]
    assert op["state"] == state and op["result_url"] == PAGE
    lines = reg.operation_detail(run_id, "owner@danwor.com")["log_lines"]
    assert "Operaciones aplicadas: 1 de 4" in lines and "Operaciones aplicadas: 3 de 4" in lines
    assert "ins_abc" not in iops._TRACKED                                       # terminada: una nueva ejecución se vuelve a registrar


def test_unreadable_view_never_invents_a_result(monkeypatch):
    monkeypatch.setattr(iops, "MAX_READ_FAILURES", 3)
    run_id = iops.track("owner@danwor.com", "ins_abc", **KW)
    iops._watch(run_id, "ins_abc", PAGE, read=_views(*[RuntimeError("x")] * 3), sleep=lambda s: None)
    op = reg.list_operations("owner@danwor.com")[0]
    assert op["state"] == "UNKNOWN" and op["result_url"] == PAGE


def test_global_notice_lists_it_with_its_own_page():
    iops.track("owner@danwor.com", "ins_abc", **KW)
    body = _client("owner@danwor.com").get("/copilot/operations").json()["operations"]
    assert len(body) == 1
    op = body[0]
    assert op["kind"] == "installation" and op["kind_label"] == "Instalación" and op["client"] == "Kensing" and op["root_object"] == "AM_X"
    assert op["log_url"] == PAGE and op["state"] == "RUNNING"
    assert _client("otro@danwor.com").get("/copilot/operations").json()["operations"] == []


def test_follow_url_is_only_an_internal_installation_page():
    from webapp.routers import copilot_operations as co
    assert co._follow_url({"kind": "installation", "follow_url": "https://evil.example/x"}) == ""
    assert co._follow_url({"kind": "assessment", "follow_url": PAGE}) == ""
    assert co._follow_url({"kind": "installation", "follow_url": PAGE}) == PAGE
