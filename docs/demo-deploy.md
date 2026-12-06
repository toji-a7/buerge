# Running the public demo

The public demo is the normal app with `DEMO_MODE` switched on, behind Caddy for TLS. Everything
in it is play money, and all data is wiped once a day. Every page shows a banner saying so:

> public demo - data resets daily - play money - do not enter anything real

The demo runs at [buerge.app](https://buerge.app). The README's link to it carries the same text.

## What you need

- A host with Docker Compose. A small VPS, a VM, an LXC on Proxmox, anything.
- A domain (or subdomain) whose A/AAAA record points at that host.
- Port 443 reachable from the internet. Port 80 can stay closed: Caddy gets its certificate
  through the TLS-ALPN challenge on 443.

## Preparing the host

What the demo host got before anything else, on a fresh Ubuntu VPS:

- **Updates:** everything upgraded once, and `unattended-upgrades` installs security updates from
  then on.
- **A user for the work:** `deploy`, with your SSH key and sudo. Log in as `deploy` in a second
  session and check `sudo` works before you change anything about root. Then, in
  `/etc/ssh/sshd_config.d/`, turn off root login and password login (`PermitRootLogin no`,
  `PasswordAuthentication no`, `KbdInteractiveAuthentication no`). Name the file so it sorts before
  any cloud-init file there (`10-…`), because for each setting sshd takes the first value it reads.
  `sshd -T` shows what it ended up with.
- **Docker** Engine and the Compose plugin from Docker's own apt repository, not the distribution's
  package.
- **Firewall at the provider**, not on the host: inbound only 22 and 443. Docker writes its own
  iptables rules for published ports, past ufw, so a host firewall doesn't protect them. In the demo
  only Caddy publishes a port anyway.
- **The clock:** `timedatectl` should say the clock is synchronized. Seals carry their issue and
  expiry time, and request signatures are only accepted for 60 seconds, so a clock that drifts
  turns valid requests away.
- **A small swap file** (1 GB) as a buffer, mainly for building the image on a small box.

## Setup

Get the code onto the host, either with `git clone` or as a package from your machine:

```bash
git archive -o buerge.tar.gz HEAD     # leaves your local .env out
```

On the host, in the project folder, create `.env` once:

```bash
cat > .env <<EOF
BUERGE_DOMAIN=demo.example.org
POSTGRES_PASSWORD=$(openssl rand -hex 24)
EOF
chmod 600 .env
```

The password never goes into git, a ticket or a chat, and the app doesn't log it. It is only read
when the database is created; changing it later means `docker compose down -v`.

The overlay sets `PUBLIC_URL` to `https://` plus your domain. Seals name it as their issuer, and the
status list URLs inside them point there.

The seal signing keys don't go in `.env`. In the demo the API generates them on first start into
the `sealkeys` volume. Back that volume up if you care about the seals surviving a rebuild of the host.
If the keys are lost, every seal issued so far is void, which for a demo that resets daily is
mostly fine.

Start it:

```bash
docker compose -f docker-compose.yml -f docker-compose.demo.yml up -d --build
```

Check it:

```bash
docker compose -f docker-compose.yml -f docker-compose.demo.yml ps   # api and db healthy, caddy up
curl -s https://demo.example.org/health
```

The first request can take a few seconds while Caddy fetches the certificate. `docker compose logs
caddy` shows what went wrong if it doesn't get one (usually DNS not pointing at the host yet, or
443 blocked).

To save typing, put `COMPOSE_FILE=docker-compose.yml:docker-compose.demo.yml` into `.env`. Then
plain `docker compose ...` uses both files.

### Updating

Copy or pull the new code, then run `up -d --build --force-recreate`. The database, the keys and
Caddy's certificates live in volumes and stay. `--force-recreate` is for Caddy: it reads its
Caddyfile only at start, and the file is mounted into the container, so a changed Caddyfile needs a
new container. From your machine, with `COMPOSE_FILE` in the host's `.env`, that is one command:

```bash
git archive HEAD | ssh deploy@demo.example.org \
  'tar -x -C /opt/buerge && cd /opt/buerge && docker compose up -d --build --force-recreate'
```

### Resetting by hand

The reset runs every day at `DEMO_RESET_UTC` (default `03:00`). To run one now:

```bash
docker compose exec api python -m app.demo
```

It empties every table, the audit log included, but not `daily_count` with the visitor counts. Then
it seeds one example human with a pledge and one example seal. The "Load an example seal" button on the verifier page hands out that seal.

## What protects it

**At Caddy.** TLS with automatic renewal, HSTS, `X-Content-Type-Options`, `Referrer-Policy`,
`X-Frame-Options`, no `Server` header, request bodies capped at 64 KB. Caddy also sets a strict
Content Security Policy where the app hasn't set one. Caddy writes no access log.

**In the app.** The same headers again as a fallback, and a strict CSP on every page
(`script-src 'self'`, no inline code, nothing from other hosts). That includes `/docs`: Swagger UI
is served from the app itself (`app/static/swagger/`), not from a CDN, so visitors' browsers only
ever talk to the demo. Pages put server data into the DOM as text, never as HTML.

**Rate limits per IP**, also in the app. Caddy's standard build has no rate limiting, so it lives
here:

| Bucket | Covers | Limit |
| --- | --- | --- |
| any | every `/api/` request | 300 per minute |
| create | new human, new reporter | 10 per 10 minutes |
| pledge | deposits | 20 per 10 minutes |
| issue | issuing a seal | 10 per 10 minutes |
| verify | checking a seal (also by ID), the agent action, the example seal | 60 per minute |
| report | reports, objections, arbitration | 20 per 10 minutes |
| audit_verify | the full audit chain check | 3 per minute |

On top of that, each address gets at most 5 humans, 5 reporters and 20 seals per UTC day, and the
whole demo stops taking new ones at 2000 humans, 2000 reporters or 10000 seals until the next reset.

These counters sit in the memory of the one API process (`app/store.py`). A restart clears them, and
with several copies of the API each would count on its own. For one small demo box that's
acceptable; anything bigger needs a shared store behind the same interface.

**Short timeframes.** In demo mode a seal is valid for at most 1 day, a deposit is at most 1000,
and the challenge window for reports is 5 minutes.

**Everything else:**

- No CORS headers, so browsers only allow calls from the demo's own origin. `CORS_ORIGINS` exists
  if another origin ever needs access.
- IP addresses are only held in memory for the limits. They are not stored in the database, and the
  overlay turns off uvicorn's access log, so they don't end up in container logs either.
- The database has no published port. The API has none either in the demo; only Caddy reaches it.
- A hybrid seal is about 5 KB and travels in the `Buerge-Seal` header, the request signature in
  `Buerge-Proof`. Caddy and uvicorn both accept headers that size without extra settings.
- The verifier page polls only while its tab is visible, every 12 seconds, and the audit chain
  state it shows is checked incrementally. The full check from the first entry is a separate call
  with its own limit.

## What the demo counts

`/stats` shows, per UTC day for the last 14 days, how often each page was loaded, which sites
visitors came from and how many accounts, seals and reports were created. `GET /api/v1/stats` returns
the same as JSON. The code is in `app/stats.py`.

- Only views of `/`, `/portal`, `/verifier` and `/docs` count: GET requests answered with 200.
  Static files and API calls don't.
- Of a `Referer` from another site only the host is kept, without `www.`, path or query. IP
  addresses, `localhost` and other names without a dot count as "other", and so does every host
  past the first 50 of a day. The demo's own pages send no `Referer` (`Referrer-Policy:
  no-referrer`), so moving around the demo doesn't show up there.
- Requests whose User-Agent looks like a crawler, a link preview or a script, or that have none,
  are counted as one number, "bots", and not as views.
- No IP address, cookie or User-Agent is stored. That's also why there is no number of unique
  visitors: telling one person who comes back from several people takes an identifier, and there
  isn't one.

The counts sit in memory and are added to the table `daily_count` once a minute and on shutdown.
A rush of visitors doesn't mean a database write per request, and a crash loses at most a minute.
The daily reset doesn't touch that table.

Anyone can send requests with a made-up `Referer`, and a public list of every host would put their
domain on the demo's page (referrer spam). So `/stats` and the API name only well-known sites
(`NAMED` in `app/stats.py`: search engines, social networks, Hacker News, GitHub) and show every
other host as "other". The full host names stay in the database, at most 50 a day.

## Load test

How much one small box carries, measured on a laptop (Windows 11, Docker Desktop) against the plain
stack from `docker-compose.yml`:

- the API container held to one CPU (`docker update --cpus 1 buerge-api-1`), one uvicorn process
  with its access log on, Postgres in its own container,
- hybrid seals,
- `DEMO_MODE` off, because all load came from one address and the per-IP limits would have
  answered it with 429,
- [Locust](https://locust.io) on the same machine, with `tests/load/locustfile.py`.

On Windows, point the load at `http://127.0.0.1:8010`, not `localhost`. `localhost` resolves to the
IPv6 address, and Docker Desktop's IPv6 port forwarding started timing out under a few hundred
connections while the app itself was fine.

### One call at a time

32 users, each sending the next request as soon as the last one is answered, 30 seconds per run.
The one core was busy the whole time, so the latency below is mostly time spent waiting in line.

| Call | Per second | Median | 95 % under |
| --- | --- | --- | --- |
| Issue a seal (portal, with account key) | 87 | 350 ms | 500 ms |
| Check a seal (`POST /api/v1/verify`) | 115 | 270 ms | 400 ms |
| Agent action: bound seal plus request signature | 109 | 280 ms | 430 ms |
| Status list (`GET /api/v1/status-lists/0`) | 201 | 160 ms | 260 ms |

No request failed. The signatures are a small share of that: on the same machine, ML-DSA-65 signs
in about 0.25 ms and verifies in about 0.05 ms, Ed25519 takes about 0.04 ms to sign and 0.11 ms to
verify. A seal check costs about 9 ms of CPU in total; most of it is Python, FastAPI, SQLAlchemy and
the database round trips. The status list comes from a cache, so it costs only the framework.

### Open verifier tabs

An open verifier tab asks for the latest reports, the actions feed and the audit log every 12
seconds. All tabs were opened within a few seconds, so the first round arrives as a burst; that is
most of the 95 % column at 400 tabs.

| Tabs | Requests per second | Median | 95 % under | Failed |
| --- | --- | --- | --- | --- |
| 400 | 102 | 14 ms | 0.8 s | 0 |
| 800 | 195 | 47 ms | 1.3 s | 0 |
| 1600 | 212 | 3.0 s | 5.2 s | 0 |

Around 800 tabs the one core is full. At 1600 the requests queue and answers take seconds, but
none fail. The audit log is the heaviest of the three calls (30 entries, about 11 KB).

### What gets tight

- **CPU of the one API process** comes first. More uvicorn workers would use more cores, but the
  rate limits, the replay cache for request signatures and the actions feed live in that process's
  memory (`app/store.py`), and so do the caches for the status list and the audit chain. With
  several workers each would keep its own, and a replayed request signature could get through on
  another worker. So the demo stays at one process until there is a shared store.
- **Database connections:** 5 plus 10 overflow per process. Enough at these numbers.
- **Found on the way:** the first run with 400 tabs wedged the app. A FastAPI dependency took a
  database connection and then waited for a free thread for the endpoint; with enough requests at
  once, all 15 connections sat idle in a transaction and nothing moved. Now only the endpoints touch
  the database, never a dependency (the rule is written down in `app/db.py`). The runs above are
  from after the fix.

For the demo that means: a small VPS with one or two cores carries a few hundred people with the
verifier open at the same time and around 100 seal checks a second. The per-IP limits keep a
single visitor far below that.

## Running it safely

This is a public service on your network, written as a prototype. Treat it like something that
will get poked at.

- Run it isolated: its own VM or container, in its own VLAN or DMZ, behind a firewall. Not in the
  same network as the rest of a homelab. Open only 443 towards it.
- Nothing on the box should matter. No other services, no shared credentials, no mounted shares.
- Keep the host updated, and rebuild the images now and then for base image fixes.

On pseudonymity: the domain should have WHOIS privacy and no name in it. Even then, the server's IP
is public and can be roughly geolocated, and the domain name shows up in the public Certificate
Transparency logs as soon as Caddy gets a certificate. If that's a problem, use a cheap VPS rather
than a home connection.
