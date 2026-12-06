"""Public demo: page config, the example seal and the daily reset.

Run a reset by hand with:  docker compose exec api python -m app.demo
"""
import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from . import audit, auth, limits, reports, statuslist
from .config import DEMO_BANNER, settings
from .db import SessionLocal, get_db
from .models import DemoExample, Human, HumanStatus, Seal, SealStatus
from .seal import LABELS, issue_seal

log = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/v1", tags=["demo"])

EXAMPLE_HUMAN = uuid.UUID("00000000-0000-4000-8000-00000000e001")
# What a reset empties. Not daily_count: the visitor counts outlive the demo data.
TABLES = "report, seal, human, reporter, audit_log, demo_example"


@router.get("/config")
def page_config():
    return {
        "demo": settings.demo_mode,
        "banner": DEMO_BANNER if settings.demo_mode else None,
        "scheme": settings.seal_scheme,
        "signature": LABELS[settings.seal_scheme],
        "report_bond": float(settings.report_bond),
        "reporter_start_balance": float(settings.reporter_start_balance),
        "challenge_minutes": settings.challenge_minutes,
        "max_seal_days": settings.max_seal_days,
        "max_deposit": float(settings.max_deposit),
        "issuer": settings.public_url,
        "repo_url": settings.repo_url,
    }


@router.get("/demo/example-seal", dependencies=[limits.limit("verify")])
def example_seal(db: Session = Depends(get_db)):
    example = db.get(DemoExample, 1) if settings.demo_mode else None
    if example is None:
        raise HTTPException(404, "No example seal here")
    return {"token": example.token}


def seed(db: Session) -> None:
    """One human with a pledge and one valid seal, so there is something to check.

    The example human's account key is thrown away: nobody can act for it.
    """
    human = Human(id=EXAMPLE_HUMAN, pledge_amount=Decimal(100), status=HumanStatus.ok,
                  key_hash=auth.new_key()[1])
    valid_until = (datetime.now(UTC) + timedelta(days=settings.max_seal_days)).replace(
        microsecond=0
    )
    seal = Seal(
        id=uuid.uuid4(), human_id=human.id, agent="Example-Agent", valid_until=valid_until,
        status=SealStatus.valid,
    )
    db.add_all([human, seal])
    db.flush()
    token = issue_seal(seal.id, seal.agent, valid_until, seal.status_index)
    db.merge(DemoExample(id=1, token=token))
    audit.append(db, "demo_seeded", human=str(human.id), seal=str(seal.id))


def reset() -> None:
    with SessionLocal() as db:
        db.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        audit.append(db, "demo_reset")
        seed(db)
        db.commit()
    limits.clear()  # also empties the actions feed and the replay cache
    statuslist.invalidate()
    audit.forget()
    reports.forget_full_check()
    log.info("Demo data reset")


def seed_if_empty() -> None:
    with SessionLocal() as db:
        if db.scalar(select(DemoExample.id)) is None:
            seed(db)
            db.commit()


def _seconds_until(hh_mm: str) -> float:
    hour, minute = (int(x) for x in hh_mm.split(":"))
    now = datetime.now(UTC)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def reset_daily() -> None:
    while True:
        wait = _seconds_until(settings.demo_reset_utc)
        # In the container log, so whoever runs the demo can see it's scheduled.
        log.info("Demo reset at %s UTC, in %d minutes", settings.demo_reset_utc, wait // 60)
        await asyncio.sleep(wait)
        try:
            await run_in_threadpool(reset)
            log.info("Demo reset done")
        except Exception:
            log.exception("Demo reset failed")
            await asyncio.sleep(60)


if __name__ == "__main__":
    reset()
