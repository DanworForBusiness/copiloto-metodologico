"""AS-IS dashboard gates: real Hub auth boundary, fake Odoo, isolated SQLite."""
import json
import hashlib
import logging
from pathlib import Path
import pytest
from jose import jwt
from fastapi.testclient import TestClient
from fastapi.routing import APIRoute
from webapp.main import app
from webapp.services import auth_service
from webapp.odoo_dashboard import database, crm
from webapp.odoo_dashboard.app import PREFIX, create_app
from webapp.odoo_dashboard.odoo_client import OdooClient

ENDPOINTS = [(next(iter(sorted(r.methods - {"HEAD", "OPTIONS"}))), PREFIX+r.path)
             for r in create_app().routes if isinstance(r,APIRoute)]
USERS = ("odoo-review-a@example.test", "odoo-review-b@example.test")

@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(database,"DB_PATH",tmp_path/"state"/"dashboard.sqlite3")
    monkeypatch.setattr(database,"_initialized",None)
    monkeypatch.setattr(auth_service,"ALLOWED_USERS","ALL")
    monkeypatch.setattr(auth_service,"COMMERCIAL_ALLOWED_USERS",",".join(USERS))

def session(email=USERS[0]):
    return auth_service.create_session({"email":email,"name":"Persona sintética","first_name":"Persona","family_name":"Sintética"})

def client(email=USERS[0]):
    c=TestClient(app);c.cookies.set(auth_service.COOKIE_NAME,session(email));return c

@pytest.mark.parametrize("method,path",ENDPOINTS)
@pytest.mark.parametrize("identity",["anonymous","expired","unlisted"])
def test_every_route_is_protected_before_work(method,path,identity,monkeypatch):
    def forbidden(*args,**kwargs):raise AssertionError("Odoo must not be reached")
    monkeypatch.setattr(crm.odoo,"_call",forbidden)
    c=TestClient(app)
    if identity=="expired":
        c.cookies.set(auth_service.COOKIE_NAME,jwt.encode({"sub":USERS[0],"exp":1},auth_service.SESSION_SECRET,algorithm="HS256"))
    if identity=="unlisted":c.cookies.set(auth_service.COOKIE_NAME,session("not-commercial@example.test"))
    r=c.request(method,path,headers={"Origin":"http://testserver"},follow_redirects=False)
    assert r.status_code==(403 if identity=="unlisted" else 303 if path==PREFIX+"/" else 401)

@pytest.mark.parametrize("path",["/static/index.html","/static/js/auth.js","/static/js/dashboard.js","/static/danwor-logo.png","/static/referencia.html"])
def test_assets_are_not_a_public_bypass(path):
    assert TestClient(app).get(PREFIX+path).status_code==401
    assert client("not-commercial@example.test").get(PREFIX+path).status_code==403
    r=client().get(PREFIX+path);assert r.status_code==200
    assert r.headers["cache-control"]=="no-store"

@pytest.mark.parametrize("path",["/api/auth/login","/api/auth/register","/api/auth/users","/api/auth/reset-password","/api/config","/api/state/users","/login","/openapi.json","/docs","/static/login.html","/static/reset-password.html"])
def test_legacy_auth_admin_and_configuration_do_not_exist(path):
    c=client()
    assert c.get(PREFIX+path).status_code==404
    assert c.post(PREFIX+path,headers={"Origin":"http://testserver"}).status_code in {404,405}

def test_hub_shell_navigation_and_original_document():
    c=client();r=c.get(PREFIX+"/")
    assert r.status_code==200 and "Tablero Odoo" in r.text
    assert PREFIX+"/dashboard/" in r.text
    assert PREFIX+"/" in c.get("/comercial").text
    r=c.get(PREFIX+"/dashboard/");assert r.status_code==200
    assert "cdn.tailwindcss.com" in r.text and "chart.js@4.4.0" in r.text
    assert "openConfig()" not in r.text and "admin-users-panel" not in r.text
    assert "config-key" not in r.text
    assert "Set-Cookie" not in r.headers  # no second session/login
    assert "/static/commercial.js" in c.get("/comercial").text

@pytest.mark.parametrize("headers",[{}, {"Origin":"https://other.example"},{"Origin":"http://testserver:9090"},{"Referer":"https://other.example/page"}])
def test_all_mutations_require_same_origin(headers):
    c=client()
    for route in create_app().routes:
        if isinstance(route,APIRoute) and "POST" in route.methods:
            assert c.post(PREFIX+route.path,json={},headers=headers).status_code==403

def test_sqlite_original_state_operations_and_user_isolation():
    a,b=client(),client(USERS[1]);headers={"Origin":"http://testserver"}
    aid=a.get(PREFIX+"/api/state/me").json()["id"];bid=b.get(PREFIX+"/api/state/me").json()["id"]
    assert aid!=bid and aid<2**53
    assert a.post(PREFIX+"/api/state/layout",json={"card_order":["pipeline","summary"]},headers=headers).status_code==200
    assert a.get(PREFIX+"/api/state/layout").json()=={"card_order":["pipeline","summary"]}
    assert b.get(PREFIX+"/api/state/layout").json()=={"card_order":[]}
    assert a.post(PREFIX+"/api/state/client-pending/add",json={"task_key":"crm:synthetic"},headers=headers).status_code==200
    assert a.get(PREFIX+"/api/state/client-pending").json()==["crm:synthetic"]
    assert b.get(PREFIX+"/api/state/client-pending").json()==[]
    assert a.post(PREFIX+"/api/state/task-order",json={"order":["crm:synthetic"]},headers=headers).status_code==200
    assert a.post(PREFIX+"/api/state/feedback",json={"tab":"pipeline","vote":"up"},headers=headers).status_code==200
    assert a.post(PREFIX+"/api/state/feedback",json={"tab":"pipeline","vote":"invalid"},headers=headers).status_code==400
    assert a.post(PREFIX+"/api/state/objectives",json={"nn":40,"bi":20},headers=headers).status_code==200
    assert b.get(PREFIX+"/api/state/objectives").json()=={"nn":40,"bi":20} # original shared objectives
    assert a.post(PREFIX+"/api/crm/license-profiles/archive",json={"partner_id":123,"archived":True},headers=headers).status_code==200
    with database.get_conn() as conn:
        assert conn.execute("SELECT user_id FROM tab_feedback").fetchone()[0]==aid
        assert conn.execute("SELECT user_id FROM task_order").fetchone()[0]==aid
        assert conn.execute("SELECT COUNT(*) FROM license_profile_archived").fetchone()[0]==1
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name='users'").fetchone()
    assert a.post(PREFIX+"/api/state/client-pending/remove",json={"task_key":"crm:synthetic"},headers=headers).status_code==200
    assert a.post(PREFIX+"/api/state/client-pending/clear",headers=headers).status_code==200

def test_identity_stays_stable_when_ephemeral_sqlite_is_lost():
    c=client();uid=c.get(PREFIX+"/api/state/me").json()["id"]
    database.DB_PATH.unlink()
    restarted=TestClient(create_app())
    restarted.cookies.set(auth_service.COOKIE_NAME,session())
    assert restarted.get("/api/state/me").json()["id"]==uid
    assert restarted.get("/api/state/layout").json()=={"card_order":[]}

def test_identity_collision_fails_closed_without_assigning_other_state():
    c=client();uid=c.get(PREFIX+"/api/state/me").json()["id"]
    with database.get_conn() as conn:
        conn.execute("UPDATE hub_identities SET subject=? WHERE id=?",("other@example.test",uid))
    assert c.get(PREFIX+"/api/state/layout").status_code==503

def test_original_transport_rpc_and_encoding_with_synthetic_responses(monkeypatch):
    from webapp.odoo_dashboard import odoo_client
    for k,v in {"ODOO_URL":"https://odoo.example.test","ODOO_DB":"synthetic","ODOO_USERNAME":"reader@example.test","ODOO_API_KEY":"synthetic-key"}.items():monkeypatch.setenv(k,v)
    calls=[]
    def post(url,**kwargs):
        calls.append((url,kwargs));result=7 if kwargs["json"]["params"]["service"]=="common" else []
        return type("Response",(),{"raise_for_status":lambda s:None,"content":json.dumps({"result":result}).encode()})()
    monkeypatch.setattr(odoo_client.requests,"post",post)
    o=OdooClient();assert o.search_read("crm.lead",[["active","=",True]],fields=["id"],limit=3)==[]
    assert calls[0][0]=="https://odoo.example.test/jsonrpc"
    assert calls[0][1]["json"]["params"]["args"]==["synthetic","reader@example.test","synthetic-key",{}]
    assert calls[1][1]["json"]["params"]["args"]==["synthetic",7,"synthetic-key","crm.lead","search_read",[[["active","=",True]]],{"fields":["id"],"limit":3}]
    assert all(c[1]["timeout"]==30 for c in calls)
    assert odoo_client._fix_encoding("ComisiÃ³n")=="Comisión"

def test_provider_error_does_not_expose_secret_in_response_or_logs(monkeypatch,caplog):
    from webapp.odoo_dashboard import odoo_client
    secret="synthetic-do-not-disclose"
    def post(*a,**k):raise RuntimeError(secret)
    monkeypatch.setattr(odoo_client.requests,"post",post)
    caplog.set_level(logging.WARNING)
    r=client().get(PREFIX+"/api/crm/tags")
    assert r.status_code==502 and secret not in r.text and secret not in caplog.text

def test_frontend_auth_is_cookie_only_and_preferences_are_namespaced():
    root=Path(__file__).resolve().parents[2]/"webapp/odoo_dashboard/frontend/js"
    auth=(root/"auth.js").read_text(encoding="utf-8");js=(root/"dashboard.js").read_text(encoding="utf-8")
    assert "auth_token" not in auth+js and "Bearer" not in auth+js
    assert "dashboardStorage.getItem" in js and '"dw.tablero-odoo:"' in auth
    assert "/api/config" not in js and "/api/auth/" not in js

def test_preserved_commercial_calculations_match_original_ast():
    import ast
    root=Path(__file__).resolve().parents[2]/"webapp/odoo_dashboard"
    provenance=json.loads((root/"PROVENANCE.json").read_text(encoding="utf-8"))
    class Business(ast.NodeTransformer):
        def visit_Import(self,n):return None
        def visit_ImportFrom(self,n):return None
        def visit_FunctionDef(self,n):return None if n.name=="safe_fetch" else self.generic_visit(n)
    tree=Business().visit(ast.parse((root/"crm.py").read_text(encoding="utf-8")))
    assert hashlib.sha256(ast.dump(tree,include_attributes=False).encode()).hexdigest()==provenance["commercial_logic_ast_sha256"]
