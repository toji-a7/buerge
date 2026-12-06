"""Human portal API: create an account, deposit a play-money pledge, issue seals."""
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit, auth, limits, stats, statuslist
from .config import settings
from .db import get_db
from .disputes import money, pledge_frozen, report_out, settle_due
from .models import Human, HumanStatus, Report, Seal, SealStatus
from .proof import parse_agent_key
from .seal import issue_seal

router = APIRouter(prefix="/api/v1", tags=["humans"])


class PledgeIn(BaseModel):
    amount: Decimal = Field(gt=0, le=1_000_000, decimal_places=2)


class SealIn(BaseModel):
    agent: str = Field(min_length=1, max_length=80)
    days: int = Field(default=30, ge=1, le=365)
    # The agent's Ed25519 public key, base64url. Binds the seal to that agent.
    agent_key: str | None = Field(default=None, max_length=100)


def _human_out(db: Session, h: Human) -> dict:
    reports = db.scalars(
        select(Report).where(Report.human_id == h.id).order_by(Report.created_at.desc())
    )
    return {
        "id": str(h.id),
        "pledge_amount": float(h.pledge_amount or 0),
        "pledge_status": "frozen" if pledge_frozen(db, h.id) else "active",
        "status": h.status.value,
        "seals": [
            {
                "id": str(s.id),
                "agent": s.agent,
                "valid_until": s.valid_until.isoformat(),
                "status": s.status.value,
                "bound": s.agent_jkt is not None,
            }
            for s in sorted(h.seals, key=lambda s: s.created_at or s.valid_until, reverse=True)
        ],
        "reports": [report_out(r) for r in reports],
    }


def _own_human(db: Session, human_id: uuid.UUID, key: str, lock: bool = False) -> Human:
    h = db.get(Human, human_id, with_for_update=lock)
    if h is None:
        raise HTTPException(404, "Account not found")
    auth.check(h, key)
    return h


def _usable(db: Session, h: Human) -> None:
    if h.status != HumanStatus.ok:
        raise HTTPException(409, "Account is blocked")
    # A frozen pledge must stay exactly what it was when the report came in.
    if pledge_frozen(db, h.id):
        raise HTTPException(409, "Your pledge is frozen by a running report")


@router.post("/humans", status_code=201, dependencies=[limits.limit("create")])
def create_human(request: Request, db: Session = Depends(get_db)):
    """"I am real". There is no actual check behind this button.

    The response holds the account key. It is shown only this once.
    """
    limits.take_daily("human", request, db.scalar(select(func.count()).select_from(Human)))
    key, key_hash = auth.new_key()
    h = Human(pledge_amount=0, status=HumanStatus.ok, key_hash=key_hash)
    db.add(h)
    db.flush()
    audit.append(db, "human_created", human=str(h.id))
    db.commit()
    stats.event("accounts")
    return {**_human_out(db, h), "key": key}


@router.get("/humans/{human_id}")
def get_human(
    human_id: uuid.UUID, key: str = Depends(auth.account_key), db: Session = Depends(get_db)
):
    settle_due(db)
    return _human_out(db, _own_human(db, human_id, key))


@router.post("/humans/{human_id}/pledge", dependencies=[limits.limit("pledge")])
def deposit_pledge(
    human_id: uuid.UUID, body: PledgeIn, key: str = Depends(auth.account_key),
    db: Session = Depends(get_db),
):
    settle_due(db)
    h = _own_human(db, human_id, key, lock=True)
    _usable(db, h)
    if body.amount > settings.max_deposit:
        raise HTTPException(422, f"At most {money(settings.max_deposit)} per deposit")
    h.pledge_amount = (h.pledge_amount or 0) + body.amount
    audit.append(
        db, "pledge_deposited", human=str(h.id), amount=money(body.amount),
        pledge=money(h.pledge_amount),
    )
    db.commit()
    statuslist.invalidate()
    return _human_out(db, h)


@router.post("/humans/{human_id}/seals", status_code=201, dependencies=[limits.limit("issue")])
def issue_seal_for_agent(
    human_id: uuid.UUID, body: SealIn, request: Request,
    key: str = Depends(auth.account_key), db: Session = Depends(get_db),
):
    settle_due(db)
    h = _own_human(db, human_id, key, lock=True)
    _usable(db, h)
    if not h.pledge_amount or h.pledge_amount <= 0:
        raise HTTPException(409, "Deposit a pledge first")
    if body.days > settings.max_seal_days:
        raise HTTPException(422, f"A seal can be valid for at most {settings.max_seal_days} days")
    jkt = None
    if body.agent_key and body.agent_key.strip():
        try:
            jkt = parse_agent_key(body.agent_key)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
    limits.take_daily("seal", request, db.scalar(select(func.count()).select_from(Seal)))
    agent = body.agent.strip() or "Agent"
    valid_until = (datetime.now(UTC) + timedelta(days=body.days)).replace(microsecond=0)
    s = Seal(
        id=uuid.uuid4(), human_id=h.id, agent=agent, valid_until=valid_until,
        status=SealStatus.valid, agent_jkt=jkt,
    )
    db.add(s)
    db.flush()
    audit.append(
        db, "seal_issued", human=str(h.id), seal=str(s.id), agent=agent,
        valid_until=valid_until.isoformat(), bound=jkt is not None,
    )
    token = issue_seal(s.id, agent, valid_until, s.status_index, jkt)
    db.commit()
    stats.event("seals")
    statuslist.invalidate()
    return {
        "seal_id": str(s.id),
        "agent": agent,
        "valid_until": valid_until.isoformat(),
        "scheme": settings.seal_scheme,
        "bound": jkt is not None,
        "token": token,
    }
