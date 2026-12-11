"""AS-IS dashboard subapplication: one Hub process, one authorization boundary."""
import asyncio
import functools
from pathlib import Path
import anyio
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from core.content_registry import DEFAULT_PACK
from webapp import commercial_access, same_origin_guard, workspaces
from webapp.services import auth_service
from webapp.templating import templates
from . import crm, state

PREFIX = "/comercial/tablero-odoo"
FRONTEND = Path(__file__).parent / "frontend"
# The original CRM async functions actually perform blocking requests calls.
# Run that unchanged legacy code serially off the Hub event loop. Its cache/
# mutable client keep the original sequential semantics; no second server.
_legacy_capacity = anyio.CapacityLimiter(1)

def _legacy_endpoint(endpoint):
    @functools.wraps(endpoint)
    async def invoke(*args, **kwargs):
        return await anyio.to_thread.run_sync(
            lambda: asyncio.run(endpoint(*args, **kwargs)), limiter=_legacy_capacity)
    return invoke

class HubCommercialBoundary(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        user = auth_service.session_user(request)
        if not user:
            if request.url.path.rstrip("/") == PREFIX:
                return workspaces.platform_login_redirect(request, next_path=PREFIX + "/")
            return JSONResponse({"detail": "Sin sesión"}, status_code=401, headers={"Cache-Control":"no-store"})
        if not commercial_access.is_commercial_authorized(request):
            return JSONResponse({"detail": "No autorizado para Comercial"}, status_code=403, headers={"Cache-Control":"no-store"})
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not same_origin_guard.is_same_origin_write(request):
            return JSONResponse({"detail": "Origen no permitido"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

def create_app():
    app = FastAPI(title="Tablero ODOO", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(HubCommercialBoundary)
    for route in crm.router.routes:
        app.add_api_route("/api/crm" + route.path, _legacy_endpoint(route.endpoint),
                          methods=route.methods, response_model=route.response_model,
                          status_code=route.status_code, include_in_schema=False)
    app.include_router(state.router, prefix="/api/state")

    @app.get("/", include_in_schema=False)
    def page(request: Request):
        user = auth_service.session_user(request)
        return templates.TemplateResponse(request=request, name="commercial/odoo_dashboard.html", context={
            "current_workspace": workspaces.COMMERCIAL,
            "available_workspaces": workspaces.available_workspaces(user),
            "pack": DEFAULT_PACK, "user": user, "active_page": "tablero-odoo",
        })

    @app.get("/dashboard/", include_in_schema=False)
    def dashboard():
        return FileResponse(FRONTEND / "index.html")

    @app.get("/api/health", include_in_schema=False)
    async def health():
        def check():
            try:
                crm.odoo.uid
                return {"status":"ok"}
            except Exception:
                return {"status":"error", "detail":"No se pudo conectar con Odoo."}
        return await anyio.to_thread.run_sync(check, limiter=_legacy_capacity)

    app.mount("/static", StaticFiles(directory=FRONTEND), name="dashboard_assets")
    return app
