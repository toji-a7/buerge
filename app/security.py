"""Security headers and the coarse per-IP limit.

The proxy in front of the public demo sets the same headers. These are the
fallback for when the app runs without it.
"""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import limits

# The pages, /docs included, load their scripts and styles from /static, so
# nothing inline is needed and nothing comes from another host.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def headers_and_limits(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            wait = limits.check_rate("any", limits.client_ip(request))
            if wait:
                return JSONResponse(
                    {"detail": f"Too many requests, try again in {wait} s"},
                    status_code=429,
                    headers={"Retry-After": str(wait)},
                )
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        for name, value in HEADERS.items():
            response.headers.setdefault(name, value)
        return response
