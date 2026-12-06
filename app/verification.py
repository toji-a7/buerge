"""Checking seals, the status lists and a pretend website for agents.

- POST /api/v1/verify              {"token": "..."} -> check result with every step
- GET  /api/v1/seals/{id}          -> the same by seal ID, without the signatures
- POST /api/v1/agent/action        headers Buerge-Seal and Buerge-Proof, {"action": "..."}
                                   -> stands in for a website that accepts an agent's action
- GET  /api/v1/agent/actions       -> recent actions, without the seals
- GET  /api/v1/status-lists/{n}    -> signed status list (statuslist.py)

The online check here asks the database directly. A verifier that would rather
not ask Bürge each time uses the key list and the status lists instead, see
examples/verify_offline.py.
"""
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import limits, statuslist, store
from .config import settings
from .db import get_db
from .disputes import pledge_frozen, settle_due
from .models import ACTIVE_REPORT, Seal
from .proof import InvalidProof, check_proof
from .seal import LABELS, inspect_seal

router = APIRouter(prefix="/api/v1", tags=["verification"])

REASONS = {
    statuslist.VALID: "Valid seal, backed by a pledge",
    statuslist.FROZEN: "Valid seal, but the pledge is frozen by a running report",
    statuslist.UNBACKED: "Valid seal, but no pledge left",
}
STATES = {
    statuslist.VALID: "valid",
    statuslist.FROZEN: "frozen",
    statuslist.UNBACKED: "unbacked",
}


class TokenIn(BaseModel):
    token: str = Field(max_length=20_000)


class ActionIn(BaseModel):
    action: str = Field(default="Post a comment", max_length=120)


def _state_of(db: Session, seal: Seal, claims: dict | None, checks: list[dict]) -> dict:
    """Expiry, status and binding, appended to `checks`. Returns the result fields."""
    human = seal.human
    frozen = pledge_frozen(db, human.id)
    running = next(
        (r for r in human.reports if r.seal_id == seal.id and r.status in ACTIVE_REPORT), None
    )
    result = {
        "agent": seal.agent,
        "seal_id": str(seal.id),
        "valid_until": seal.valid_until.isoformat(),
        "pledge_amount": float(human.pledge_amount or 0),
        "pledge_status": "frozen" if frozen else "active",
        "report": (
            {"id": str(running.id), "status": running.status.value,
             "deadline": running.deadline.isoformat()}
            if running else None
        ),
        "bound": seal.agent_jkt is not None,
    }
    now = datetime.now(UTC)
    expired = seal.valid_until < now or (claims is not None and claims["exp"] < now.timestamp())
    checks.append({"id": "expiry", "label": "Not expired", "ok": not expired,
                   "detail": seal.valid_until.isoformat()})
    state = statuslist.seal_state(seal, human, frozen)
    status_check = {"id": "status", "label": "Status list", "ok": state != statuslist.VOID,
                    "detail": "blocked" if state == statuslist.VOID
                    else statuslist.MESSAGES[state]}
    if state == statuslist.FROZEN and running:
        status_check["deadline"] = running.deadline.isoformat()
    checks.append(status_check)
    checks.append(
        {"id": "binding", "label": "Bound to an agent key", "ok": True, "detail": seal.agent_jkt}
        if seal.agent_jkt else
        {"id": "binding", "label": "Bound to an agent key", "ok": None,
         "detail": "no, a bearer seal"}
    )
    if state == statuslist.VOID:
        result.update(valid=False, state="blocked", reason="Seal blocked")
    elif expired:
        result.update(valid=False, state="expired", reason="Seal expired")
    else:
        result.update(valid=True, state=STATES[state], reason=REASONS[state])
    return result


def check(db: Session, token: str) -> tuple[dict, dict | None]:
    """Returns (result, claims). claims is None unless the signatures held."""
    claims, checks, error = inspect_seal(token)
    result = {"valid": False, "state": "invalid", "reason": f"Invalid seal ({error})",
              "signature": LABELS[settings.seal_scheme], "checks": checks}
    if claims is None:
        return result, None
    result["agent"] = claims.get("agent")
    try:
        seal = db.get(Seal, uuid.UUID(str(claims["sid"])))
    except ValueError:
        seal = None
    if seal is None:
        checks.append({"id": "status", "label": "Status list", "ok": False,
                       "detail": "unknown seal"})
        result.update(state="unknown", reason="Unknown seal")
        return result, claims
    result.update(_state_of(db, seal, claims, checks))
    return result, claims


def check_seal(db: Session, token: str) -> dict:
    return check(db, token)[0]


@router.post("/verify", dependencies=[limits.limit("verify")])
def api_verify(body: TokenIn, db: Session = Depends(get_db)):
    settle_due(db)
    return check_seal(db, body.token)


@router.get("/seals/{seal_id}", dependencies=[limits.limit("verify")])
def api_seal_state(seal_id: uuid.UUID, db: Session = Depends(get_db)):
    """State of a seal by its ID. Without the seal itself there are no signatures to check."""
    settle_due(db)
    seal = db.get(Seal, seal_id)
    if seal is None:
        raise HTTPException(404, "Unknown seal")
    checks = [{"id": "signatures", "label": "Signatures", "ok": None,
               "detail": "not checked, only the seal ID was given"}]
    result = {"signature": LABELS[settings.seal_scheme], "checks": checks}
    result.update(_state_of(db, seal, None, checks))
    return result


def action_url() -> str:
    """The address a proof has to name: this server's own, as configured.

    Not the URL of the request. Its host comes from the client (the Host
    header), and behind a proxy that passes any host through, a site could
    take a proof an agent made for that site and redeem it here.
    """
    return f"{settings.public_url}{router.prefix}/agent/action"


@router.post("/agent/action", dependencies=[limits.limit("verify")])
def api_agent_action(
    body: ActionIn,
    request: Request,
    buerge_seal: str = Header(default="", max_length=20_000),
    buerge_proof: str = Header(default="", max_length=4_000),
    db: Session = Depends(get_db),
):
    """What a website would do: check the seal and, for a bound seal, the request signature."""
    settle_due(db)
    if not buerge_seal:
        result, claims = {"valid": False, "reason": "No seal sent", "agent": None}, None
    else:
        result, claims = check(db, buerge_seal)
    jkt = ((claims or {}).get("cnf") or {}).get("jkt")
    if result["valid"] and jkt:
        try:
            check_proof(buerge_proof, buerge_seal, jkt, request.method, action_url())
        except InvalidProof as e:
            result = {**result, "valid": False, "reason": f"Request signature: {e}"}
    elif result["valid"]:
        result = {**result, "reason": f"{result['reason']} (bearer seal, not bound to the agent)"}
    entry = {
        "time": datetime.now(UTC).isoformat(timespec="seconds"),
        "action": body.action,
        "agent": result.get("agent"),
        "seal_id": result.get("seal_id"),
        "accepted": result["valid"],
        "reason": result["reason"],
        "bound": bool(jkt),
    }
    # Never the seal itself: whoever holds a bearer seal can use it.
    store.shared.push_feed(entry)
    if not result["valid"]:
        raise HTTPException(403, entry)
    return entry


@router.get("/agent/actions")
def api_agent_actions():
    return store.shared.feed()


@router.get("/status-lists/{number}", response_class=Response,
            responses={200: {"content": {"application/jose": {}}}})
def status_list(number: int, db: Session = Depends(get_db)):
    """Signed status list n. See app/statuslist.py for the format."""
    settle_due(db)
    if not statuslist.exists(db, number):
        raise HTTPException(404, "No such status list")
    return Response(
        statuslist.current(db, number),
        media_type="application/jose",
        headers={"Cache-Control": f"public, max-age={statuslist.MAX_AGE}"},
    )
