# Architecture

Today Bürge is one FastAPI process and one PostgreSQL database. This page describes the parts, what
the public formats are, and how it would scale. Nothing below beyond "Today" is built.

## Today

- `api`: one uvicorn process. It serves the pages, issues seals, takes reports, runs the dispute
  rules, keeps the audit log and publishes the key list and the status lists.
- `db`: PostgreSQL. Accounts, seals, reports and the audit log.
- In the memory of the API process: rate limits, daily counters, the recent agent actions and the
  replay cache for request signatures (`app/store.py`), plus short caches for the status lists and
  the audit chain check.
- The signing keys: two 32-byte seeds in a directory (`SEAL_KEY_DIR`).

On one core it issues about 85 seals a second and checks about 115 (numbers and setup in
[demo-deploy.md](demo-deploy.md#load-test)). The signatures are a small part of that; most of the
time goes to Python, the framework and the database.

## The public formats

These are what other people would build against, so they are fixed now and versioned:

- the API under `/api/v1/`
- seals: header with `kid`, `typ` and `ver`, claims described in `app/seal.py`
- the key list at `/.well-known/buerge-keys.json` (a JWK set; each key active or verify-only)
- status lists at `/api/v1/status-lists/{n}` (`app/statuslist.py`)
- request signatures in the `Buerge-Proof` header (`app/proof.py`)

## How it scales

The point of the key list and the status lists is that checking a seal doesn't need Bürge. Checks are
by far the most frequent operation, so they shouldn't all go through one server.

```mermaid
flowchart LR
  subgraph Issuer
    I1[API copy] --- DB[(PostgreSQL)]
    I2[API copy] --- DB
    I1 --- S[(shared store)]
    I2 --- S
  end
  H[Human] -->|pledge, issue seal| Issuer
  W[Website] -->|report abuse| Issuer
  Issuer -->|key list, status lists| C[CDN or any static host]
  C -->|fetched now and then| W
  A[AI agent] -->|seal + signed request| W
```

- **Issuer**: issues seals, takes reports and objections, decides deadlines, publishes the key list
  and the status lists. Writes are rare compared with checks. Several copies of the API can run
  behind a load balancer against the same database, if they share two things: the same key set
  (mounted from outside, `SEAL_KEYS_AUTOGENERATE=false`), and a shared store for limits, counters,
  the actions feed and the replay cache, instead of `MemoryStore`. The store interface in
  `app/store.py` is small for that reason; nothing else in the code knows where the counters live.
- **Verifiers** (websites): fetch the key list rarely and the status list about once a minute, and
  check every seal and request signature locally. A status list can sit on a CDN; it's the same file
  for everyone and signed, so wherever it comes from, it can't be changed unnoticed.
- **Replay protection** is the verifier's own business: each website remembers the request
  signatures it has seen in the last minute or so. The API's own agent endpoint uses the store.

What breaks first on the issuer side, in order: CPU in the one process (more copies help), then the
database. The status list query reads the seals of one list (131,072 positions) and is cached, so it
grows with the number of seals, not the number of checks.

Not built and not planned for the prototype: Kubernetes, microservices, several regions, sharding,
a chain of its own. The road away from one operator is in the [roadmap](../ROADMAP.md): an
anonymous proof instead of traceable seals, and a transparency log instead of the hash chain.
