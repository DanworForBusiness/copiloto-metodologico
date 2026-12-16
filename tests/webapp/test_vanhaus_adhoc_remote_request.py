"""Request AD_HOC REMOTE (``vanhaus_request``) y endurecimiento del cliente: homologación focalizada con transporte SIMULADO y evidencia sintética.

Conserva, sobre el camino REMOTE, las verificaciones de integridad del request que nacieron con la comparación SHADOW AD_HOC (API-3.1, retirada en CIS-01):
bytes EXACTOS y rutas relativas del grupo, contexto real del camino AD_HOC, proyección mínima de fichas (API-D07), límites ANUNCIADOS por el servicio
(rechazo local sin conexión) y ausencia de secretos, cuerpos y perfiles en logs, registros y resultados.
"""
from __future__ import annotations

import base64
import json
import logging

import httpx
import pytest

import config
from tests.webapp.vanhaus_fixtures import (CONN_EXTRA, SECRET, VH_SECRET, _ok, _persisted, _remote_operation, _transport, _vals, caps_doc, transport_for,  # noqa: F401
                                           fake_export, remote_env)
from tools.catalog.modeling_assessment import connection_catalog as CC
from webapp.services import assessment_service as asvc
from webapp.services import datasphere_assessment_service as svc
from webapp.services import vanhaus_client as vh
from webapp.services import vanhaus_request as VR


def test_remote_request_preserves_bytes_context_and_workspace(monkeypatch, remote_env):
    captured = {}

    def handler(request):
        captured["body"] = request.content
        captured["auth"] = request.headers.get("authorization")
        captured["url"] = str(request.url)
        req = json.loads(request.content)                    # el pool del workspace sigue vivo durante la llamada: bytes EXACTOS en el cuerpo
        work = next(svc._dirs()[0].iterdir())
        for f in req["pool"]["files"]:
            raw = base64.b64decode(f["content_b64"])
            if "/Conexiones/" in f["path"]:
                assert raw == VR.project_connection_file((work / "pool" / f["path"]).read_bytes())
                assert b"SYNTH-HOST" not in raw and b"technicalUser" not in raw
            else:
                assert raw == (work / "pool" / f["path"]).read_bytes()
        return _ok(_remote_operation(request.content))
    seen = _transport(monkeypatch, handler)
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS" and len(seen) == 1 and remote_env["exports"] == 1
    assert not seen.caps                                                                       # sin consulta de capacidades (no admiten la API Key)
    assert captured["url"] == "https://engine.vanhaus.co/api/v1/assessment" and captured["auth"] == f"Bearer {VH_SECRET}"
    assert [e[0] for e in seen.governed] == ["authorized", "consumed", "status", "result"]    # modalidad GOBERNADA: un éxito, un consumo
    req = json.loads(captured["body"])
    assert seen[0].headers.get("content-encoding") == "gzip"                               # gzip fijo de la modalidad gobernada
    assert (req["contract"], req["mode"], req["path"]) == ("assessment-request/v1", "BASELINE_PARITY", "AD_HOC")
    assert req["ruleset"] == asvc.active_ruleset() and "ratified_contracts" not in req
    pool = req["pool"]
    assert (pool["client"], pool["domain"], pool["root_object"], pool["generic_root"], pool["root_type"]) == ("Acme", "General", "4AM_ACME", True, "analytic-model")
    assert "governed_names" not in pool and "connection_spaces" not in pool and set(pool["evidence_scope"]) == {"requested_features", "effective_features"}
    assert all(not f["path"].startswith("/") and ".." not in f["path"] for f in pool["files"])
    assert _persisted(out)["execution_provenance"]["executor"] == "VANHAUS_REMOTE"
    assert list(svc._dirs()[0].iterdir()) == []                                               # limpieza del workspace intacta


@pytest.mark.parametrize("limits,reason", [({"max_files": 1}, "TOO_MANY_FILES"), ({"max_file_bytes": 10}, "FILE_TOO_LARGE"),
                                           ({"max_decoded_bytes": 100, "max_wire_bytes": 100}, "BODY_TOO_LARGE_ESTIMATED")])
def test_plan_limits_still_reject_locally_without_sending(monkeypatch, remote_env, limits, reason):
    # Las validaciones locales siguen vigentes para un plan CON límites; el plan gobernado no los trae (no se anuncian a la API Key).
    plan = vh.TransportPlan(**{"encoding": "gzip", "max_wire_bytes": None, "max_decoded_bytes": None, "capability": "TEST", **limits})
    monkeypatch.setattr(vh.VanHausClient, "transport_plan", lambda self: plan)
    seen = _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    out = svc.run(_vals(), SECRET)
    assert out.state == "FAILED" and out.error_code == f"REMOTE_LIMIT_EXCEEDED:{reason}" and seen == [] and not out.result_id


def test_serialized_body_limit_is_checked_after_building(monkeypatch, tmp_path):
    work = tmp_path / "p"
    for rel, data in {"Acme/views/1VR.json": b"{}", "Acme/analytic-models/4AM.json": b"{}"}.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_bytes(data)
    monkeypatch.setattr(VR, "pool_files", lambda pool, c: ([work / "Acme/views/1VR.json", work / "Acme/analytic-models/4AM.json"], []))
    with pytest.raises(VR.RequestLimit) as e:
        VR.build_request(work, "Acme", root_object="4AM", root_type=None, evidence_scope={"requested_features": ["x" * 300]}, ruleset="judgment-rules/v4",
                         max_body_bytes=200)
    assert e.value.reason == "BODY_TOO_LARGE"
    body, sizes = VR.build_request(work, "Acme", root_object="4AM", root_type=None, evidence_scope={"requested_features": ["x" * 300]},
                                   ruleset="judgment-rules/v4")                                  # sin límite anunciado: el consumidor no inventa uno
    assert sizes["body_bytes"] == len(body) > 200


def test_no_secrets_bodies_or_profiles_in_logs_records_or_results(monkeypatch, remote_env, caplog):
    caplog.set_level(logging.DEBUG)
    _transport(monkeypatch, lambda r: _ok(_remote_operation(r.content)))
    out = svc.run(_vals(), SECRET)
    assert out.state == "SUCCESS"
    text = caplog.text + json.dumps(_persisted(out), default=str) + " ".join(out.trace)
    ledger = vh.GovernedLedger.for_config().root
    text += "".join(p.read_text(encoding="utf-8") for p in ledger.rglob("*.json")) if ledger.exists() else ""
    for forbidden in (SECRET, VH_SECRET, VH_SECRET[4:], "content_b64", "SYNTH-HOST", "authorization", "Bearer"):
        assert forbidden not in text, forbidden
    assert VH_SECRET not in repr(vh.settings_from_config()[0])


# ─────────────────────────── cliente HTTP ───────────────────────────
def test_client_settings_and_transport_hardening(monkeypatch):
    for url in ("https://engine.vanhaus.co", "https://engine.vanhaus.co/"):
        monkeypatch.setattr(config, "VANHAUS_API_BASE_URL", url)
        monkeypatch.setattr(config, "VANHAUS_API_KEY", VH_SECRET)
        s, why = vh.settings_from_config()
        assert why is None and s.base_url == "https://engine.vanhaus.co" and VH_SECRET not in repr(s)
    for not_a_key in ("id:secret", "vhn_" + "x" * 30, "vhk_short", "vhk_" + "x" * 30 + " y"):          # ni Basic, ni grant nativo, ni forma inválida
        monkeypatch.setattr(config, "VANHAUS_API_KEY", not_a_key)
        assert vh.settings_from_config() == (None, "CREDENTIALS_NOT_REPRESENTABLE")
    kwargs = {}
    real = httpx.Client

    def spy(**kw):
        kwargs.update(kw)
        return real(**kw)
    monkeypatch.setattr(vh.httpx, "Client", spy)
    bad = lambda r: httpx.Response(200, json={"contract": "assessment-response/v1", "operation": None})
    mock, _seen = transport_for(bad)
    monkeypatch.setattr(vh, "_sleep", lambda s: None)
    c = vh.VanHausClient(vh.Settings("https://engine.vanhaus.co", VH_SECRET), transport=mock)
    with pytest.raises(vh.VanHausError) as e:
        c.assess(b"{}")                                                                       # operation ausente: respuesta inválida
    assert e.value.code == vh.RESPONSE_INVALID
    assert kwargs["verify"] is True and kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
    t = kwargs["timeout"]
    assert (t.connect, t.read, t.write) == (5.0, 120.0, 30.0)


# ─────────────────────────── API-D07 ───────────────────────────
def test_connection_projection_preserves_the_only_assessment_consumer(tmp_path):
    full, proj = tmp_path / "full", tmp_path / "proj"
    for base in (full, proj):
        (base / "C" / "Conexiones").mkdir(parents=True)
    files = {
        "conn_space_SP.json": json.dumps([{"name": "A", "typeId": "SAPSF", **CONN_EXTRA}, {"name": "B", "typeId": "ODATA", "x": [1]}, 3, None]).encode(),
        "conn_space_SP_A.json": json.dumps({"name": "A", "typeId": "SAPSF", **CONN_EXTRA}).encode(),
        "conn_space_SP_DUP.json": json.dumps({"name": "B", "typeId": "OTRO"}).encode(),
        "conn_space_SP_BROKEN.json": b"{no json", "conn_space_SP_SCALAR.json": b'"x"', "conn_space_OTRO.json": json.dumps([{"name": "Z", "typeId": "T"}]).encode(),
    }
    for n, raw in files.items():
        (full / "C" / "Conexiones" / n).write_bytes(raw)
        (proj / "C" / "Conexiones" / n).write_bytes(VR.project_connection_file(raw))
    for spaces in (None, ["SP"], ["OTRO"], ["NADA"]):
        assert CC.connection_types(full, "C", spaces) == CC.connection_types(proj, "C", spaces)
    assert CC.spaces_of(full, "C") == CC.spaces_of(proj, "C") == ["OTRO", "SP"]
    assert CC.connection_types(full, "C") == {"A": "SAPSF", "Z": "T"}                           # B divergente: abstención en ambos
    for n in files:
        assert b"SYNTH-HOST" not in (proj / "C" / "Conexiones" / n).read_bytes()
