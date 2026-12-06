import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import audit, demo, portal, reports, security, site, stats, verification
from .config import STATIC, settings
from .db import Base, SessionLocal, engine, get_db
from .jws import SCHEMES
from .keys import get_keyring
from .models import Human, Seal


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.seal_scheme not in SCHEMES:
        raise RuntimeError(f"SEAL_SCHEME must be one of {', '.join(SCHEMES)}")
    # Load (or in development create) the signing keys now, so a missing or
    # broken key stops the start instead of the first request.
    get_keyring()
    # No migrations while the schema is still moving. create_all only adds
    # missing tables, so changing a column means dropping the volume.
    Base.metadata.create_all(engine)
    audit.install_guard(engine)
    # Walk the audit chain once now, so the first page views after a start
    # only have to check what's new.
    with SessionLocal() as db:
        audit.chain_status(db)
    stats.load()
    tasks = [asyncio.create_task(stats.flush_every_minute())]
    if settings.demo_mode:
        demo.seed_if_empty()
        if settings.demo_reset_utc:
            tasks.append(asyncio.create_task(demo.reset_daily()))
    yield
    for task in tasks:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    # What was counted since the last minute.
    try:
        stats.flush()
    except Exception:
        stats.log.exception("Writing the visitor counts on shutdown failed")


# Our own /docs page (app/site.py) instead of FastAPI's, which loads Swagger UI
# from a CDN with inline code. No ReDoc.
app = FastAPI(title="Bürge – prototype", version="1", lifespan=lifespan,
              docs_url=None, redoc_url=None)
security.install(app)
if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization", "Buerge-Seal", "Buerge-Proof"],
    )
app.mount("/static", StaticFiles(directory=STATIC), name="static")
for module in (site, portal, verification, reports, demo, stats):
    app.include_router(module.router)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "database": "connected",
        "scheme": settings.seal_scheme,
        "humans": db.scalar(select(func.count()).select_from(Human)),
        "seals": db.scalar(select(func.count()).select_from(Seal)),
    }
