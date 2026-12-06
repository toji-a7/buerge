"""Request signatures: binding a seal to the agent it was issued for.

Without this a seal is a bearer token. Any site an agent shows its seal to
could keep it and act as that agent until the seal expires.

The scheme follows DPoP (RFC 9449). The agent has its own Ed25519 key pair.
When the human issues the seal, the agent's public key goes into it as
`cnf.jkt`, the key's JWK thumbprint (RFC 7638, confirmation claim from RFC
7800). With every request the agent sends a proof in the Buerge-Proof header:
a JWS signed with its private key,

    header  {"typ": "dpop+jwt", "alg": "EdDSA", "jwk": <the agent's public key>}
    claims  {"jti": random, "htm": "POST", "htu": "<url without query>",
             "iat": now, "ath": base64url(sha256(seal))}

The receiving site checks the seal, then that the proof's key matches cnf.jkt,
that the proof is signed by it, is fresh, is for this method and URL and this
seal, and that its jti hasn't been used before. A site that saw the seal can't
sign new proofs without the agent's private key, and a captured proof is
spent.

Own headers (Buerge-Seal, Buerge-Proof) instead of Authorization and DPoP,
because the site may use those for its own login.

Why only Ed25519 here and not also ML-DSA: a proof is good for about a minute
and for one request. Forging one would take a quantum computer that breaks
Ed25519 within that minute, and would still need the seal, which carries the
post-quantum signature and lives for days. Ed25519 also keeps the proof at a
few hundred bytes instead of adding 4.5 KB to every request.

Ed25519 comes from pyca/cryptography; the rest is JSON and base64.
"""
import hashlib
import json
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from . import store
from .jws import b64, unb64

TYP = "dpop+jwt"
MAX_LENGTH = 4_000
# How far a proof's iat may be off. Proofs older than that are refused, which
# also bounds how long jti values have to be remembered.
MAX_AGE = 60
MAX_SKEW = 5
REPLAY_WINDOW = MAX_AGE + MAX_SKEW + 5


class InvalidProof(Exception):
    pass


def agent_jwk(public_key: bytes) -> dict:
    return {"kty": "OKP", "crv": "Ed25519", "x": b64(public_key)}


def thumbprint(jwk: dict) -> str:
    """RFC 7638: SHA-256 over the required members, sorted, without whitespace."""
    members = {k: jwk[k] for k in ("crv", "kty", "x")}
    return b64(hashlib.sha256(json.dumps(members, separators=(",", ":"),
                                         sort_keys=True).encode()).digest())


def parse_agent_key(text: str) -> str:
    """An Ed25519 public key, 32 bytes base64url, as the simulator prints it. Returns its jkt."""
    try:
        raw = unb64(text.strip())
    except ValueError:
        raise ValueError("The agent key must be base64url") from None
    if len(raw) != 32:
        raise ValueError("The agent key must be a 32-byte Ed25519 public key")
    try:
        ed25519.Ed25519PublicKey.from_public_bytes(raw)
    except ValueError:
        raise ValueError("Not an Ed25519 public key") from None
    return thumbprint(agent_jwk(raw))


def normalize_url(url: str) -> str:
    """Scheme and host lowercase, default port and query dropped (RFC 9449, 4.3)."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    if port and (scheme, port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    return urlunsplit((scheme, host, parts.path or "/", "", ""))


def seal_hash(seal: str) -> str:
    return b64(hashlib.sha256(seal.strip().encode()).digest())


def make_proof(key: ed25519.Ed25519PrivateKey, seal: str, method: str, url: str,
               jti: str, iat: int | None = None) -> str:
    """For tests. The agent simulator and real agents build the same thing."""
    header = {"typ": TYP, "alg": "EdDSA",
              "jwk": agent_jwk(key.public_key().public_bytes_raw())}
    claims = {
        "jti": jti,
        "htm": method,
        "htu": url,
        "iat": iat if iat is not None else int(datetime.now(UTC).timestamp()),
        "ath": seal_hash(seal),
    }
    signing_input = ".".join(
        b64(json.dumps(p, separators=(",", ":")).encode()) for p in (header, claims)
    )
    return f"{signing_input}.{b64(key.sign(signing_input.encode()))}"


def check_proof(proof: str, seal: str, jkt: str, method: str, url: str) -> None:
    """Raises InvalidProof with a short reason, or returns if the request is the agent's."""
    proof = proof.strip()
    if not proof:
        raise InvalidProof("missing, this seal is bound to an agent key")
    if len(proof) > MAX_LENGTH:
        raise InvalidProof("too long")
    parts = proof.split(".")
    if len(parts) != 3:
        raise InvalidProof("malformed")
    try:
        header = json.loads(unb64(parts[0]))
        claims = json.loads(unb64(parts[1]))
        signature = unb64(parts[2])
    except ValueError:
        raise InvalidProof("malformed") from None
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise InvalidProof("malformed")
    if header.get("typ") != TYP or header.get("alg") != "EdDSA":
        raise InvalidProof("wrong type or algorithm")
    jwk = header.get("jwk")
    if (not isinstance(jwk, dict) or "d" in jwk or jwk.get("kty") != "OKP"
            or jwk.get("crv") != "Ed25519" or not isinstance(jwk.get("x"), str)):
        raise InvalidProof("not an Ed25519 public key")
    if thumbprint(jwk) != jkt:
        raise InvalidProof("signed with a different key than the seal names")
    try:
        public = ed25519.Ed25519PublicKey.from_public_bytes(unb64(jwk["x"]))
        public.verify(signature, f"{parts[0]}.{parts[1]}".encode())
    except (ValueError, InvalidSignature):
        raise InvalidProof("bad signature") from None

    jti, iat = claims.get("jti"), claims.get("iat")
    if not isinstance(jti, str) or not 8 <= len(jti) <= 64:
        raise InvalidProof("missing or odd jti")
    if not isinstance(iat, int):
        raise InvalidProof("missing iat")
    age = datetime.now(UTC).timestamp() - iat
    if age > MAX_AGE or age < -MAX_SKEW:
        raise InvalidProof("too old or from the future")
    if claims.get("htm") != method:
        raise InvalidProof("made for another method")
    htu = claims.get("htu")
    if not isinstance(htu, str) or normalize_url(htu) != normalize_url(url):
        raise InvalidProof("made for another URL")
    if claims.get("ath") != seal_hash(seal):
        raise InvalidProof("made for another seal")
    # Last, so a proof that fails the other checks doesn't burn its jti.
    if not store.shared.first_use(f"jti:{jkt}:{jti}", REPLAY_WINDOW):
        raise InvalidProof("already used (replay)")
