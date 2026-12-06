"""Agent simulator: plays an AI agent that sends an action along with its seal.

    python agent_simulator.py keygen [--key agent.key]
        Creates the agent's own Ed25519 key pair and prints the public key.
        Paste it into the portal when you issue the seal, and the seal is
        bound to this agent.

    python agent_simulator.py act <SEAL> ["action"] [--key agent.key] [--twice]
        Sends the action with the seal (header Buerge-Seal). With --key it also
        signs the request (header Buerge-Proof), which a bound seal requires.
        --twice sends the very same request again, to show the replay check.
        <SEAL> can also be @file to read the seal from a file.

The server address comes from --url, otherwise from BUERGE_URL, otherwise
http://localhost:8010. Inside the container: docker compose exec api python
agent_simulator.py act <SEAL> --url http://localhost:8000

Needs `cryptography` for the key (it's in requirements.txt and in the
container); everything else is standard library. The proof follows DPoP
(RFC 9449), see app/proof.py.
"""

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def load_key(path: str) -> ed25519.Ed25519PrivateKey:
    return ed25519.Ed25519PrivateKey.from_private_bytes(Path(path).read_bytes())


def keygen(path: str) -> None:
    target = Path(path)
    if target.exists():
        sys.exit(f"{target} exists already, not overwriting it")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(os.urandom(32))
    public = load_key(path).public_key().public_bytes_raw()
    print(f"Private key written to {target}. Keep it; it never leaves the agent.")
    print("Public key, for the portal's 'Agent public key' field:")
    print(b64(public))


def proof(key: ed25519.Ed25519PrivateKey, seal: str, method: str, url: str) -> str:
    header = {
        "typ": "dpop+jwt",
        "alg": "EdDSA",
        "jwk": {"kty": "OKP", "crv": "Ed25519", "x": b64(key.public_key().public_bytes_raw())},
    }
    claims = {
        "jti": secrets.token_urlsafe(16),
        "htm": method,
        "htu": url,
        "iat": int(time.time()),
        "ath": b64(hashlib.sha256(seal.encode()).digest()),
    }
    signing_input = ".".join(
        b64(json.dumps(p, separators=(",", ":")).encode()) for p in (header, claims)
    )
    return f"{signing_input}.{b64(key.sign(signing_input.encode()))}"


def send(url: str, action: str, headers: dict) -> None:
    req = urllib.request.Request(
        url,
        data=json.dumps({"action": action}).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.load(r)
            print(f"  accepted: {d['reason']} (agent {d['agent']})")
    except urllib.error.HTTPError as e:
        d = json.load(e).get("detail", {})
        reason = d.get("reason", d) if isinstance(d, dict) else d
        print(f"  refused (HTTP {e.code}): {reason}")


def target(seal: str, url: str) -> str:
    """The URL the proof names. The website here is Bürge's own demo endpoint,
    and it checks proofs against its public address, which is also the
    seal's issuer. So that address, not the one we connect to (they differ
    inside the container, for one)."""
    try:
        issuer = json.loads(unb64(seal.split(".")[1]))["iss"]
    except (IndexError, KeyError, TypeError, ValueError):
        return url
    return issuer.rstrip("/") + "/api/v1/agent/action"


def act(args) -> None:
    seal = args.seal
    if seal.startswith("@"):
        seal = Path(seal[1:]).read_text().strip()
    url = args.url.rstrip("/") + "/api/v1/agent/action"
    headers = {"Buerge-Seal": seal}
    if args.key:
        headers["Buerge-Proof"] = proof(load_key(args.key), seal, "POST", target(seal, url))
    signed = "signed with its key" if args.key else "without a request signature"
    print(f'AI agent: trying "{args.action}" with its seal, {signed} ...')
    send(url, args.action, headers)
    if args.twice:
        print("Same request again, same proof:")
        send(url, args.action, headers)


def main():
    # Windows console with cp1252: don't crash on characters it can't show.
    sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="Plays an AI agent that presents a Bürge seal.")
    sub = p.add_subparsers(dest="command", required=True)
    k = sub.add_parser("keygen", help="create the agent's key pair")
    k.add_argument("--key", default="agent.key", help="where to write the private key")
    a = sub.add_parser("act", help="send an action with the seal")
    a.add_argument("seal", help="the seal from the portal, or @file")
    a.add_argument("action", nargs="?", default="Post a comment")
    a.add_argument("--key", help="the agent's private key, needed for a bound seal")
    a.add_argument("--twice", action="store_true", help="send the same request twice")
    a.add_argument("--url", default=os.getenv("BUERGE_URL", "http://localhost:8010"))
    args = p.parse_args()
    if args.command == "keygen":
        keygen(args.key)
    else:
        act(args)


if __name__ == "__main__":
    main()
