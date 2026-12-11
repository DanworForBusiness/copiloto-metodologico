"""Original dashboard state functions, with Hub identity and prefixed routes."""
import json as _json
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from .database import get_conn
from .identity import get_current_user
router = APIRouter()

@router.get("/objectives")
def get_objectives(current: dict = Depends(get_current_user)):
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key='objectives'").fetchone()
    return _json.loads(row["value"]) if row else {"nn": 0, "bi": 0}


class ObjectivesBody(BaseModel):
    nn: float = 0
    bi: float = 0


@router.post("/objectives")
def save_objectives(body: ObjectivesBody, current: dict = Depends(get_current_user)):
    val = _json.dumps({"nn": body.nn, "bi": body.bi})
    with get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('objectives', ?)", (val,))
        conn.commit()
    return {"status": "ok"}


@router.get("/layout")
def get_layout(current: dict = Depends(get_current_user)):
    with get_conn() as conn:
        row = conn.execute("SELECT card_order FROM user_layout WHERE user_id=?", (current["id"],)).fetchone()
    return {"card_order": _json.loads(row["card_order"]) if row else []}


class LayoutBody(BaseModel):
    card_order: list


@router.post("/layout")
def save_layout(body: LayoutBody, current: dict = Depends(get_current_user)):
    val = _json.dumps(body.card_order)
    with get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO user_layout (user_id, card_order) VALUES (?,?)", (current["id"], val))
        conn.commit()
    return {"status": "ok"}


class TaskOrderBody(BaseModel):
    order: list


@router.post("/task-order")
def save_task_order(body: TaskOrderBody, current: dict = Depends(get_current_user)):
    """Persist the drag-and-drop task ordering for the current user."""
    with get_conn() as conn:
        conn.execute("DELETE FROM task_order WHERE user_id = ?", (current["id"],))
        conn.executemany(
            "INSERT INTO task_order (user_id, task_key, position) VALUES (?,?,?)",
            [(current["id"], key, pos) for pos, key in enumerate(body.order)]
        )
        conn.commit()
    return {"status": "ok"}


class ClientPendingBody(BaseModel):
    task_key: str


@router.get("/client-pending")
def get_client_pending(current: dict = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT task_key FROM client_pending WHERE user_id = ? ORDER BY added_at",
            (current["id"],)
        ).fetchall()
    return [r["task_key"] for r in rows]


@router.post("/client-pending/add")
def add_client_pending(body: ClientPendingBody, current: dict = Depends(get_current_user)):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO client_pending (user_id, task_key) VALUES (?,?)",
            (current["id"], body.task_key)
        )
        conn.commit()
    return {"status": "ok"}


@router.post("/client-pending/remove")
def remove_client_pending(body: ClientPendingBody, current: dict = Depends(get_current_user)):
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM client_pending WHERE user_id = ? AND task_key = ?",
            (current["id"], body.task_key)
        )
        conn.commit()
    return {"status": "ok"}


@router.post("/client-pending/clear")
def clear_client_pending(current: dict = Depends(get_current_user)):
    with get_conn() as conn:
        conn.execute("DELETE FROM client_pending WHERE user_id = ?", (current["id"],))
        conn.commit()
    return {"status": "ok"}


class FeedbackBody(BaseModel):
    tab:  str
    vote: str  # "up" or "down"


@router.post("/feedback")
def submit_feedback(body: FeedbackBody, user: dict = Depends(get_current_user)):
    if body.vote not in ("up", "down"):
        raise HTTPException(400, "vote debe ser 'up' o 'down'")
    with get_conn() as c:
        c.execute(
            "INSERT INTO tab_feedback (user_id, tab, vote) VALUES (?, ?, ?)",
            (user["id"], body.tab, body.vote),
        )
        c.commit()
    return {"status": "ok"}


@router.get("/me")
def me(current: dict = Depends(get_current_user)):
    return current
