"""Hub alone authenticates/authorizes. This mapping only owns dashboard state."""
import hashlib
import sqlite3
from fastapi import HTTPException, Request
from webapp import commercial_access
from webapp.services import auth_service
from .database import get_conn

def get_current_user(request: Request):
    user = auth_service.session_user(request)
    if not user:
        raise HTTPException(401, "Sin sesión")
    if not commercial_access.is_commercial_authorized(request):
        raise HTTPException(403, "No autorizado para Comercial")
    subject = str(user.get("sub") or "").strip().lower()
    if not subject:
        raise HTTPException(401, "Sin identidad de sesión")
    # 52 bits: deterministic across DB resets AND exact in JS/SQLite. Unique
    # constraint detects collisions; never allocate another user's preferences.
    uid = int(hashlib.sha256(("danwor:tablero-odoo:v1\0" + subject).encode()).hexdigest()[:13], 16)
    try:
        with get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO hub_identities(subject,id) VALUES (?,?)", (subject,uid))
            row = conn.execute("SELECT subject,id FROM hub_identities WHERE subject=?", (subject,)).fetchone()
            if not row or row["id"] != uid:
                raise HTTPException(503, "No se pudo resolver la identidad del tablero")
    except sqlite3.IntegrityError:
        raise HTTPException(503, "No se pudo resolver la identidad del tablero") from None
    return {"id": uid, "email": subject, "display_name": user.get("name") or subject}
