"""API for reporters, reports, arbitration and the audit log."""
import threading
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit, auth, disputes, limits, stats
from .config import settings
from .db import get_db
from .disputes import money, report_out, settle_due
from .models import AuditEntry, Report, Reporter, Seal
from .seal import load_seal

router = APIRouter(prefix="/api/v1", tags=["reports"])


class ReporterIn(BaseModel):
    name: str = Field(default="Website", min_length=1, max_length=40)


class ReportIn(BaseModel):
    # Either the seal ID (from the actions feed, say) or the whole seal.
    seal_id: uuid.UUID | None = None
    token: str | None = Field(default=None, max_length=20_000)
    reason: str = Field(default="", max_length=280)

    @model_validator(mode="after")
    def one_of_them(self):
        if (self.seal_id is None) == (self.token is None):
            raise ValueError("Give either seal_id or token")
        return self


class ResolveIn(BaseModel):
    outcome: Literal["upheld", "rejected"]


def _reporter_out(r: Reporter) -> dict:
    return {"id": str(r.id), "name": r.name, "balance": float(r.balance)}


def _get_report(db: Session, report_id: uuid.UUID) -> Report:
    report = db.get(Report, report_id, with_for_update=True)
    if report is None:
        raise HTTPException(404, "Report not found")
    return report


@router.post("/reporters", status_code=201, dependencies=[limits.limit("create")])
def create_reporter(body: ReporterIn, request: Request, db: Session = Depends(get_db)):
    """The response holds the account key. It is shown only this once."""
    limits.take_daily("reporter", request, db.scalar(select(func.count()).select_from(Reporter)))
    key, key_hash = auth.new_key()
    r = Reporter(name=body.name.strip(), balance=settings.reporter_start_balance,
                 key_hash=key_hash)
    db.add(r)
    db.flush()
    audit.append(db, "reporter_created", reporter=str(r.id), balance=money(r.balance))
    db.commit()
    stats.event("accounts")
    return {**_reporter_out(r), "key": key}


@router.get("/reporters/{reporter_id}")
def get_reporter(
    reporter_id: uuid.UUID, key: str = Depends(auth.account_key),
    db: Session = Depends(get_db),
):
    settle_due(db)
    r = db.get(Reporter, reporter_id)
    if r is None:
        raise HTTPException(404, "Reporter not found")
    auth.check(r, key)
    return _reporter_out(r)


@router.post("/reports", status_code=201, dependencies=[limits.limit("report")])
def report_abuse(
    body: ReportIn, key: str = Depends(auth.account_key), db: Session = Depends(get_db)
):
    """Report a seal's agent for abuse. Costs the reporter the bond if it is rejected."""
    settle_due(db)
    reporter = auth.reporter_by_key(db, key)
    if body.token is not None:
        _, seal, error = load_seal(db, body.token)
        if seal is None:
            raise HTTPException(400, error)
    else:
        seal = db.get(Seal, body.seal_id)
        if seal is None:
            raise HTTPException(404, "Unknown seal")
    report = disputes.file_report(db, seal, reporter, body.reason.strip())
    stats.event("reports")
    return report_out(report)


@router.get("/reports")
def list_reports(limit: int = 20, db: Session = Depends(get_db)):
    settle_due(db)
    rows = db.scalars(
        select(Report).order_by(Report.created_at.desc()).limit(max(1, min(limit, 100)))
    )
    return [report_out(r) for r in rows]


@router.get("/reports/{report_id}")
def get_report(report_id: uuid.UUID, db: Session = Depends(get_db)):
    settle_due(db)
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(404, "Report not found")
    return report_out(report)


@router.post("/reports/{report_id}/dispute", dependencies=[limits.limit("report")])
def dispute_report(
    report_id: uuid.UUID, key: str = Depends(auth.account_key),
    db: Session = Depends(get_db),
):
    """The human behind the seal objects, with their account key."""
    settle_due(db)
    human = auth.human_by_key(db, key)
    report = disputes.dispute(db, _get_report(db, report_id), human)
    return report_out(report)


@router.post("/reports/{report_id}/resolve", dependencies=[limits.limit("report")])
def resolve_report(report_id: uuid.UUID, body: ResolveIn, db: Session = Depends(get_db)):
    """Demo arbitration. Anyone can call it; the real thing is an open problem."""
    settle_due(db)
    report = disputes.arbitrate(db, _get_report(db, report_id), body.outcome)
    return report_out(report)


@router.get("/audit")
def audit_log(limit: int = 30, db: Session = Depends(get_db)):
    """The latest entries. The chain state here is checked incrementally (see audit.py)."""
    settle_due(db)
    rows = db.scalars(
        select(AuditEntry).order_by(AuditEntry.id.desc()).limit(max(1, min(limit, 200)))
    )
    return {"chain": audit.chain_status(db), "entries": [audit.entry_out(e) for e in rows]}


# The full check reads the whole log. One runs at a time, and its result is
# shared for a few seconds, so a crowd pressing the button costs one pass.
_full_lock = threading.Lock()
_full: tuple[float, dict] | None = None
FULL_CHECK_REUSE = 10


@router.get("/audit/verify", dependencies=[limits.limit("audit_verify")])
def audit_verify(db: Session = Depends(get_db)):
    """Recomputes every hash from the first entry on."""
    global _full
    with _full_lock:
        if _full and time.monotonic() - _full[0] < FULL_CHECK_REUSE:
            return _full[1]
        result = audit.verify_chain(db)
        _full = (time.monotonic(), result)
        return result


def forget_full_check() -> None:
    global _full
    with _full_lock:
        _full = None
