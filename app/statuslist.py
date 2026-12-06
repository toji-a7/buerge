"""Status lists: the state of every seal in one small, signed, cacheable file.

Modelled on the W3C Bitstring Status List. Every seal gets a position (its
status index) when it is issued, and its seal says where to look:
{"idx": position in the list, "uri": URL of the list}. Each entry is 2 bits:

    0  void      no valid seal here: never issued, blocked, or wiped by a demo reset
    1  valid     backed by a pledge
    2  frozen    still valid, but a report is running and the pledge is frozen
    3  unbacked  still valid, but the human has no pledge left

Zero means void so that anything the list doesn't know about fails closed.
Expiry isn't in the list; it's in the seal.

A list holds 131,072 entries (the spec's minimum, so one entry doesn't stand
out), 32 KB before compression and a few hundred bytes after, as long as most
entries look alike. Seals get their position from a sequence, so list n holds
positions n * 131072 to (n + 1) * 131072 - 1 and a new list starts when one is full.

The list is the payload of a token in the same envelope as seals (typ
"buerge-status-list"), signed with the issuer key, valid for five minutes, and
served with a cache time of 60 seconds. A verifier that has fetched it checks
seals without asking Bürge, so Bürge doesn't learn who checks which seal, and
the file can sit behind a CDN.
"""
import base64
import gzip
import threading
import time
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import jws
from .config import settings
from .models import ACTIVE_REPORT, Human, HumanStatus, Report, Seal, SealStatus

TYP = "buerge-status-list"
LIST_SIZE = 131_072
BITS = 2
VOID, VALID, FROZEN, UNBACKED = 0, 1, 2, 3
MESSAGES = {VOID: "void", VALID: "valid", FROZEN: "pledge frozen", UNBACKED: "no pledge left"}
LIFETIME = 300  # seconds a signed list is valid
MAX_AGE = 60  # seconds caches may keep it
# The server rebuilds a list at most this often, unless something changed.
REBUILD_AFTER = 10

_lock = threading.Lock()
_cache: dict[int, tuple[float, str]] = {}


def status_ref(index: int) -> dict:
    number, idx = divmod(index, LIST_SIZE)
    return {"idx": idx, "uri": f"{settings.public_url}/api/v1/status-lists/{number}"}


def seal_state(seal: Seal, human: Human, frozen: bool) -> int:
    if seal.status != SealStatus.valid or human.status != HumanStatus.ok:
        return VOID
    if frozen:
        return FROZEN
    if not human.pledge_amount or human.pledge_amount <= 0:
        return UNBACKED
    return VALID


def encode(states: dict[int, int]) -> str:
    """Bit order as in the W3C spec: entry 0 sits in the leftmost bits of byte 0."""
    bits = bytearray(LIST_SIZE * BITS // 8)
    per_byte = 8 // BITS
    for idx, state in states.items():
        shift = 8 - BITS * (idx % per_byte + 1)
        bits[idx // per_byte] |= state << shift
    # mtime=0 so the same states always give the same bytes.
    packed = gzip.compress(bytes(bits), mtime=0)
    # "u" is the multibase prefix for base64url without padding.
    return "u" + base64.urlsafe_b64encode(packed).rstrip(b"=").decode()


def decode(encoded: str) -> bytes:
    if not encoded.startswith("u"):
        raise ValueError("expected multibase base64url")
    data = encoded[1:]
    return gzip.decompress(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))


def entry(bits: bytes, idx: int) -> int:
    per_byte = 8 // BITS
    shift = 8 - BITS * (idx % per_byte + 1)
    return (bits[idx // per_byte] >> shift) & (2**BITS - 1)


def states(db: Session, number: int) -> dict[int, int]:
    start = number * LIST_SIZE
    frozen = set(
        db.scalars(select(Report.human_id).where(Report.status.in_(ACTIVE_REPORT)))
    )
    rows = db.execute(
        select(Seal, Human)
        .join(Human, Seal.human_id == Human.id)
        .where(Seal.status_index >= start, Seal.status_index < start + LIST_SIZE)
    )
    return {
        seal.status_index - start: seal_state(seal, human, human.id in frozen)
        for seal, human in rows
    }


def build(db: Session, number: int) -> str:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "iss": settings.public_url,
        "sub": status_ref(number * LIST_SIZE)["uri"],
        "iat": now,
        "exp": now + LIFETIME,
        "ttl": MAX_AGE * 1000,  # milliseconds, as in the W3C spec
        "statusPurpose": "message",
        "statusSize": BITS,
        "statusMessage": [
            {"status": hex(value), "message": message} for value, message in MESSAGES.items()
        ],
        "encodedList": encode(states(db, number)),
    }
    return jws.sign(payload, TYP)


def invalidate() -> None:
    """Called after anything that changes a seal's state."""
    with _lock:
        _cache.clear()


def current(db: Session, number: int) -> str:
    with _lock:
        cached = _cache.get(number)
        if cached and time.monotonic() - cached[0] < REBUILD_AFTER:
            return cached[1]
        token = build(db, number)
        _cache[number] = (time.monotonic(), token)
        return token


def exists(db: Session, number: int) -> bool:
    highest = db.scalar(select(func.max(Seal.status_index)))
    return 0 <= number <= (highest or 0) // LIST_SIZE
