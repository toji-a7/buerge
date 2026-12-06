"""What happens after a report.

    report  ->  open: pledge frozen, reporter's bond held, challenge window runs
    open    ->  upheld      nobody objected before the deadline
    open    ->  disputed    the human objected
    disputed -> upheld or rejected by arbitration

Upheld: the seal is blocked, the whole pledge is forfeited and goes to the
reporter together with their bond. Rejected: the bond is lost and the pledge is
free again.

Arbitration here is a button anyone can press. It stands in for the real thing
(see ROADMAP.md) and says so in the UI. Who gets the forfeited pledge, and how
much, is also a placeholder.

Deadlines are settled lazily: any request that reads report or seal state
first calls settle_due(). No background job needed, and the result is the same
as if one had run exactly at the deadline.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, statuslist
from .config import settings
from .models import (
    ACTIVE_REPORT,
    Human,
    Report,
    Reporter,
    ReportStatus,
    Seal,
    SealStatus,
)


def now() -> datetime:
    return datetime.now(UTC)


def money(value) -> str:
    return f"{Decimal(value or 0):.2f}"


def pledge_frozen(db: Session, human_id) -> bool:
    return bool(
        db.scalar(
            select(func.count())
            .select_from(Report)
            .where(Report.human_id == human_id, Report.status.in_(ACTIVE_REPORT))
        )
    )


def settle_due(db: Session) -> int:
    # SKIP LOCKED: if another request is settling the same report right now,
    # leave it to that one instead of paying out twice.
    due = db.scalars(
        select(Report)
        .where(Report.status == ReportStatus.open, Report.deadline <= now())
        .order_by(Report.deadline)
        .with_for_update(skip_locked=True)
    ).all()
    for report in due:
        _uphold(db, report, "unchallenged", report.deadline)
    if due:
        db.commit()
        statuslist.invalidate()
    return len(due)


def _uphold(db: Session, report: Report, resolution: str, at: datetime) -> None:
    human = db.get(Human, report.human_id, with_for_update=True)
    reporter = db.get(Reporter, report.reporter_id, with_for_update=True)
    seal = db.get(Seal, report.seal_id, with_for_update=True)
    forfeited = Decimal(human.pledge_amount or 0)
    human.pledge_amount = Decimal(0)
    seal.status = SealStatus.blocked
    payout = report.bond + forfeited
    reporter.balance = reporter.balance + payout
    report.status = ReportStatus.upheld
    report.resolved_at = at
    report.resolution = resolution
    report.forfeited = forfeited
    report.payout = payout
    audit.append(
        db,
        "report_upheld",
        report=str(report.id),
        seal=str(seal.id),
        human=str(human.id),
        resolution=resolution,
        pledge_forfeited=money(forfeited),
        paid_to_reporter=money(payout),
    )


def file_report(db: Session, seal: Seal, reporter: Reporter, reason: str) -> Report:
    db.refresh(reporter, with_for_update=True)
    if seal.status != SealStatus.valid:
        raise HTTPException(409, "This seal is already blocked")
    bond = settings.report_bond
    if reporter.balance < bond:
        raise HTTPException(409, f"Not enough balance for the bond of {money(bond)}")
    # Lock the human so the pledge can't change while the report is filed.
    db.get(Human, seal.human_id, with_for_update=True)
    filed = now()
    report = Report(
        seal_id=seal.id,
        human_id=seal.human_id,
        reporter_id=reporter.id,
        reason=reason,
        bond=bond,
        status=ReportStatus.open,
        created_at=filed,
        deadline=filed + timedelta(minutes=settings.challenge_minutes),
    )
    reporter.balance = reporter.balance - bond
    db.add(report)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "This seal already has a running report") from None
    audit.append(
        db,
        "report_filed",
        report=str(report.id),
        seal=str(seal.id),
        human=str(seal.human_id),
        reporter=str(reporter.id),
        bond=money(bond),
        deadline=report.deadline.isoformat(),
    )
    db.commit()
    statuslist.invalidate()
    return report


def dispute(db: Session, report: Report, human: Human) -> Report:
    if report.human_id != human.id:
        raise HTTPException(403, "Only the human behind the seal can object")
    if report.status != ReportStatus.open:
        raise HTTPException(409, f"Report is {report.status.value}, nothing to object to")
    report.status = ReportStatus.disputed
    audit.append(db, "report_disputed", report=str(report.id), human=str(human.id))
    db.commit()
    return report


def arbitrate(db: Session, report: Report, outcome: str) -> Report:
    if report.status != ReportStatus.disputed:
        raise HTTPException(409, "Only disputed reports go to arbitration")
    if outcome == "upheld":
        _uphold(db, report, "demo arbitration", now())
    else:
        reporter = db.get(Reporter, report.reporter_id)
        report.status = ReportStatus.rejected
        report.resolved_at = now()
        report.resolution = "demo arbitration"
        audit.append(
            db,
            "report_rejected",
            report=str(report.id),
            reporter=str(reporter.id),
            bond_lost=money(report.bond),
        )
    db.commit()
    statuslist.invalidate()
    return report


def report_out(r: Report) -> dict:
    return {
        "id": str(r.id),
        "seal_id": str(r.seal_id),
        "agent": r.seal.agent,
        "reporter_name": r.reporter.name,
        "reason": r.reason,
        "bond": float(r.bond),
        "status": r.status.value,
        "created_at": r.created_at.isoformat(),
        "deadline": r.deadline.isoformat(),
        "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
        "resolution": r.resolution,
        "pledge_forfeited": float(r.forfeited or 0),
        "payout": float(r.payout or 0),
    }
