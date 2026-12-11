import time
from typing import Any, Optional, Callable, Dict, Tuple


class TTLCache:
    def __init__(self, ttl_seconds: int = 300):
        self.ttl = ttl_seconds
        self._store: Dict[str, Tuple[Any, float]] = {}

    def get(self, key: str) -> Optional[Any]:
        if key in self._store:
            value, timestamp = self._store[key]
            if time.time() - timestamp < self.ttl:
                return value
            del self._store[key]
        return None

    def set(self, key: str, value: Any):
        self._store[key] = (value, time.time())

    def get_or_set(self, key: str, fetch_fn: Callable) -> Any:
        cached = self.get(key)
        if cached is not None:
            return cached
        value = fetch_fn()
        self.set(key, value)
        return value

    def age_seconds(self, key: str) -> Optional[float]:
        if key in self._store:
            _, timestamp = self._store[key]
            return round(time.time() - timestamp, 1)
        return None

    def invalidate(self, key: str):
        self._store.pop(key, None)

    def clear(self):
        self._store.clear()


cache = TTLCache(ttl_seconds=300)
