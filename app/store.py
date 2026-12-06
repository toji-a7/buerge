"""Short-lived shared state: rate-limit windows, daily counters, the agent
actions feed and the replay cache for request signatures.

Today all of it lives in the memory of the one API process. With several
copies of the API each would keep its own: limits would multiply by the number
of copies, and a replayed request signature could get through on a copy that
hasn't seen it. The interface is kept small so that a shared store (Redis or
similar) can stand in for MemoryStore later without touching the callers.

IP addresses only ever end up in keys here, never in the database or the logs.
"""
import threading
import time
from collections import deque
from datetime import UTC, datetime
from typing import Protocol


class Store(Protocol):
    def hit(self, key: str, limit: int, window: float) -> int:
        """Counts a request in a sliding window. 0 if it may go through, else seconds to wait."""

    def count_daily(self, key: str, limit: int) -> bool:
        """Counts one more for today (UTC). False, without counting, if `limit` is reached."""

    def first_use(self, key: str, ttl: float) -> bool:
        """True the first time `key` is seen within `ttl` seconds, False after that."""

    def push_feed(self, entry: dict, keep: int = 20) -> None: ...

    def feed(self) -> list[dict]: ...

    def clear(self) -> None: ...


class MemoryStore:
    # Above this many keys, idle ones get dropped. Keeps memory bounded when
    # someone cycles through addresses or nonces.
    MAX_KEYS = 50_000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque] = {}
        self._daily: dict[str, int] = {}
        self._day = ""
        self._seen: dict[str, float] = {}
        self._feed: deque[dict] = deque(maxlen=100)

    def hit(self, key: str, limit: int, window: float) -> int:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > self.MAX_KEYS:
                for k in [k for k, q in self._hits.items() if not q or q[-1] < now - 3600]:
                    del self._hits[k]
            q = self._hits.setdefault(key, deque())
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                return int(q[0] + window - now) + 1
            q.append(now)
            return 0

    def count_daily(self, key: str, limit: int) -> bool:
        today = datetime.now(UTC).date().isoformat()
        with self._lock:
            if today != self._day:
                self._daily.clear()
                self._day = today
            if self._daily.get(key, 0) >= limit:
                return False
            self._daily[key] = self._daily.get(key, 0) + 1
            return True

    def first_use(self, key: str, ttl: float) -> bool:
        now = time.monotonic()
        with self._lock:
            if len(self._seen) > self.MAX_KEYS:
                self._seen = {k: t for k, t in self._seen.items() if t > now}
            expires = self._seen.get(key)
            if expires is not None and expires > now:
                return False
            self._seen[key] = now + ttl
            return True

    def push_feed(self, entry: dict, keep: int = 20) -> None:
        with self._lock:
            self._feed.appendleft(entry)
            while len(self._feed) > keep:
                self._feed.pop()

    def feed(self) -> list[dict]:
        with self._lock:
            return list(self._feed)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()
            self._daily.clear()
            self._seen.clear()
            self._feed.clear()


# Callers go through `store.shared` so that it can be swapped in one place.
shared: Store = MemoryStore()
