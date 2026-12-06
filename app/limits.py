"""Rate limits and daily caps for the public demo. Off unless DEMO_MODE is set.

The counters live in app/store.py, today in the memory of the one API
process. Behind the proxy, uvicorn takes the client address from
X-Forwarded-For (see FORWARDED_ALLOW_IPS in docker-compose.demo.yml).
"""
from fastapi import Depends, HTTPException, Request

from . import store
from .config import settings

# bucket: (requests, per seconds). Seal issuing and checking are the
# expensive calls (ML-DSA), so they get the tightest limits. The full audit
# chain check reads the whole log, so it gets the tightest of all.
RATES = {
    "any": (300, 60),
    "create": (10, 600),
    "pledge": (20, 600),
    "issue": (10, 600),
    "verify": (60, 60),
    "report": (20, 600),
    "audit_verify": (3, 60),
}

# Per IP and UTC day, plus a ceiling for the whole demo.
DAILY_PER_IP = {"human": 5, "reporter": 5, "seal": 20}
TOTAL = {"human": 2000, "reporter": 2000, "seal": 10000}


def clear() -> None:
    store.shared.clear()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def check_rate(bucket: str, ip: str) -> int:
    """Returns 0 if the request may go through, else seconds to wait."""
    if not settings.demo_mode:
        return 0
    limit, window = RATES[bucket]
    return store.shared.hit(f"rate:{bucket}:{ip}", limit, window)


def limit(bucket: str):
    def dependency(request: Request):
        wait = check_rate(bucket, client_ip(request))
        if wait:
            raise HTTPException(
                429, f"Too many requests, try again in {wait} s", {"Retry-After": str(wait)}
            )

    return Depends(dependency)


def take_daily(kind: str, request: Request, current_total: int) -> None:
    """Counts one more `kind` for this IP today, or refuses."""
    if not settings.demo_mode:
        return
    if current_total >= TOTAL[kind]:
        raise HTTPException(429, "The demo is full for today, try again after the daily reset")
    if not store.shared.count_daily(f"daily:{kind}:{client_ip(request)}", DAILY_PER_IP[kind]):
        raise HTTPException(429, f"Demo limit reached: at most {DAILY_PER_IP[kind]} per day")
