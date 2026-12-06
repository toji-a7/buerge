"""The issuer's signing keys and the public key list.

A key set is two 32-byte seeds in one directory, `ed25519.key` and
`mldsa65.seed`; both key types are derived from them. Where they come from:

- SEAL_KEY_DIR names the directory. In production, mount it read-only from
  wherever secrets live, and give every copy of the API the same set: a seal
  issued by one copy has to verify on all of them.
- SEAL_KEYS_AUTOGENERATE (on by default, for development and the demo) creates
  a missing set on first start. Turn it off in production, so that a missing
  mount stops the start instead of quietly creating a key nobody else has.
- `python -m app.keys DIR` creates a set by hand.

The key ID (kid) is a fingerprint of both public keys. The public halves are
published at /.well-known/buerge-keys.json as a JWK set: one OKP key
(Ed25519) and one AKP key (ML-DSA-65, as in the IETF draft "ML-DSA for JOSE
and COSE") under the same kid, which RFC 7517 allows for keys of different
types. Verifiers pick keys by kid.

Rotation isn't built. Each entry carries "status": "active" for the key that
signs today, or "verify-only" for an old key whose seals should still check
out. There is only ever one active key so far; the format leaves room for the
rest.
"""
import base64
import hashlib
import os
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

from .config import settings

ED_FILE = "ed25519.key"
PQ_FILE = "mldsa65.seed"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@dataclass(frozen=True)
class PublicKey:
    kid: str
    ed: ed25519.Ed25519PublicKey
    pq: mldsa.MLDSA65PublicKey
    status: str = "active"

    def jwks(self) -> list[dict]:
        common = {"kid": self.kid, "use": "sig", "status": self.status}
        return [
            {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA",
             "x": b64(self.ed.public_bytes_raw()), **common},
            {"kty": "AKP", "alg": "ML-DSA-65", "pub": b64(self.pq.public_bytes_raw()), **common},
        ]


@dataclass(frozen=True)
class SigningKey:
    ed: ed25519.Ed25519PrivateKey
    pq: mldsa.MLDSA65PrivateKey

    @property
    def kid(self) -> str:
        return kid_for(self.ed.public_key(), self.pq.public_key())

    def public(self, status: str = "active") -> PublicKey:
        return PublicKey(self.kid, self.ed.public_key(), self.pq.public_key(), status)


@dataclass
class KeyRing:
    active: SigningKey
    verify_only: dict[str, PublicKey] = field(default_factory=dict)

    def find(self, kid) -> PublicKey | None:
        if kid == self.active.kid:
            return self.active.public()
        return self.verify_only.get(kid)

    def public_keys(self) -> list[PublicKey]:
        return [self.active.public(), *self.verify_only.values()]


def kid_for(ed: ed25519.Ed25519PublicKey, pq: mldsa.MLDSA65PublicKey) -> str:
    return hashlib.sha256(ed.public_bytes_raw() + pq.public_bytes_raw()).hexdigest()[:16]


def _write_new(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # O_EXCL: if two processes start at once, one of them fails loudly instead
    # of both writing different keys.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(os.urandom(32))


def _read(path: Path, create: bool) -> bytes:
    if not path.exists():
        if not create:
            raise RuntimeError(
                f"Signing key {path} is missing and SEAL_KEYS_AUTOGENERATE is off. "
                "Mount the key set, or create one with: python -m app.keys <dir>"
            )
        _write_new(path)
    data = path.read_bytes()
    if len(data) != 32:
        raise RuntimeError(f"{path} is not a 32-byte key")
    return data


def load(key_dir: str | Path, create: bool = False) -> SigningKey:
    key_dir = Path(key_dir)
    return SigningKey(
        ed=ed25519.Ed25519PrivateKey.from_private_bytes(_read(key_dir / ED_FILE, create)),
        pq=mldsa.MLDSA65PrivateKey.from_seed_bytes(_read(key_dir / PQ_FILE, create)),
    )


@lru_cache(maxsize=1)
def get_keyring() -> KeyRing:
    return KeyRing(active=load(settings.key_dir, create=settings.keys_autogenerate))


def jwks() -> dict:
    return {
        "issuer": settings.public_url,
        "keys": [jwk for key in get_keyring().public_keys() for jwk in key.jwks()],
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m app.keys <directory>")
    target = Path(sys.argv[1])
    for name in (ED_FILE, PQ_FILE):
        if (target / name).exists():
            sys.exit(f"{target / name} exists already, not overwriting it")
    print(f"New key set in {target}, kid {load(target, create=True).kid}")
