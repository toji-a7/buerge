"""Everything outside /api/v1: the pages and the public key list."""
from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from .config import STATIC
from .keys import jwks

router = APIRouter()


@router.get("/", include_in_schema=False)
def home_page():
    return FileResponse(STATIC / "index.html")


@router.get("/portal", include_in_schema=False)
def portal_page():
    return FileResponse(STATIC / "portal.html")


@router.get("/verifier", include_in_schema=False)
def verifier_page():
    return FileResponse(STATIC / "verifier.html")


@router.get("/docs", include_in_schema=False)
def api_docs():
    """Swagger UI, served from /static like everything else (see docs.html)."""
    return FileResponse(STATIC / "docs.html")


@router.get("/.well-known/buerge-keys.json", tags=["verification"])
def public_keys():
    """The issuer's public keys as a JWK set. Pick the key by the seal's kid."""
    return JSONResponse(jwks(), headers={"Cache-Control": "public, max-age=3600"})
