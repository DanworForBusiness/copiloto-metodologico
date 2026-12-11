import os
import json as _json
import requests
from dotenv import load_dotenv

load_dotenv()

_id_counter = 0


def _next_id():
    global _id_counter
    _id_counter += 1
    return _id_counter


def _fix_encoding(obj):
    """Odoo envía strings con bytes UTF-8 decodificados como CP1252.
    Reconstruye los bytes y los decodifica correctamente como UTF-8."""
    if isinstance(obj, str):
        try:
            byte_list = []
            for char in obj:
                cp = ord(char)
                if cp < 0x100:
                    # Rango Latin-1: el byte es igual al code point
                    byte_list.append(cp)
                else:
                    # Rango CP1252 (ej: U+2018 → byte 0x91, U+20AC → byte 0x80)
                    encoded = char.encode("cp1252", errors="ignore")
                    byte_list.extend(encoded)
            fixed = bytes(byte_list).decode("utf-8")
            # Solo retornar si realmente cambió algo, para no tocar strings ya correctos
            return fixed
        except (UnicodeDecodeError, ValueError):
            return obj
    elif isinstance(obj, list):
        return [_fix_encoding(i) for i in obj]
    elif isinstance(obj, dict):
        return {k: _fix_encoding(v) for k, v in obj.items()}
    return obj


class OdooClient:
    def __init__(self):
        self.url = os.getenv("ODOO_URL", "").rstrip("/")
        self.db = os.getenv("ODOO_DB", "")
        self.username = os.getenv("ODOO_USERNAME", "")
        self.api_key = os.getenv("ODOO_API_KEY", "")
        self._uid = None

    def _call(self, service: str, method: str, *args):
        try:
            payload = {
                "jsonrpc": "2.0",
                "method": "call",
                "id": _next_id(),
                "params": {
                    "service": service,
                    "method": method,
                    "args": list(args),
                },
            }
            resp = requests.post(f"{self.url}/jsonrpc", json=payload, timeout=30)
            resp.raise_for_status()
            data = _json.loads(resp.content.decode("utf-8"))
            if "error" in data:
                raise RuntimeError(data["error"].get("data", {}).get("message", str(data["error"])))
            return _fix_encoding(data["result"])
        except Exception:
            raise RuntimeError("Odoo no pudo completar la consulta.") from None

    def connect(self) -> int:
        uid = self._call("common", "authenticate", self.db, self.username, self.api_key, {})
        if not uid:
            raise ConnectionError("Odoo authentication failed — check credentials in .env")
        self._uid = uid
        return uid

    @property
    def uid(self) -> int:
        if not self._uid:
            self.connect()
        return self._uid

    def execute(self, model: str, method: str, args: list, kwargs: dict = None):
        return self._call(
            "object", "execute_kw",
            self.db, self.uid, self.api_key,
            model, method, args, kwargs or {}
        )

    def search_read(self, model: str, domain: list = None, fields: list = None,
                    limit: int = None, order: str = None, offset: int = 0) -> list:
        kwargs = {}
        if fields:
            kwargs["fields"] = fields
        if limit:
            kwargs["limit"] = limit
        if order:
            kwargs["order"] = order
        if offset:
            kwargs["offset"] = offset
        return self.execute(model, "search_read", [domain or []], kwargs)

    def search_count(self, model: str, domain: list = None) -> int:
        return self.execute(model, "search_count", [domain or []])

    def fields_get(self, model: str, attributes: list = None) -> dict:
        kwargs = {}
        if attributes:
            kwargs["attributes"] = attributes
        return self.execute(model, "fields_get", [[]], kwargs)
