"""Tests run against a real PostgreSQL (the audit log and the locking need it).

    docker run -d --name buerge-testdb -p 127.0.0.1:55432:5432 \
        -e POSTGRES_USER=buerge -e POSTGRES_PASSWORD=test -e POSTGRES_DB=buerge_test \
        postgres:16-alpine
    pytest

Point TEST_DATABASE_URL somewhere else if you need to. The tests empty every
table they touch, so never point it at data you care about.
"""
import os
import tempfile

os.environ["DATABASE_URL"] = os.getenv(
    "TEST_DATABASE_URL", "postgresql+psycopg://buerge:test@127.0.0.1:55432/buerge_test"
)
os.environ["SEAL_KEY_DIR"] = tempfile.mkdtemp(prefix="buerge-keys-")
os.environ["DEMO_RESET_UTC"] = ""
# What TestClient requests look like, so seals and request signatures match.
os.environ["PUBLIC_URL"] = "http://testserver"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import audit, limits, reports, stats, statuslist  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.demo import TABLES  # noqa: E402
from app.main import app  # noqa: E402

from helpers import API, bearer  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def fresh_schema():
    # No migrations: start every test run from the current models.
    Base.metadata.drop_all(engine)


@pytest.fixture
def client():
    with TestClient(app) as c:
        with engine.begin() as conn:
            conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
            conn.execute(text("TRUNCATE daily_count"))
        limits.clear()
        stats.clear()
        statuslist.invalidate()
        audit.forget()
        reports.forget_full_check()
        yield c


@pytest.fixture
def demo_mode(monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", True)


class Flow:
    """Small helpers so the tests read like the user story.

    Accounts are dicts with "id" and "key", as the API returns them.
    """

    def __init__(self, client):
        self.c = client

    def human(self, pledge=100):
        r = self.c.post(f"{API}/humans")
        assert r.status_code == 201, r.text
        h = r.json()
        if pledge:
            r = self.c.post(f"{API}/humans/{h['id']}/pledge", json={"amount": pledge},
                            headers=bearer(h))
            assert r.status_code == 200, r.text
        return h

    def issue(self, human, agent="Agent", days=1, agent_key=None):
        body = {"agent": agent, "days": days}
        if agent_key:
            body["agent_key"] = agent_key
        return self.c.post(f"{API}/humans/{human['id']}/seals", json=body, headers=bearer(human))

    def seal(self, human, agent="Agent", days=1, agent_key=None):
        r = self.issue(human, agent, days, agent_key)
        assert r.status_code == 201, r.text
        return r.json()["token"]

    def reporter(self):
        r = self.c.post(f"{API}/reporters", json={"name": "Shop"})
        assert r.status_code == 201, r.text
        return r.json()

    def verify(self, token):
        return self.c.post(f"{API}/verify", json={"token": token}).json()

    def report(self, token, reporter, reason="spam"):
        return self.c.post(
            f"{API}/reports", json={"token": token, "reason": reason}, headers=bearer(reporter)
        )

    def dispute(self, report_id, human):
        return self.c.post(f"{API}/reports/{report_id}/dispute", headers=bearer(human))

    def resolve(self, report_id, outcome):
        return self.c.post(f"{API}/reports/{report_id}/resolve", json={"outcome": outcome})

    def human_state(self, human):
        return self.c.get(f"{API}/humans/{human['id']}", headers=bearer(human)).json()

    def balance(self, reporter):
        r = self.c.get(f"{API}/reporters/{reporter['id']}", headers=bearer(reporter))
        return r.json()["balance"]


@pytest.fixture
def flow(client):
    return Flow(client)
