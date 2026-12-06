"""Key list, status lists, bound seals with request signatures, the offline verifier."""
import importlib.util
import secrets
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from app import jws, statuslist
from app.config import settings
from app.proof import make_proof
from app.seal import decode_seal

from helpers import API

ACTION_URL = f"http://testserver{API}/agent/action"
ROOT = Path(__file__).resolve().parent.parent


def agent_key():
    key = ed25519.Ed25519PrivateKey.generate()
    return key, jws.b64(key.public_key().public_bytes_raw())


def act(flow, seal, proof=None, action="Order"):
    headers = {"Buerge-Seal": seal}
    if proof:
        headers["Buerge-Proof"] = proof
    return flow.c.post(f"{API}/agent/action", json={"action": action}, headers=headers)


def fresh_proof(key, seal, url=ACTION_URL, **kw):
    return make_proof(key, seal, "POST", url, jti=secrets.token_urlsafe(12), **kw)


# -- the actions feed ----------------------------------------------------------


def test_feed_never_shows_seals(flow):
    seal = flow.seal(flow.human(), agent="Helper")
    assert act(flow, seal).status_code == 200
    assert flow.c.post(f"{API}/agent/action", json={"action": "x"}).status_code == 403
    r = flow.c.get(f"{API}/agent/actions")
    feed = r.json()
    assert [a["accepted"] for a in feed] == [False, True]
    assert set(feed[1]) == {"time", "action", "agent", "seal_id", "accepted", "reason", "bound"}
    assert feed[1]["seal_id"] == decode_seal(seal)["sid"]
    # Not the seal, and not any of its signature parts either.
    assert all(part not in r.text for part in seal.split("."))


# -- status lists --------------------------------------------------------------


def read_list(flow, number=0):
    r = flow.c.get(f"{API}/status-lists/{number}")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/jose"
    assert r.headers["cache-control"] == "public, max-age=60"
    payload = jws.verify(r.text, statuslist.TYP).payload
    return payload, statuslist.decode(payload["encodedList"])


def entry_of(bits, seal):
    return statuslist.entry(bits, decode_seal(seal)["status"]["idx"])


def test_status_list_tracks_every_state(flow, monkeypatch):
    rich, poor = flow.human(pledge=50), flow.human(pledge=50)
    valid = flow.seal(rich)
    frozen = flow.seal(poor, "frozen")
    rep = flow.reporter()

    payload, bits = read_list(flow)
    assert payload["iss"] == "http://testserver"
    assert payload["sub"] == "http://testserver/api/v1/status-lists/0"
    assert payload["exp"] - payload["iat"] == statuslist.LIFETIME
    assert payload["statusSize"] == 2 and len(payload["statusMessage"]) == 4
    assert len(bits) == statuslist.LIST_SIZE * 2 // 8
    assert entry_of(bits, valid) == entry_of(bits, frozen) == statuslist.VALID

    assert flow.report(frozen, rep).status_code == 201
    _, bits = read_list(flow)
    assert entry_of(bits, frozen) == statuslist.FROZEN
    assert entry_of(bits, valid) == statuslist.VALID

    # A report nobody objects to in time: that seal is blocked, and the
    # human's other seals lose their backing.
    monkeypatch.setattr(settings, "challenge_minutes", 0)
    second = flow.seal(rich, "second")
    assert flow.report(second, rep).status_code == 201
    _, bits = read_list(flow)
    assert entry_of(bits, second) == statuslist.VOID
    assert entry_of(bits, valid) == statuslist.UNBACKED
    assert entry_of(bits, frozen) == statuslist.FROZEN  # its report is still open
    # Positions nobody holds read as void, so unknown seals fail closed.
    assert statuslist.entry(bits, statuslist.LIST_SIZE - 1) == statuslist.VOID


def test_status_list_signature_is_checked(flow):
    flow.seal(flow.human())
    token = flow.c.get(f"{API}/status-lists/0").text
    head, payload, ed_sig, pq_sig = token.split(".")
    with pytest.raises(jws.Invalid):
        jws.verify(f"{head}.{payload}.{ed_sig}.{ed_sig}", statuslist.TYP)
    # A seal is not a status list, even though both are signed by the same key.
    with pytest.raises(jws.Invalid):
        jws.verify(flow.seal(flow.human()), statuslist.TYP)


def test_unknown_status_list(flow):
    assert flow.c.get(f"{API}/status-lists/3").status_code == 404
    assert flow.c.get(f"{API}/status-lists/-1").status_code == 404


def test_status_list_bit_order():
    # W3C order: entry 0 is the leftmost pair of bits in the first byte.
    bits = statuslist.decode(statuslist.encode({0: 3, 1: 1, 5: 2}))
    assert bits[0] == 0b11010000 and bits[1] == 0b00100000
    assert [statuslist.entry(bits, i) for i in range(6)] == [3, 1, 0, 0, 0, 2]


# -- bound seals ---------------------------------------------------------------


def test_bound_seal_needs_the_agents_signature(flow):
    key, public = agent_key()
    seal = flow.seal(flow.human(), agent="Bound", agent_key=public)
    assert "cnf" in decode_seal(seal)
    check = flow.verify(seal)
    assert check["bound"] is True
    assert next(c for c in check["checks"] if c["id"] == "binding")["ok"] is True

    refused = act(flow, seal)
    assert refused.status_code == 403
    assert refused.json()["detail"]["reason"].startswith("Request signature: missing")

    proof = fresh_proof(key, seal)
    ok = act(flow, seal, proof)
    assert ok.status_code == 200, ok.text
    assert ok.json()["bound"] is True

    replay = act(flow, seal, proof)
    assert replay.status_code == 403
    assert replay.json()["detail"]["reason"] == "Request signature: already used (replay)"


@pytest.mark.parametrize("problem, expected", [
    ("other key", "signed with a different key than the seal names"),
    ("other url", "made for another URL"),
    ("other seal", "made for another seal"),
    ("too old", "too old or from the future"),
    ("garbage", "malformed"),
])
def test_bad_request_signatures(flow, problem, expected):
    key, public = agent_key()
    human = flow.human()
    seal = flow.seal(human, agent_key=public)
    if problem == "other key":
        proof = fresh_proof(ed25519.Ed25519PrivateKey.generate(), seal)
    elif problem == "other url":
        proof = fresh_proof(key, seal, url="http://testserver/api/v1/verify")
    elif problem == "other seal":
        proof = fresh_proof(key, flow.seal(human, agent_key=public))
    elif problem == "too old":
        proof = fresh_proof(key, seal, iat=int(time.time()) - 120)
    else:
        proof = "a.b.c"
    r = act(flow, seal, proof)
    assert r.status_code == 403
    assert r.json()["detail"]["reason"] == f"Request signature: {expected}"


def test_proof_is_checked_against_our_own_address(flow):
    """A proof made for another site doesn't pass here, even if the Host header claims it."""
    key, public = agent_key()
    seal = flow.seal(flow.human(), agent_key=public)
    elsewhere = "http://shop.example/api/v1/agent/action"
    forged = {"Buerge-Seal": seal, "Buerge-Proof": fresh_proof(key, seal, url=elsewhere),
              "Host": "shop.example"}
    r = flow.c.post(elsewhere, json={"action": "Order"}, headers=forged)
    assert r.status_code == 403
    assert r.json()["detail"]["reason"] == "Request signature: made for another URL"

    # And the other way round: a proof for our address passes whatever the Host header says.
    honest = {**forged, "Buerge-Proof": fresh_proof(key, seal)}
    r = flow.c.post(elsewhere, json={"action": "Order"}, headers=honest)
    assert r.status_code == 200, r.text


def test_unbound_seal_is_a_bearer_seal(flow):
    r = act(flow, flow.seal(flow.human()))
    assert r.status_code == 200
    assert r.json()["bound"] is False
    assert r.json()["reason"].endswith("(bearer seal, not bound to the agent)")


@pytest.mark.parametrize("bad", ["abc", "AAAA", "x" * 43 + "!"])
def test_bad_agent_key_is_refused(flow, bad):
    assert flow.issue(flow.human(), agent_key=bad).status_code == 422


# -- the offline verifier ------------------------------------------------------


def load_example():
    spec = importlib.util.spec_from_file_location(
        "verify_offline", ROOT / "examples" / "verify_offline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_offline_verifier(flow):
    offline = load_example()
    fetched = []

    def get(url):
        fetched.append(url)
        r = flow.c.get(url)
        assert r.status_code == 200, url
        return r.content

    key, public = agent_key()
    human = flow.human()
    bound = flow.seal(human, agent="Bound", agent_key=public)
    plain = flow.seal(human, agent="Plain")

    verifier = offline.Verifier("http://testserver", get=get)
    result = verifier.check_seal(bound)
    assert result["valid"] is True and result["state"] == "valid"
    assert result["steps"][:2] == ["Ed25519 signature", "ML-DSA-65 signature"]
    assert fetched == ["http://testserver/.well-known/buerge-keys.json",
                       "http://testserver/api/v1/status-lists/0"]

    # The second seal is checked from what it already has: no further requests.
    assert verifier.check_seal(plain)["valid"] is True
    assert len(fetched) == 2

    jkt = result["claims"]["cnf"]["jkt"]
    proof = fresh_proof(key, bound)
    verifier.check_proof(proof, bound, jkt, "POST", ACTION_URL)
    with pytest.raises(offline.Failed, match="used before"):
        verifier.check_proof(proof, bound, jkt, "POST", ACTION_URL)
    with pytest.raises(offline.Failed, match="another seal"):
        verifier.check_proof(fresh_proof(key, bound), plain, jkt, "POST", ACTION_URL)


def test_offline_verifier_refuses_what_it_should(flow, monkeypatch):
    offline = load_example()

    def get(url):
        return flow.c.get(url).content

    human = flow.human()
    seal = flow.seal(human)
    head, payload, ed_sig, pq_sig = seal.split(".")
    other = flow.seal(human).split(".")

    with pytest.raises(offline.Failed, match="ml_dsa_65 signature"):
        offline.Verifier("http://testserver", get=get).check_seal(
            f"{head}.{payload}.{ed_sig}.{other[3]}")
    with pytest.raises(offline.Failed, match="not by https://elsewhere"):
        offline.Verifier("https://elsewhere", get=get).check_seal(seal)
    with pytest.raises(offline.Failed, match="header"):
        offline.Verifier("http://testserver", scheme="classic", get=get).check_seal(seal)

    # A frozen pledge shows up once the verifier fetches a fresh list.
    flow.report(seal, flow.reporter())
    result = offline.Verifier("http://testserver", get=get).check_seal(seal)
    assert result["valid"] is True and result["state"] == "pledge frozen"
