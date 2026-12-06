"""Append-only audit log with a hash chain.

Every entry stores the hash of the entry before it, and its own hash covers that
link. Changing or removing an old entry breaks every hash after it, which
/api/v1/audit/verify finds. A database trigger also refuses UPDATE and DELETE.

Checking the whole chain is O(n), and the verifier page shows the chain state
on every refresh. So the page gets chain_status(), which remembers the last
entry it checked and only walks the entries after it. That notices anything
appended in a broken way, but not a later change to an entry it has already
passed; that's what the full check (verify_chain) is for.

This shows the idea; it does not stop the operator. Whoever runs the database
can rewrite the whole chain. A real version would publish the latest hash
somewhere the operator doesn't control.
"""
import hashlib
import json
import threading
from datetime import UTC, datetime

from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from .models import AuditEntry

GENESIS = "0" * 64
# Arbitrary number. Appends take this lock so two transactions can't both
# chain onto the same previous entry.
_LOCK = 7_402_114

_GUARD = """
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only';
END $$;
CREATE OR REPLACE TRIGGER audit_log_append_only
  BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();
"""


def install_guard(engine: Engine) -> None:
    # TRUNCATE is still allowed on purpose: the public demo wipes everything daily.
    with engine.begin() as conn:
        conn.execute(text(_GUARD))


def _digest(prev: str, at: datetime, event: str, data: dict) -> str:
    body = json.dumps(
        {
            "prev": prev,
            "at": at.astimezone(UTC).isoformat(timespec="microseconds"),
            "event": event,
            "data": data,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def append(db: Session, event: str, **data) -> AuditEntry:
    """Adds an entry inside the caller's transaction. The caller commits.

    Values should be strings or ints: they go through JSONB and back, and
    floats wouldn't hash the same afterwards.
    """
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK})
    last = db.scalar(select(AuditEntry).order_by(AuditEntry.id.desc()).limit(1))
    prev = last.hash if last else GENESIS
    at = datetime.now(UTC)
    entry = AuditEntry(
        at=at, event=event, data=data, prev_hash=prev, hash=_digest(prev, at, event, data)
    )
    db.add(entry)
    return entry


def _walk(db: Session, after_id: int, prev: str, count: int) -> tuple[dict, int]:
    """Checks the entries after `after_id`, chaining on from `prev`."""
    last_id = after_id
    entries = db.scalars(
        select(AuditEntry).where(AuditEntry.id > after_id).order_by(AuditEntry.id)
        .execution_options(yield_per=1000)
    )
    for entry in entries:
        if entry.prev_hash != prev or entry.hash != _digest(
            prev, entry.at, entry.event, entry.data
        ):
            return {"valid": False, "entries": count, "broken_at": entry.id}, last_id
        prev = entry.hash
        last_id = entry.id
        count += 1
    return {"valid": True, "entries": count, "head": prev}, last_id


# The last point chain_status() got to: (entry id, its hash, entries up to it).
# One walk at a time: when many pages ask at once, the first one walks and the
# others only look at what came after it, instead of all walking the whole log.
_lock = threading.Lock()
_checked = (0, GENESIS, 0)


def forget() -> None:
    global _checked
    with _lock:
        _checked = (0, GENESIS, 0)


def verify_chain(db: Session) -> dict:
    """The full check, from the first entry on."""
    return _walk(db, 0, GENESIS, 0)[0]


def chain_status(db: Session) -> dict:
    """The incremental check: only entries newer than the last one checked."""
    global _checked
    with _lock:
        last_id, last_hash, count = _checked
        # If the entry we stopped at is gone or different (the demo reset
        # empties the table), start over.
        if last_id:
            stored = db.scalar(select(AuditEntry.hash).where(AuditEntry.id == last_id))
            if stored != last_hash:
                last_id, last_hash, count = 0, GENESIS, 0
        result, new_last_id = _walk(db, last_id, last_hash, count)
        if result["valid"]:
            _checked = (new_last_id, result["head"], result["entries"])
        return result


def entry_out(e: AuditEntry) -> dict:
    return {
        "id": e.id,
        "at": e.at.isoformat(),
        "event": e.event,
        "data": e.data,
        "prev_hash": e.prev_hash,
        "hash": e.hash,
    }
