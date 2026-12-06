"""Check a Bürge seal without asking Bürge about it.

    python examples/verify_offline.py --issuer http://localhost:8010 <SEAL or @file>
    python examples/verify_offline.py --issuer ... <SEAL> --proof <PROOF> --url <URL>

What a website would do. It fetches two public files once and keeps them:
the issuer's key list and the status list the seal points to. Both are
signed or cacheable and could just as well come from a CDN or a local copy.
After that every check runs locally:

1. the key: the seal's header names a kid, which has to be in the key list
2. both signatures, Ed25519 and ML-DSA-65, over header.payload
3. the issuer is the one we trust, and the seal hasn't expired
4. the status list: its own two signatures, not expired, and the seal's
   2-bit entry (void, valid, pledge frozen, no pledge left)
5. with --proof: the agent's request signature, against the key the seal
   names in cnf.jkt (DPoP style, see app/proof.py)

Bürge doesn't see which seal was checked, by whom, or when.

Needs only `cryptography`; the rest is standard library. It shares no code
with the server on purpose.
"""
import argparse
import base64
import hashlib
import json
import re
import sys
import time
import urllib.request
import zlib
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

LIST_SIZE = 131_072
STATES = {0: "void", 1: "valid", 2: "pledge frozen", 3: "no pledge left"}
SCHEME_HEADERS = {
    "hybrid": {"alg": "EdDSA", "pq": "ML-DSA-65"},
    "classic": {"alg": "EdDSA"},
    "pq-only": {"alg": "ML-DSA-65"},
}
_B64URL = re.compile(r"[A-Za-z0-9_-]+")


class Failed(Exception):
    pass


def unb64(part: str) -> bytes:
    if not _B64URL.fullmatch(part):
        raise Failed("not base64url")
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def fetch(url: str, limit: int = 1_000_000) -> bytes:
    with urllib.request.urlopen(url, timeout=10) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise Failed(f"{url} is too big")
    return data


class Verifier:
    def __init__(self, issuer: str, scheme: str = "hybrid", get=fetch):
        self.issuer = issuer.rstrip("/")
        self.scheme = scheme
        self.get = get
        self._keys = None
        self._lists: dict[str, tuple[int, bytes]] = {}
        self._seen_jti: set[str] = set()

    # -- the two public files ------------------------------------------------

    def keys(self) -> dict:
        """kid -> (Ed25519 key, ML-DSA-65 key, status). Fetched once."""
        if self._keys is None:
            body = json.loads(self.get(f"{self.issuer}/.well-known/buerge-keys.json"))
            keys: dict[str, dict] = {}
            for jwk in body["keys"]:
                entry = keys.setdefault(jwk["kid"], {"status": jwk.get("status", "active")})
                if jwk["kty"] == "OKP" and jwk.get("crv") == "Ed25519":
                    entry["ed"] = ed25519.Ed25519PublicKey.from_public_bytes(unb64(jwk["x"]))
                elif jwk["kty"] == "AKP" and jwk.get("alg") == "ML-DSA-65":
                    entry["pq"] = mldsa.MLDSA65PublicKey.from_public_bytes(unb64(jwk["pub"]))
            self._keys = keys
        return self._keys

    def status_bits(self, uri: str) -> bytes:
        """The decoded bitstring of a status list, kept until the list expires."""
        cached = self._lists.get(uri)
        if cached and cached[0] > time.time():
            return cached[1]
        if not uri.startswith(self.issuer + "/"):
            raise Failed("status list is not on the issuer's server")
        token = self.get(uri).decode()
        _, payload, _ = self.envelope(token, "buerge-status-list")
        if payload.get("iss") != self.issuer or payload.get("sub") != uri:
            raise Failed("status list is for something else")
        if not isinstance(payload.get("exp"), int) or payload["exp"] < time.time():
            raise Failed("status list expired")
        if payload.get("statusSize") != 2 or not payload["encodedList"].startswith("u"):
            raise Failed("status list in an unknown format")
        size = LIST_SIZE * 2 // 8
        # Bounded decompression, in case someone serves a gzip bomb.
        inflater = zlib.decompressobj(wbits=31)
        bits = inflater.decompress(unb64(payload["encodedList"][1:]), size + 1)
        if len(bits) != size:
            raise Failed("status list has the wrong length")
        self._lists[uri] = (payload["exp"], bits)
        return bits

    # -- checks ---------------------------------------------------------------

    def envelope(self, token: str, typ: str) -> tuple[dict, dict, list[str]]:
        """Checks header, key and signatures. Returns (header, payload, steps done)."""
        parts = token.strip().split(".")
        try:
            header = json.loads(unb64(parts[0]))
            payload = json.loads(unb64(parts[1]))
        except (Failed, ValueError, IndexError):
            raise Failed("malformed") from None
        kid = header.get("kid") if isinstance(header, dict) else None
        expected = {**SCHEME_HEADERS[self.scheme], "kid": kid, "typ": typ, "ver": 1}
        if header != expected:
            raise Failed(f"header is not what a {self.scheme} {typ} looks like")
        algs = ["ed25519", "ml_dsa_65"] if self.scheme == "hybrid" else (
            ["ed25519"] if self.scheme == "classic" else ["ml_dsa_65"])
        if len(parts) != 2 + len(algs):
            raise Failed("wrong number of parts")
        key = self.keys().get(kid)
        if key is None:
            raise Failed(f"unknown key {kid}")
        data = f"{parts[0]}.{parts[1]}".encode()
        steps = []
        for alg, sig in zip(algs, parts[2:], strict=True):
            public = key["ed"] if alg == "ed25519" else key["pq"]
            try:
                public.verify(unb64(sig), data)
            except (InvalidSignature, Failed, ValueError):
                raise Failed(f"{alg} signature does not verify") from None
            steps.append(f"{'Ed25519' if alg == 'ed25519' else 'ML-DSA-65'} signature")
        steps.append(f"issuer key {kid} ({key['status']})")
        return header, payload, steps

    def check_seal(self, seal: str) -> dict:
        """Everything about the seal itself. Raises Failed, or returns the result."""
        _, claims, steps = self.envelope(seal, "buerge-seal")
        if claims.get("iss") != self.issuer:
            raise Failed(f"issued by {claims.get('iss')!r}, not by {self.issuer}")
        steps.append(f"issuer {self.issuer}")
        if not isinstance(claims.get("exp"), int) or claims["exp"] < time.time():
            raise Failed("expired")
        until = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(claims["exp"]))
        steps.append(f"not expired (until {until})")
        status = claims.get("status") or {}
        idx, uri = status.get("idx"), status.get("uri")
        if not isinstance(idx, int) or not isinstance(uri, str) or not 0 <= idx < LIST_SIZE:
            raise Failed("no usable status entry")
        bits = self.status_bits(uri)
        state = (bits[idx // 4] >> (6 - 2 * (idx % 4))) & 3
        steps.append(f"status list entry {idx}: {STATES[state]}")
        return {"claims": claims, "state": STATES[state], "valid": state != 0, "steps": steps}

    def check_proof(self, proof: str, seal: str, jkt: str, method: str, url: str) -> None:
        parts = proof.strip().split(".")
        if len(parts) != 3:
            raise Failed("proof is malformed")
        try:
            header = json.loads(unb64(parts[0]))
            claims = json.loads(unb64(parts[1]))
        except (Failed, ValueError):
            raise Failed("proof is malformed") from None
        jwk = header.get("jwk") or {}
        if header.get("typ") != "dpop+jwt" or header.get("alg") != "EdDSA" or "d" in jwk:
            raise Failed("proof has the wrong type")
        if jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
            raise Failed("proof key is not Ed25519")
        members = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": jwk.get("x")},
                             separators=(",", ":"), sort_keys=True)
        if b64(hashlib.sha256(members.encode()).digest()) != jkt:
            raise Failed("proof is signed with a different key than the seal names")
        try:
            ed25519.Ed25519PublicKey.from_public_bytes(unb64(jwk["x"])).verify(
                unb64(parts[2]), f"{parts[0]}.{parts[1]}".encode())
        except (InvalidSignature, Failed, ValueError):
            raise Failed("proof signature does not verify") from None
        if not isinstance(claims.get("iat"), int) or not -5 <= time.time() - claims["iat"] <= 60:
            raise Failed("proof is too old")
        if claims.get("htm") != method or _url(claims.get("htu", "")) != _url(url):
            raise Failed("proof is for another request")
        if claims.get("ath") != b64(hashlib.sha256(seal.strip().encode()).digest()):
            raise Failed("proof is for another seal")
        jti = claims.get("jti")
        if not isinstance(jti, str) or jti in self._seen_jti:
            raise Failed("proof was used before")
        self._seen_jti.add(jti)


def _url(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.port and (parts.scheme, parts.port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", "", ""))


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="Check a Bürge seal locally.")
    p.add_argument("seal", help="the seal, or @file")
    p.add_argument("--issuer", required=True, help="the issuer you trust, e.g. https://demo.example")
    p.add_argument("--scheme", default="hybrid", choices=SCHEME_HEADERS)
    p.add_argument("--proof", help="the Buerge-Proof header of the request, if any")
    p.add_argument("--method", default="POST")
    p.add_argument("--url", help="your own address the request was for, as you have it configured "
                   "(needed with --proof)")
    a = p.parse_args()
    seal = Path(a.seal[1:]).read_text().strip() if a.seal.startswith("@") else a.seal

    verifier = Verifier(a.issuer, a.scheme)
    try:
        result = verifier.check_seal(seal)
    except Failed as e:
        print(f"FAIL  {e}")
        return 1
    for step in result["steps"]:
        print(f"ok    {step}")
    jkt = (result["claims"].get("cnf") or {}).get("jkt")
    if jkt and a.proof:
        try:
            verifier.check_proof(a.proof, seal, jkt, a.method, a.url or "")
            print("ok    request signed by the agent the seal names")
        except Failed as e:
            print(f"FAIL  {e}")
            return 1
    elif jkt:
        print("--    bound to an agent key; pass --proof and --url to check a request")
    else:
        print("--    not bound to an agent key (bearer seal)")
    print(f"Result: {result['state'] if result['valid'] else 'not valid'}, "
          f"agent {result['claims']['agent']}")
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
