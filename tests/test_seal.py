import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

from app import jws
from app.keys import SigningKey, get_keyring
from app.seal import InvalidSeal, decode_seal, inspect_seal, issue_seal

UNTIL = datetime.now(UTC) + timedelta(days=1)


def make(scheme, jkt=None):
    return issue_seal(uuid.uuid4(), "Bot", UNTIL, 7, jkt=jkt, scheme=scheme)


def part(token, n):
    data = token.split(".")[n]
    return json.loads(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))


@pytest.mark.parametrize("scheme", ["hybrid", "classic", "pq-only"])
def test_roundtrip(scheme):
    claims = decode_seal(make(scheme), scheme=scheme)
    assert claims["agent"] == "Bot"
    assert claims["iss"] == "http://testserver"
    assert claims["status"] == {"idx": 7, "uri": "http://testserver/api/v1/status-lists/0"}
    assert "sub" not in claims and "cnf" not in claims


def test_header_has_version_and_kid():
    header = part(make("hybrid"), 0)
    assert header == {"alg": "EdDSA", "pq": "ML-DSA-65", "kid": get_keyring().active.kid,
                      "typ": "buerge-seal", "ver": 1}


def test_bound_seal_carries_cnf():
    assert decode_seal(make("hybrid", jkt="abc"))["cnf"] == {"jkt": "abc"}


def test_hybrid_has_both_signatures():
    parts = make("hybrid").split(".")
    assert len(parts) == 4
    # ML-DSA-65 signatures are 3309 bytes; that is most of the token.
    assert len(base64.urlsafe_b64decode(parts[3] + "==")) == 3309


def test_hybrid_needs_both_signatures():
    token = make("hybrid")
    head, payload, ed_sig, pq_sig = token.split(".")
    with pytest.raises(InvalidSeal):
        # Stripped down to the classic part: must not pass on a hybrid server.
        decode_seal(f"{head}.{payload}.{ed_sig}", scheme="hybrid")
    other = make("hybrid").split(".")
    with pytest.raises(InvalidSeal, match="bad signature"):
        decode_seal(f"{head}.{payload}.{ed_sig}.{other[3]}", scheme="hybrid")
    with pytest.raises(InvalidSeal, match="bad signature"):
        decode_seal(f"{head}.{payload}.{other[2]}.{pq_sig}", scheme="hybrid")


def test_inspect_says_which_signature_failed():
    head, payload, ed_sig, _ = make("hybrid").split(".")
    other = make("hybrid").split(".")
    _, checks, error = inspect_seal(f"{head}.{payload}.{ed_sig}.{other[3]}", scheme="hybrid")
    assert error == "bad signature"
    assert [(c["id"], c["ok"]) for c in checks] == [("ed25519", True), ("ml_dsa_65", False)]


def test_tampered_payload_fails():
    head, payload, *sigs = make("hybrid").split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["agent"] = "Someone-else"
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    with pytest.raises(InvalidSeal, match="bad signature"):
        decode_seal(".".join([head, forged, *sigs]), scheme="hybrid")


def test_scheme_mismatch_is_rejected():
    with pytest.raises(InvalidSeal):
        decode_seal(make("classic"), scheme="pq-only")
    with pytest.raises(InvalidSeal):
        decode_seal(make("pq-only"), scheme="classic")


def test_garbage_is_rejected():
    for token in ["", "abc", "a.b.c", "a.b.c.d", "x" * 20_000, "e30.e30.a+b.c/d"]:
        with pytest.raises(InvalidSeal):
            decode_seal(token, scheme="hybrid")


def test_classic_seal_is_a_plain_jws():
    public = get_keyring().active.ed.public_key()
    claims = jwt.decode(make("classic"), public, algorithms=["EdDSA"],
                        issuer="http://testserver")
    assert claims["agent"] == "Bot"


def test_other_key_fails():
    other = ed25519.Ed25519PrivateKey.generate().public_key()
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(make("classic"), other, algorithms=["EdDSA"])


def _signed_by(key: SigningKey, scheme="hybrid"):
    """A seal signed with some other key set, as if before a rotation."""
    ring = get_keyring()
    active = ring.active
    ring.active = key
    try:
        return make(scheme)
    finally:
        ring.active = active


def test_unknown_kid_is_refused():
    stranger = SigningKey(ed25519.Ed25519PrivateKey.generate(), mldsa.MLDSA65PrivateKey.generate())
    _, checks, error = inspect_seal(_signed_by(stranger), scheme="hybrid")
    assert error == "unknown key"
    assert checks == [{"id": "key", "label": "Issuer key", "ok": False,
                       "detail": f"unknown: {stranger.kid}"}]


def test_verify_only_key_is_picked_by_kid():
    old = SigningKey(ed25519.Ed25519PrivateKey.generate(), mldsa.MLDSA65PrivateKey.generate())
    token = _signed_by(old)
    ring = get_keyring()
    ring.verify_only[old.kid] = old.public("verify-only")
    try:
        claims, checks, error = inspect_seal(token, scheme="hybrid")
        assert error == "" and claims["agent"] == "Bot"
        assert checks[-1]["detail"] == f"{old.kid} (verify-only)"
        # And the current key still works next to it.
        assert decode_seal(make("hybrid"), scheme="hybrid")
    finally:
        ring.verify_only.clear()


def test_key_list_is_a_jwk_set(client):
    old = SigningKey(ed25519.Ed25519PrivateKey.generate(), mldsa.MLDSA65PrivateKey.generate())
    ring = get_keyring()
    ring.verify_only[old.kid] = old.public("verify-only")
    try:
        r = client.get("/.well-known/buerge-keys.json")
    finally:
        ring.verify_only.clear()
    assert r.status_code == 200 and "max-age" in r.headers["cache-control"]
    body = r.json()
    assert body["issuer"] == "http://testserver"
    keys = body["keys"]
    assert [(k["kty"], k["status"]) for k in keys] == [
        ("OKP", "active"), ("AKP", "active"), ("OKP", "verify-only"), ("AKP", "verify-only"),
    ]
    active = ring.active
    assert keys[0]["kid"] == keys[1]["kid"] == active.kid
    assert keys[0]["crv"] == "Ed25519" and keys[1]["alg"] == "ML-DSA-65"
    raw = base64.urlsafe_b64decode(keys[1]["pub"] + "==")
    assert raw == active.pq.public_key().public_bytes_raw()
    assert keys[2]["kid"] == old.kid


def test_missing_keys_stop_the_start_when_autogenerate_is_off(tmp_path):
    from app.keys import load

    with pytest.raises(RuntimeError, match="SEAL_KEYS_AUTOGENERATE is off"):
        load(tmp_path, create=False)
    created = load(tmp_path, create=True)
    assert load(tmp_path, create=False).kid == created.kid


def test_envelope_refuses_extra_header_fields():
    head, *rest = make("hybrid").split(".")
    header = part(make("hybrid"), 0)
    header["crit"] = ["x"]
    forged = jws.b64(json.dumps(header).encode())
    with pytest.raises(InvalidSeal, match="wrong header"):
        decode_seal(".".join([forged, *rest]), scheme="hybrid")
