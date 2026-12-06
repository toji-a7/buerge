r"""Load test against a running stack. Not part of the test suite; needs `pip install locust`.

Run one user class at a time, e.g.

    locust -f tests/load/locustfile.py --host http://127.0.0.1:8010 \
        --headless -u 32 -r 32 -t 30s VerifyUser

Leave DEMO_MODE off, or the per-IP rate limits answer most requests with 429.
Results and setup: docs/demo-deploy.md#load-test.
"""
import base64
import hashlib
import json
import secrets
import time

from cryptography.hazmat.primitives.asymmetric import ed25519
from locust import HttpUser, between, constant, task

API = "/api/v1"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def account(client):
    h = client.post(f"{API}/humans", name="setup").json()
    headers = {"Authorization": f"Bearer {h['key']}"}
    client.post(f"{API}/humans/{h['id']}/pledge", json={"amount": 100}, headers=headers,
                name="setup")
    return h, headers


class IssueUser(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        self.h, self.headers = account(self.client)

    @task
    def issue(self):
        self.client.post(f"{API}/humans/{self.h['id']}/seals", json={"agent": "load", "days": 1},
                         headers=self.headers, name="issue seal")


class VerifyUser(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        h, headers = account(self.client)
        r = self.client.post(f"{API}/humans/{h['id']}/seals", json={"agent": "load", "days": 1},
                             headers=headers, name="setup")
        self.seal = r.json()["token"]

    @task
    def verify(self):
        self.client.post(f"{API}/verify", json={"token": self.seal}, name="verify seal")


class AgentUser(HttpUser):
    """A bound seal plus a fresh request signature per request: what a site would check."""

    wait_time = constant(0)

    def on_start(self):
        h, headers = account(self.client)
        self.key = ed25519.Ed25519PrivateKey.generate()
        public = b64(self.key.public_key().public_bytes_raw())
        r = self.client.post(f"{API}/humans/{h['id']}/seals",
                             json={"agent": "load", "days": 1, "agent_key": public},
                             headers=headers, name="setup")
        self.seal = r.json()["token"]
        self.jwk = {"kty": "OKP", "crv": "Ed25519", "x": public}
        # Proofs name the server's public address (PUBLIC_URL), whatever host we use.
        issuer = self.client.get(f"{API}/config", name="setup").json()["issuer"]
        self.url = issuer + f"{API}/agent/action"

    def proof(self):
        header = {"typ": "dpop+jwt", "alg": "EdDSA", "jwk": self.jwk}
        claims = {"jti": secrets.token_urlsafe(16), "htm": "POST", "htu": self.url,
                  "iat": int(time.time()),
                  "ath": b64(hashlib.sha256(self.seal.encode()).digest())}
        si = ".".join(b64(json.dumps(p, separators=(",", ":")).encode()) for p in (header, claims))
        return f"{si}.{b64(self.key.sign(si.encode()))}"

    @task
    def act(self):
        self.client.post(f"{API}/agent/action", json={"action": "load"},
                         headers={"Buerge-Seal": self.seal, "Buerge-Proof": self.proof()},
                         name="agent action (seal + proof)")


class StatusListUser(HttpUser):
    wait_time = constant(0)

    @task
    def status_list(self):
        self.client.get(f"{API}/status-lists/0", name="status list")


class VerifierTab(HttpUser):
    """An open verifier tab: polls reports, feed and audit log every 12 s."""

    wait_time = between(11, 13)

    @task
    def poll(self):
        self.client.get(f"{API}/reports?limit=20", name="tab: reports")
        self.client.get(f"{API}/agent/actions", name="tab: actions")
        self.client.get(f"{API}/audit?limit=30", name="tab: audit")
