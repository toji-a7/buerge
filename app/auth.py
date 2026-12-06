"""Account keys for humans and reporters.

Creating an account returns a random key, once. The database keeps only its
SHA-256 (the key is 32 random bytes, so a fast hash is enough). Calls that act
for an account send `Authorization: Bearer <key>`.

Account IDs alone are not secrets: they show up in report lists and the
feed. Before account keys, knowing a human's ID was enough to issue seals
on their pledge.
"""
import hashlib
import hmac
import secrets

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Human, Reporter

bearer = HTTPBearer(auto_error=False, description="The account key from creating the account")


def new_key() -> tuple[str, str]:
    key = secrets.token_urlsafe(32)
    return key, key_hash(key)


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def account_key(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> str:
    if credentials is None:
        raise HTTPException(401, "Send the account key as Authorization: Bearer <key>",
                            {"WWW-Authenticate": "Bearer"})
    return credentials.credentials


def check(account: Human | Reporter, key: str) -> None:
    if not hmac.compare_digest(account.key_hash, key_hash(key)):
        raise HTTPException(403, "Wrong account key")


def human_by_key(db: Session, key: str) -> Human:
    human = db.scalar(select(Human).where(Human.key_hash == key_hash(key)))
    if human is None:
        raise HTTPException(403, "Wrong account key")
    return human


def reporter_by_key(db: Session, key: str) -> Reporter:
    reporter = db.scalar(select(Reporter).where(Reporter.key_hash == key_hash(key)))
    if reporter is None:
        raise HTTPException(403, "Wrong account key")
    return reporter
