"""The signed envelope shared by seals and status lists, in JWS compact style:

    header.payload.signature            classic or pq-only
    header.payload.ed25519.mldsa65      hybrid (the default)

- classic: a plain JWS with alg EdDSA, so any JOSE library can check it.
- pq-only: same shape with alg ML-DSA-65 (the name the IETF JOSE draft uses).
- hybrid: the EdDSA JWS plus an ML-DSA-65 signature over the same signing
  input as a fourth part. Both have to verify. If ML-DSA turns out to be
  broken, Ed25519 still holds, and the other way round against a quantum
  computer.

The header carries the key ID, a type and a format version ("ver"). The
server only accepts exactly the header of its own configured scheme, so a
hybrid token with the fourth part cut off can't pass as a classic one, and
unknown header fields are refused rather than ignored.

Both algorithms come from pyca/cryptography. Nothing here is home-made beyond
base64 and JSON.
"""
import base64
import binascii
import json
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidSignature

from .config import settings
from .keys import PublicKey, get_keyring

VERSION = 1
SCHEMES = ("hybrid", "classic", "pq-only")
LABELS = {
    "hybrid": "hybrid Ed25519 + ML-DSA-65 (post-quantum)",
    "classic": "Ed25519 only (classic, not post-quantum)",
    "pq-only": "ML-DSA-65 only (post-quantum)",
}
# Which signatures each scheme carries, in token order.
ALGORITHMS = {
    "hybrid": ("ed25519", "ml_dsa_65"),
    "classic": ("ed25519",),
    "pq-only": ("ml_dsa_65",),
}
# A hybrid seal is about 5 KB. Anything far beyond that is not one of ours.
MAX_LENGTH = 16_000


_B64URL = re.compile(r"[A-Za-z0-9_-]+")


class Invalid(Exception):
    pass


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(part: str) -> bytes:
    # The stdlib decoder silently skips characters outside the alphabet.
    if not _B64URL.fullmatch(part):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _compact(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode()


def header(scheme: str, kid: str, typ: str) -> dict:
    if scheme == "hybrid":
        algs = {"alg": "EdDSA", "pq": "ML-DSA-65"}
    elif scheme == "classic":
        algs = {"alg": "EdDSA"}
    elif scheme == "pq-only":
        algs = {"alg": "ML-DSA-65"}
    else:
        raise ValueError(f"unknown scheme {scheme!r}")
    return {**algs, "kid": kid, "typ": typ, "ver": VERSION}


def sign(payload: dict, typ: str, scheme: str | None = None) -> str:
    scheme = scheme or settings.seal_scheme
    key = get_keyring().active
    signing_input = f"{b64(_compact(header(scheme, key.kid, typ)))}.{b64(_compact(payload))}"
    data = signing_input.encode()
    signers = {"ed25519": key.ed.sign, "ml_dsa_65": key.pq.sign}
    return ".".join([signing_input, *(b64(signers[a](data)) for a in ALGORITHMS[scheme])])


@dataclass
class Parsed:
    header: dict
    payload: dict
    signing_input: bytes
    signatures: list[bytes]
    key: PublicKey | None


def parse(token: str, typ: str, scheme: str | None = None) -> Parsed:
    """Splits and decodes a token and looks up its key. Signatures are not checked yet."""
    scheme = scheme or settings.seal_scheme
    token = token.strip()
    if len(token) > MAX_LENGTH:
        raise Invalid("too long")
    parts = token.split(".")
    if len(parts) != 2 + len(ALGORITHMS[scheme]):
        raise Invalid("wrong format or scheme")
    try:
        head = json.loads(unb64(parts[0]))
        payload = json.loads(unb64(parts[1]))
        signatures = [unb64(p) for p in parts[2:]]
    except (ValueError, binascii.Error):
        raise Invalid("malformed") from None
    if not isinstance(head, dict) or not isinstance(payload, dict):
        raise Invalid("malformed")
    kid = head.get("kid")
    if not isinstance(kid, str) or head != header(scheme, kid, typ):
        raise Invalid("wrong header or scheme")
    return Parsed(
        header=head,
        payload=payload,
        signing_input=f"{parts[0]}.{parts[1]}".encode(),
        signatures=signatures,
        key=get_keyring().find(kid),
    )


def check_signatures(parsed: Parsed, scheme: str | None = None) -> dict[str, bool]:
    """Checks every signature on its own, so a caller can show which one failed."""
    scheme = scheme or settings.seal_scheme
    if parsed.key is None:
        raise Invalid("unknown key")
    verifiers = {"ed25519": parsed.key.ed.verify, "ml_dsa_65": parsed.key.pq.verify}
    results = {}
    for alg, sig in zip(ALGORITHMS[scheme], parsed.signatures, strict=True):
        try:
            verifiers[alg](sig, parsed.signing_input)
            results[alg] = True
        except (InvalidSignature, ValueError):
            results[alg] = False
    return results


def verify(token: str, typ: str, scheme: str | None = None) -> Parsed:
    """Parse and check all signatures; raises Invalid on any problem."""
    parsed = parse(token, typ, scheme)
    if not all(check_signatures(parsed, scheme).values()):
        raise Invalid("bad signature")
    return parsed
