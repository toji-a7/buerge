"""Everything outside /api/v1: the pages and the public key list."""
import html

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import stats
from .config import STATIC, settings
from .keys import jwks

router = APIRouter()


def page(name: str) -> HTMLResponse:
    """A page from /static with {{public_url}} filled in.

    Link previews need absolute addresses (og:url, og:image), and those come
    from PUBLIC_URL rather than being written into the HTML.
    """
    text = (STATIC / name).read_text(encoding="utf-8")
    return HTMLResponse(text.replace("{{public_url}}", html.escape(settings.public_url)))


def counted(request: Request, response):
    """Count the view (stats.py) once the page is ready to go out."""
    stats.page_view(request)
    return response


@router.get("/", include_in_schema=False)
def home_page(request: Request):
    return counted(request, page("index.html"))


@router.get("/portal", include_in_schema=False)
def portal_page(request: Request):
    return counted(request, page("portal.html"))


@router.get("/verifier", include_in_schema=False)
def verifier_page(request: Request):
    return counted(request, page("verifier.html"))


@router.get("/docs", include_in_schema=False)
def api_docs(request: Request):
    """Swagger UI, served from /static like everything else (see docs.html)."""
    return counted(request, FileResponse(STATIC / "docs.html"))


@router.get("/stats", include_in_schema=False)
def stats_page():
    return page("stats.html")


@router.get("/.well-known/buerge-keys.json", tags=["verification"])
def public_keys():
    """The issuer's public keys as a JWK set. Pick the key by the seal's kid."""
    return JSONResponse(jwks(), headers={"Cache-Control": "public, max-age=3600"})
