"""Issuing and checking seals.

A seal is a token in the envelope from jws.py (typ "buerge-seal") with these
claims:

    iss     the issuer's public URL; keys are at {iss}/.well-known/buerge-keys.json
    sid     seal ID
    agent   the agent's name, as the human gave it
    iat     issued at, exp: expires at (Unix seconds)
    status  {"idx": n, "uri": "..."}: the seal's entry in a status list (statuslist.py)
    cnf     {"jkt": "..."}: only on a bound seal, the thumbprint of the agent's
            own key (RFC 7800 confirmation, as in DPoP). See proof.py.

There is no `sub`: a verifier doesn't need to know which human stands behind
a seal, and leaving it out means two sites can't tell that two agents belong
to the same person. The issuer can still link every seal to its human through
the database. Making that impossible is the anonymous-proof part of the
roadmap, not something signatures can fix.
"""
import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from . import jws
from .config import settings
from .jws import LABELS, SCHEMES  # noqa: F401  (re-exported for callers)
from .models import Seal
from .statuslist import status_ref

TYP = "buerge-seal"
REQUIRED_CLAIMS = ("iss", "sid", "agent", "iat", "exp", "status")
InvalidSeal = jws.Invalid

CHECK_LABELS = {
    "ed25519": "Ed25519 signature",
    "ml_dsa_65": "ML-DSA-65 signature (post-quantum)",
}


def issue_seal(
    seal_id, agent: str, valid_until: datetime, status_index: int,
    jkt: str | None = None, scheme: str | None = None,
) -> str:
    claims = {
        "iss": settings.public_url,
        "sid": str(seal_id),
        "agent": agent,
        "iat": int(datetime.now(UTC).timestamp()),
        "exp": int(valid_until.timestamp()),
        "status": status_ref(status_index),
    }
    if jkt:
        claims["cnf"] = {"jkt": jkt}
    return jws.sign(claims, TYP, scheme)


def _claims_problem(claims: dict) -> str | None:
    if any(c not in claims for c in REQUIRED_CLAIMS):
        return "missing claim"
    if claims["iss"] != settings.public_url:
        return "wrong issuer"
    if not isinstance(claims["exp"], int) or not isinstance(claims["iat"], int):
        return "malformed claims"
    status = claims["status"]
    if not (isinstance(status, dict) and isinstance(status.get("idx"), int)
            and isinstance(status.get("uri"), str)):
        return "malformed status claim"
    cnf = claims.get("cnf")
    if cnf is not None and not (isinstance(cnf, dict) and isinstance(cnf.get("jkt"), str)):
        return "malformed cnf claim"
    return None


def inspect_seal(token: str, scheme: str | None = None) -> tuple[dict | None, list[dict], str]:
    """Checks a seal step by step for display.

    Returns (claims, checks, error). `claims` is only set if everything held,
    `error` is empty then. `checks` lists what was checked, in order, and stops
    at the first failure. Expiry and status are left to the caller, which also
    looks at the database.
    """
    try:
        parsed = jws.parse(token, TYP, scheme)
    except InvalidSeal as e:
        check = {"id": "format", "label": "Seal format", "ok": False, "detail": str(e)}
        return None, [check], str(e)
    kid = parsed.header["kid"]
    if parsed.key is None:
        check = {"id": "key", "label": "Issuer key", "ok": False, "detail": f"unknown: {kid}"}
        return None, [check], "unknown key"
    checks = []
    for alg, ok in jws.check_signatures(parsed, scheme).items():
        checks.append({"id": alg, "label": CHECK_LABELS[alg], "ok": ok})
        if not ok:
            return None, checks, "bad signature"
    detail = kid if parsed.key.status == "active" else f"{kid} (verify-only)"
    checks.append({"id": "key", "label": "Issuer key", "ok": True, "detail": detail})
    problem = _claims_problem(parsed.payload)
    if problem:
        checks.append({"id": "claims", "label": "Claims", "ok": False, "detail": problem})
        return None, checks, problem
    return parsed.payload, checks, ""


def decode_seal(token: str, scheme: str | None = None) -> dict:
    """Checks signatures and claims and returns the claims, or raises InvalidSeal.

    Like inspect_seal, it does not look at expiry: a seal can verify perfectly
    and still be expired or blocked.
    """
    claims, _, error = inspect_seal(token, scheme)
    if claims is None:
        raise InvalidSeal(error)
    return claims


def load_seal(db: Session, token: str) -> tuple[dict | None, Seal | None, str | None]:
    """Returns (claims, seal, error). Only one of seal and error is set."""
    try:
        claims = decode_seal(token)
    except InvalidSeal as e:
        return None, None, f"Invalid seal ({e})"
    try:
        seal = db.get(Seal, uuid.UUID(str(claims["sid"])))
    except ValueError:
        seal = None
    if seal is None:
        return claims, None, "Unknown seal"
    return claims, seal, None
