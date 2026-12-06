# Development

Bürge is a small FastAPI app with PostgreSQL behind it. Docker Compose runs it as two containers,
`api` and `db`. [architecture.md](architecture.md) describes the parts and how they would scale.

## Start

```bash
cp .env.example .env          # demo values are fine locally
docker compose up --build
```

- http://localhost:8010: home page
- http://localhost:8010/portal: human portal
- http://localhost:8010/verifier: verifier page, reports, audit log
- http://localhost:8010/health: database status, number of humans and seals
- http://localhost:8010/docs: Swagger UI for the API (served by the app, no CDN)
- http://localhost:8010/stats: page views and activity per day, counted without identifying anyone
  ([demo-deploy.md](demo-deploy.md#what-the-demo-counts))

## Settings

Set in `.env`; the compose file passes them on.

| Variable | Meaning |
| --- | --- |
| `BUERGE_PORT` | Host port of the app, 8010 by default. |
| `POSTGRES_PASSWORD` | Database password. Letters and digits only, because it ends up in a URL. Only read when the database is created. |
| `PUBLIC_URL` | The address people reach the app under, `http://localhost:8010` by default. It goes into every seal as the issuer and into the status list URLs, so seals issued before a change stop verifying. |
| `SEAL_SCHEME` | `hybrid` (default), `classic` or `pq-only`. Seals only verify under the scheme they were issued with. |
| `SEAL_KEYS_AUTOGENERATE` | `true` by default: create missing signing keys on start. Set `false` where the keys are mounted. |
| `CHALLENGE_WINDOW_MINUTES` | How long a human has to object to a report. 10 by default, 5 in demo mode. |

A few more are read by the app but not wired into `docker-compose.yml`, since you rarely need them:
`REPORT_BOND` (10), `REPORTER_START_BALANCE` (100), `REPO_URL` (the GitHub link in the page header),
`CORS_ORIGINS` (empty, meaning same-origin only), and for the public demo `DEMO_MODE` and
`DEMO_RESET_UTC` (see [demo-deploy.md](demo-deploy.md)).

`docker compose` won't start without `POSTGRES_PASSWORD`. The database port isn't published; use
`docker compose exec db psql -U buerge` if you want a shell.

There are no migrations. Tables are created on startup, and `create_all` doesn't change existing
ones, so after a schema change run `docker compose down -v` (this deletes the data).

## Signing keys

A key set is two 32-byte seeds, `ed25519.key` and `mldsa65.seed`, in the directory `SEAL_KEY_DIR`
(`/srv/keys` in the container). Locally and in the demo the API creates them on first start, in the
`sealkeys` volume. Lose that volume and every seal issued so far stops verifying.

For anything that should last, create the keys once, keep them wherever you keep secrets, and mount
them read-only with `SEAL_KEYS_AUTOGENERATE=false`. Then a missing mount stops the start instead of
quietly producing a new key. If several copies of the API run, they all need the same set.

```bash
python -m app.keys ./keys     # writes a new set, refuses to overwrite one
```

The public keys are at `/.well-known/buerge-keys.json`. There is no key rotation yet; the list
format already allows old keys marked `verify-only`.

## Code layout

- `app/main.py`: the FastAPI app and startup
- `app/config.py`: settings from the environment
- `app/models.py`: tables `human`, `seal`, `reporter`, `report`, `audit_log`, `demo_example`,
  `daily_count`
- `app/keys.py`: the signing keys and the public key list
- `app/jws.py`: the signed envelope that seals and status lists share
- `app/seal.py`: issuing and checking seals
- `app/statuslist.py`: the status lists
- `app/proof.py`: request signatures for bound seals
- `app/auth.py`: account keys
- `app/portal.py`: the human's API
- `app/verification.py`: seal checks, status lists, the pretend website for agents
- `app/disputes.py`: what happens after a report (freeze, objection, arbitration, payout)
- `app/reports.py`: API for reporters, reports and the audit log
- `app/audit.py`: the hash-chained, append-only log
- `app/store.py`: rate-limit windows, counters, feed and replay cache (in memory today)
- `app/limits.py`, `app/security.py`, `app/demo.py`: rate limits, headers, demo mode
- `app/stats.py`: the visitor counts behind `/stats`
- `app/site.py`: the pages and the key list
- `app/static/`: HTML, CSS, JavaScript and fonts, no build step
- `agent_simulator.py`: plays the AI agent
- `examples/verify_offline.py`: checks a seal without asking the server

## Seals

A seal looks like a JWS: `header.payload.signature`, and in the hybrid scheme a fourth part with the
ML-DSA-65 signature over the same `header.payload`. The header names the algorithms, the key ID
(`kid`), the type (`buerge-seal`) and the format version (`ver: 1`).

Claims:

- `iss`: the issuer's `PUBLIC_URL`
- `sid`: the seal ID
- `agent`: the agent's name
- `iat`, `exp`: issued and expires, Unix seconds
- `status`: `{"idx": n, "uri": "<status list URL>"}`
- `cnf`: `{"jkt": "<thumbprint>"}`, only if the seal is bound to the agent's key

There is no `sub`. A website doesn't need to know which human is behind a seal, and without it two
websites can't tell that two agents belong to the same person. The server still knows.

### Status lists

`GET /api/v1/status-lists/{n}` returns a token in the same envelope (`typ` `buerge-status-list`).
Its payload holds a GZIP-compressed bitstring, base64url with the multibase prefix `u`, following the
W3C Bitstring Status List. Each seal has two bits at its `idx`: 0 void (unknown or blocked), 1
valid, 2 pledge frozen, 3 no pledge left. A list has 131,072 entries; seals get their position from
a sequence that a demo reset doesn't restart, so old seals never point at new entries. The list is
valid for five minutes and served with `Cache-Control: max-age=60`.

### Bound seals and request signatures

With an agent key, the seal carries `cnf.jkt` and every request needs a `Buerge-Proof` header next to
`Buerge-Seal`. The proof is a JWS signed with the agent's Ed25519 key, header
`{"typ": "dpop+jwt", "alg": "EdDSA", "jwk": {...}}`, claims `jti`, `htm`, `htu`, `iat` and `ath`
(SHA-256 of the seal). It's DPoP (RFC 9449) in its own header, so it doesn't collide with whatever
the website uses `Authorization` for. A proof is accepted for 60 seconds and only once. Why Ed25519
alone is enough here is explained at the top of `app/proof.py`.

A website checks `htu` against its own address as it has it configured, never against the URL of
the incoming request. That URL's host comes from the client's `Host` header, and behind a proxy
that passes any host through, a site could redeem a proof an agent made for that site. The demo
endpoint checks against `PUBLIC_URL`.

### Checking without the server

```bash
python examples/verify_offline.py --issuer http://localhost:8010 <SEAL or @file>
```

It fetches the key list and the status list once and does every check locally, including a request
signature with `--proof` and `--url`. Only `cryptography` and the standard library.

## API

Everything is under `/api/v1`. Calls that act for an account send the key from account creation as
`Authorization: Bearer <key>`; the database only keeps its hash.

Humans: `POST /humans` (returns `id` and `key`, the key only this once), `GET /humans/{id}`,
`POST /humans/{id}/pledge {"amount": 100}`,
`POST /humans/{id}/seals {"agent": "...", "days": 30, "agent_key": "<optional>"}`.

Checking: `POST /verify {"token"}` returns `valid`, `state`, `reason` and a list of `checks` (each
signature, the key, expiry, status, binding). `GET /seals/{id}` gives the state by seal ID, without
signatures. `GET /status-lists/{n}`. The key list is at `/.well-known/buerge-keys.json`.

Agents: `POST /agent/action {"action"}` with headers `Buerge-Seal` and, for a bound seal,
`Buerge-Proof`. `GET /agent/actions` lists the latest ones, with seal IDs but never the seals.

Reports: `POST /reporters {"name"}` (returns a key), `GET /reporters/{id}`,
`POST /reports {"seal_id" or "token", "reason"}` (reporter key), `GET /reports`, `GET /reports/{id}`,
`POST /reports/{id}/dispute` (key of the human behind the seal),
`POST /reports/{id}/resolve {"outcome": "upheld" | "rejected"}` (demo arbitration, no key).

Audit log: `GET /audit` (latest entries and the chain state, checked incrementally),
`GET /audit/verify` (the whole chain from the start; rate limited in the demo).

Other: `GET /config`, `GET /demo/example-seal`, `GET /stats` (daily counts for the last 14 days).

## Human portal

"Create an account", deposit a play-money pledge, then issue a seal for an agent: a name, how many
days it's valid, and optionally the agent's public key. The portal shows the seal once, taken apart
into its parts, so you can copy it or check it on the verifier page. The account (ID and key) lives
in the browser's localStorage; there's no login.

You can't get a seal without a pledge. While a report is running, the pledge is frozen: no
deposits and no new seals until it's decided. The portal lists reports against your seals and has
the button to object.

## Verifier page and reports

Paste a seal or a seal ID and check it. The result is a list of checks, like CI: each signature, the
issuer key, expiry, the status and whether the seal is bound to an agent key.

"Report abuse" creates a reporter account in the browser on first use (100 play money) and files a
report with a bond of 10. From there:

- open: the pledge is frozen and the challenge window runs
- nobody objects before the deadline: upheld, seal blocked, pledge forfeited, the reporter gets the
  bond back plus the pledge
- the human objects: disputed, and someone presses "Uphold" or "Reject" on the verifier page
- rejected: the reporter's bond is gone, the pledge is free again

Deadlines are settled whenever a request reads the state, not by a background job. The result is the
same.

The page also lists recent agent actions ("Load" checks that seal by its ID) and the latest audit
log entries. It only polls while the tab is visible, every 12 seconds.

## Agent simulator

Plays the agent. Needs `cryptography`, like the app.

```bash
python agent_simulator.py keygen --key agent.key          # paste the printed key into the portal
python agent_simulator.py act <SEAL or @file> "Place an order" --key agent.key
python agent_simulator.py act @seal.txt --key agent.key --twice   # the second one is a replay
# another host: --url http://<host>:8010, or set BUERGE_URL
# from inside the container: docker compose exec api python agent_simulator.py act ... --url http://localhost:8000
```

Without `--key` it sends the seal alone, which works for a seal that isn't bound.

## Tests

The tests need a PostgreSQL of their own. They drop and recreate every table, so don't point them at
real data.

```bash
docker run -d --name buerge-testdb -p 127.0.0.1:55432:5432 \
  -e POSTGRES_USER=buerge -e POSTGRES_PASSWORD=test -e POSTGRES_DB=buerge_test postgres:16-alpine
pip install -r requirements-dev.txt
ruff check .
pytest
```

`TEST_DATABASE_URL` points them elsewhere. GitHub Actions runs lint, tests and `pip-audit` on every
push.

`tests/load/locustfile.py` is a load test against a running stack, not part of the suite. How to run
it and what it measured: [demo-deploy.md](demo-deploy.md#load-test).

## Running it on a server

Any machine with Docker Compose will do: a VPS, a VM, an LXC container on Proxmox. Copy the
repository over (`git archive -o buerge.tar.gz HEAD` leaves your local `.env` out), then create a
fresh `.env` with a random password and the public address before the first start:

```bash
cat > .env <<EOF
BUERGE_PORT=8010
POSTGRES_PASSWORD=$(openssl rand -hex 24)
PUBLIC_URL=https://buerge.example.org
EOF
chmod 600 .env
docker compose up -d --build
```

Both containers restart on their own (`restart: unless-stopped`). On its own there's no HTTPS. For
anything reachable from the internet use the demo setup with Caddy in front, described in
[demo-deploy.md](demo-deploy.md). Logs: `docker compose logs -f api`.
