"""EPHEMERAL dashboard state only. Never users/passwords or remote persistence."""
from pathlib import Path
from contextlib import contextmanager
import os
import sqlite3
import tempfile
import threading

DB_PATH = Path(tempfile.gettempdir()) / "danwor-tablero-odoo" / "dashboard.sqlite3"
_lock = threading.Lock()
_initialized = None
SCHEMA = (
 "CREATE TABLE IF NOT EXISTS hub_identities (subject TEXT PRIMARY KEY, id INTEGER UNIQUE NOT NULL)",
 "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
 "CREATE TABLE IF NOT EXISTS user_layout (user_id INTEGER PRIMARY KEY, card_order TEXT NOT NULL DEFAULT '[]')",
 "CREATE TABLE IF NOT EXISTS client_pending (user_id INTEGER NOT NULL, task_key TEXT NOT NULL, added_at TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY(user_id,task_key))",
 "CREATE TABLE IF NOT EXISTS task_order (user_id INTEGER NOT NULL, task_key TEXT NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(user_id,task_key))",
 "CREATE TABLE IF NOT EXISTS tab_feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, tab TEXT NOT NULL, vote TEXT NOT NULL CHECK(vote IN ('up','down')), created_at TEXT NOT NULL DEFAULT (datetime('now')))",
 "CREATE TABLE IF NOT EXISTS license_profile_archived (partner_id INTEGER PRIMARY KEY, archived_at TEXT NOT NULL DEFAULT (datetime('now')))",
)

def init_db():
    global _initialized
    path = Path(DB_PATH)
    with _lock:
        if _initialized == path and path.is_file():
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        conn = sqlite3.connect(str(path), timeout=10)
        try:
            with conn:
                for statement in SCHEMA:
                    conn.execute(statement)
        finally:
            conn.close()
        if os.name == "posix":
            path.chmod(0o600)
        _initialized = path

@contextmanager
def get_conn():
    init_db()
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()
