from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import settings
from app.db import engine

from helpers import API, bearer


def test_seal_needs_pledge(flow):
    assert flow.issue(flow.human(pledge=0)).status_code == 409


def test_valid_seal_shows_every_check(flow):
    d = flow.verify(flow.seal(flow.human()))
    assert d["valid"] is True and d["state"] == "valid"
    assert d["reason"] == "Valid seal, backed by a pledge"
    assert d["signature"] == "hybrid Ed25519 + ML-DSA-65 (post-quantum)"
    assert d["pledge_status"] == "active"
    assert [(c["id"], c["ok"]) for c in d["checks"]] == [
        ("ed25519", True), ("ml_dsa_65", True), ("key", True), ("expiry", True),
        ("status", True), ("binding", None),
    ]
    assert "human_id" not in d


def test_account_key_is_needed(flow):
    h = flow.human()
    other = flow.human()
    url = f"{API}/humans/{h['id']}"
    assert flow.c.get(url).status_code == 401
    assert flow.c.get(url, headers=bearer(other)).status_code == 403
    assert flow.c.get(url, headers={"Authorization": "Bearer nope"}).status_code == 403
    assert flow.c.post(f"{url}/seals", json={"agent": "A"}, headers=bearer(other)).status_code \
        == 403
    assert flow.c.get(url, headers=bearer(h)).status_code == 200


def test_unchallenged_report_forfeits(flow, monkeypatch):
    monkeypatch.setattr(settings, "challenge_minutes", 0)
    h = flow.human(pledge=250)
    a, b = flow.seal(h, "A"), flow.seal(h, "B")
    rep = flow.reporter()

    r = flow.report(a, rep)
    assert r.status_code == 201, r.text
    # Window of zero: the next read settles it.
    assert flow.verify(a)["reason"] == "Seal blocked"
    other = flow.verify(b)
    assert other["valid"] is True and other["state"] == "unbacked"
    assert other["reason"] == "Valid seal, but no pledge left"
    assert flow.balance(rep) == 100 - 10 + 10 + 250
    report = flow.c.get(f"{API}/reports/{r.json()['id']}").json()
    assert report["status"] == "upheld" and report["resolution"] == "unchallenged"
    assert report["pledge_forfeited"] == 250
    assert "human_id" not in report and "reporter_id" not in report


def test_report_freezes_and_dispute_can_reject(flow):
    h = flow.human()
    token = flow.seal(h)
    rep = flow.reporter()
    report = flow.report(token, rep).json()
    assert report["status"] == "open"

    d = flow.verify(token)
    assert d["valid"] is True and d["state"] == "frozen"
    assert d["report"]["status"] == "open"
    status = next(c for c in d["checks"] if c["id"] == "status")
    assert status["detail"] == "pledge frozen" and status["deadline"] == report["deadline"]
    assert flow.human_state(h)["pledge_status"] == "frozen"
    # Frozen means frozen: no deposits, no new seals.
    url = f"{API}/humans/{h['id']}"
    assert flow.c.post(f"{url}/pledge", json={"amount": 5}, headers=bearer(h)).status_code == 409
    assert flow.issue(h).status_code == 409
    # A second report on the same seal can't stack up.
    assert flow.report(token, rep).status_code == 409

    stranger = flow.human(pledge=0)
    assert flow.dispute(report["id"], stranger).status_code == 403
    assert flow.c.post(f"{API}/reports/{report['id']}/dispute").status_code == 401
    assert flow.dispute(report["id"], h).json()["status"] == "disputed"

    done = flow.resolve(report["id"], "rejected").json()
    assert done["status"] == "rejected"
    assert flow.balance(rep) == 90  # bond lost
    state = flow.human_state(h)
    assert state["pledge_status"] == "active" and state["pledge_amount"] == 100
    assert flow.verify(token)["reason"] == "Valid seal, backed by a pledge"


def test_dispute_upheld(flow):
    h = flow.human(pledge=40)
    token = flow.seal(h)
    rid = flow.report(token, flow.reporter()).json()["id"]
    flow.dispute(rid, h)
    done = flow.resolve(rid, "upheld").json()
    assert done["status"] == "upheld" and done["payout"] == 50
    assert flow.verify(token)["valid"] is False


def test_resolve_needs_dispute(flow):
    rid = flow.report(flow.seal(flow.human()), flow.reporter()).json()["id"]
    assert flow.resolve(rid, "upheld").status_code == 409


def test_bond_must_be_affordable(flow, monkeypatch):
    monkeypatch.setattr(settings, "report_bond", settings.reporter_start_balance + 1)
    assert flow.report(flow.seal(flow.human()), flow.reporter()).status_code == 409


def test_report_by_seal_id(flow):
    h = flow.human()
    seal_id = flow.issue(h, "A").json()["seal_id"]
    rep = flow.reporter()
    r = flow.c.post(f"{API}/reports", json={"seal_id": seal_id, "reason": "spam"},
                    headers=bearer(rep))
    assert r.status_code == 201, r.text
    assert r.json()["seal_id"] == seal_id
    # Not both, not neither; and only with a reporter key.
    both = {"seal_id": seal_id, "token": "x"}
    assert flow.c.post(f"{API}/reports", json=both, headers=bearer(rep)).status_code == 422
    assert flow.c.post(f"{API}/reports", json={}, headers=bearer(rep)).status_code == 422
    assert flow.c.post(f"{API}/reports", json={"seal_id": seal_id}).status_code == 401


def test_seal_state_by_id(flow):
    seal_id = flow.issue(flow.human(), "A").json()["seal_id"]
    d = flow.c.get(f"{API}/seals/{seal_id}").json()
    assert d["valid"] is True and d["agent"] == "A"
    assert d["checks"][0] == {"id": "signatures", "label": "Signatures", "ok": None,
                              "detail": "not checked, only the seal ID was given"}


def test_audit_chain(flow, monkeypatch):
    monkeypatch.setattr(settings, "challenge_minutes", 0)
    token = flow.seal(flow.human())
    flow.report(token, flow.reporter())
    flow.verify(token)
    log = flow.c.get(f"{API}/audit").json()
    events = [e["event"] for e in reversed(log["entries"])]
    assert events == [
        "human_created", "pledge_deposited", "seal_issued",
        "reporter_created", "report_filed", "report_upheld",
    ]
    assert log["chain"]["valid"] is True and log["chain"]["entries"] == 6
    entries = list(reversed(log["entries"]))
    assert all(b["prev_hash"] == a["hash"] for a, b in zip(entries, entries[1:], strict=False))


def test_audit_log_is_append_only(flow):
    flow.human()
    for sql in ["UPDATE audit_log SET event = 'x'", "DELETE FROM audit_log"]:
        try:
            with engine.begin() as conn:
                conn.execute(text(sql))
        except DBAPIError as e:
            assert "append-only" in str(e)
        else:
            raise AssertionError(f"{sql} went through")


def _tamper(sql):
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        conn.execute(text(sql))
        conn.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))


def test_tampering_breaks_the_chain(flow):
    flow.human()
    flow.human()
    _tamper("UPDATE audit_log SET data = '{\"human\": \"someone\"}' WHERE id = 1")
    chain = flow.c.get(f"{API}/audit/verify").json()
    assert chain == {"valid": False, "entries": 0, "broken_at": 1}


def test_chain_check_is_incremental(flow):
    flow.human(pledge=0)
    first = flow.c.get(f"{API}/audit").json()["chain"]
    assert first["valid"] is True and first["entries"] == 1
    # An entry already passed isn't read again by the cheap check ...
    _tamper("UPDATE audit_log SET data = '{\"human\": \"someone\"}' WHERE id = 1")
    flow.human(pledge=0)
    second = flow.c.get(f"{API}/audit").json()["chain"]
    assert second["valid"] is True and second["entries"] == 2
    # ... only the full check finds it.
    assert flow.c.get(f"{API}/audit/verify").json()["valid"] is False


def test_incremental_check_catches_a_bad_new_entry(flow):
    flow.human(pledge=0)
    assert flow.c.get(f"{API}/audit").json()["chain"]["valid"] is True
    flow.human(pledge=0)
    _tamper("UPDATE audit_log SET event = 'forged' WHERE id = 2")
    assert flow.c.get(f"{API}/audit").json()["chain"] == {
        "valid": False, "entries": 1, "broken_at": 2,
    }


def test_full_check_is_rate_limited_in_demo(flow, demo_mode):
    codes = [flow.c.get(f"{API}/audit/verify").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
