"""Un resultado de VanHaus que ya no puede recuperarse DETIENE la operación (Assessment y Catalog): ninguna segunda ejecución sale sola. Solo una persona,
con confirmación, habilita otra. Servicio simulado detrás del cliente REAL; el consumo se cuenta en el emulador gobernado."""
from __future__ import annotations

import httpx
import pytest

import test_catalog_projection as TP
from tests.webapp.test_assessment_service import ACME, entry
from tests.webapp.test_vanhaus_catalog_remote import CLIENT, Engine, _oracle, remote  # noqa: F401
from tests.webapp.vanhaus_fixtures import _service_error, _transport
from tests.webapp.vanhaus_governed_fixtures import _cfg, _ok, _remote_operation, env  # noqa: F401
from webapp.services import assessment_service as asvc
from webapp.services import catalog_remote as CR
from webapp.services import vanhaus_client as vh


class Expiring:
    """Pierde la primera lectura del resultado YA consumido y, desde ahí, lo da por vencido (o la ejecución por desconocida)."""

    def __init__(self, response):
        self.response, self.lost, self.off = response, False, False

    def __call__(self, kind, request):
        if self.off or kind != "result":
            return None
        if not self.lost:
            self.lost = True
            raise httpx.ReadTimeout("lectura perdida", request=request)
        return self.response


def _ledger():
    return vh.GovernedLedger.for_config()


EXPIRED = [(410, "RESULT_GONE"), (404, "EXECUTION_UNKNOWN")]


@pytest.mark.parametrize("status,code", EXPIRED)
def test_an_expired_catalog_result_never_triggers_a_second_execution(remote, monkeypatch, tmp_path, status, code):  # noqa: F811
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(TP._response(_oracle(tmp_path, pool), CLIENT))
    gone = Expiring(_service_error(status, code))
    seen = _transport(monkeypatch, engine.handler, governed=gone)
    out = tmp_path / "catalog"
    with pytest.raises(CR.CatalogRemoteError):
        CR.regenerate(pool, out)
    for _ in range(3):                                                          # reintentos del usuario: siempre detenido
        with pytest.raises(CR.CatalogRemoteError) as e:
            CR.regenerate(pool, out)
        assert e.value.code == f"RESULT_UNAVAILABLE:{code}" and "puede consumir otro crédito" in str(e.value)
    TP._w(pool / CLIENT / "views" / "1VR_VENTAS.txt", b"SELECT 1")               # cambiar el contenido tampoco lo esquiva
    with pytest.raises(CR.CatalogRemoteError) as e:
        CR.regenerate(pool, out)
    assert e.value.code.startswith("RESULT_UNAVAILABLE")
    assert len(engine.calls) == 1 and len(seen.events("consumed")) == 1 and not list(out.rglob("*.md"))
    [held] = _ledger().held()
    assert held["kind"] == "blocked" and held["label"] == CLIENT and "idempotency_key" not in held
    gone.off = True                                                             # decisión consciente: recién ahora hay otra ejecución
    assert _ledger().discard(held["id"])
    CR.regenerate(pool, out)
    assert len(seen.events("consumed")) == 2


@pytest.mark.parametrize("status,code", EXPIRED)
def test_an_expired_assessment_result_never_triggers_a_second_execution(env, monkeypatch, status, code):  # noqa: F811
    e = entry("Acme", ACME)
    _cfg(monkeypatch, remote=False)
    previous = asvc._load_envelope("Acme", asvc.generate(e).terminal_am)
    _cfg(monkeypatch, remote=True)
    gone = Expiring(_service_error(status, code))
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)), governed=gone)
    asvc.generate(e, force=True)
    for _ in range(3):
        st = asvc.generate(e, force=True)
        assert st.error_code == f"REMOTE_RESULT_UNAVAILABLE:{code}" and "puede consumir otro crédito" in st.reason
    assert len(seen) == 1 and len(seen.events("consumed")) == 1 and asvc._load_envelope("Acme", st.terminal_am) == previous
    [held] = _ledger().held()
    assert held["kind"] == "blocked" and held["label"] == f"Acme · {st.terminal_am}"
    gone.off = True
    assert _ledger().discard(held["id"])
    st = asvc.generate(e, force=True)
    assert st.state == asvc.CURRENT and len(seen.events("consumed")) == 2 and _ledger().held() == []


def test_a_restart_before_saving_the_assessment_applies_the_consumed_result(env, monkeypatch):  # noqa: F811
    """El proceso se corta entre el consumo y la escritura del Assessment: el intento siguiente lo aplica sin pedir ni consumir."""
    e = entry("Acme", ACME)
    _cfg(monkeypatch, remote=True)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    real = asvc._store_envelope

    def cut(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(asvc, "_store_envelope", cut)
    with pytest.raises(KeyboardInterrupt):
        asvc.generate(e)
    assert [h["kind"] for h in _ledger().held()] == ["stored"]
    monkeypatch.setattr(asvc, "_store_envelope", real)
    seen.executions.clear()                                                     # y en VanHaus ya venció
    assert asvc.generate(e).state == asvc.CURRENT
    assert len(seen) == 1 and len(seen.events("consumed")) == 1 and _ledger().held() == []


@pytest.mark.parametrize("damage", ["pending", "results"])
def test_a_damaged_record_stops_instead_of_requesting_again(remote, monkeypatch, tmp_path, damage):  # noqa: F811
    pool = TP._two_cubes(tmp_path / "pool")
    engine = Engine(TP._response(_oracle(tmp_path, pool), CLIENT))
    seen = _transport(monkeypatch, engine.handler, governed=Expiring(None) if damage == "pending" else None)
    out = tmp_path / "catalog"
    if damage == "pending":
        with pytest.raises(CR.CatalogRemoteError):
            CR.regenerate(pool, out)
    else:
        CR.regenerate(pool, out)                                                # consumido y aplicado, sin confirmar todavía
        next(out.rglob("vistas/*.md")).unlink()
    [record] = (_ledger().root.parent / damage).glob("*.json")
    record.write_text("{", encoding="utf-8")
    for _ in range(2):
        with pytest.raises(CR.CatalogRemoteError) as e:
            CR.regenerate(pool, out)
        assert e.value.code.startswith("RESULT_UNAVAILABLE:")
    assert len(seen.events("consumed")) == 1


def test_only_the_owner_enables_a_new_execution_and_only_with_confirmation(monkeypatch):
    from tests.test_catalog_apis_only_sync import _client
    from webapp import access
    from webapp.services import auth_service
    monkeypatch.setattr(access, "APP_OWNER", "owner@danwor.com", raising=False)
    monkeypatch.setattr(auth_service, "ALLOWED_USERS", "ALL", raising=False)
    ledger = _ledger()
    entry_ = ledger.open("catalog", "a" * 64, client_ref="b" * 32, label="Sintético")
    ledger.attempt(entry_)
    ledger.block(entry_, "RESULT_GONE")
    form = {"scope": "vanhaus_executions", "step": "release", "plan": "catalog_" + "a" * 64, "confirm": "nueva-ejecucion"}
    assert _client("otro@danwor.com").post("/admin/catalog/generate", data=form).status_code in (403, 404)
    owner = _client("owner@danwor.com")
    page = owner.post("/admin/catalog/generate", data={"scope": "vanhaus_executions"}).text
    assert "Sintético" in page and "puede consumir otro crédito" in page and entry_["idempotency_key"] not in page
    owner.post("/admin/catalog/generate", data={**form, "confirm": ""})
    assert len(ledger.held()) == 1
    assert "habilitada" in owner.post("/admin/catalog/generate", data=form).text and ledger.held() == []
