# Bürge

[![CI](https://github.com/toji-a7/buerge/actions/workflows/ci.yml/badge.svg)](https://github.com/toji-a7/buerge/actions/workflows/ci.yml)

A neutral, open liability layer for the human behind an AI agent.

A verified human deposits a pledge and vouches for their AI agent with it. Any website can check the
agent's seal. The vouching can be revoked, and if the agent is caught abusing it, the pledge is lost.

*Bürge* is German for "guarantor". Without the umlaut it's spelled *Buerge*.

> **Status: early prototype.** Play money and no real identity check. The seals carry real
> signatures, but one server issues them and can see who is behind each one. It shows the whole flow
> end to end, and that's all it does. Don't use it with real money or real personal data.

## Why

AI agents already act on the web for people. They post, order, book and write. A website on the
receiving end wants to know two things: is there a real human behind this agent, and does anyone
answer for what it does?

Proof-of-human services cover the first question. Bürge is about the second one, economic
responsibility for what an agent does.

## What's different

Bürge is meant to belong to no company and no state, and the code is open so you can check what it
does. The proof-of-human networks that exist today (World, Self, Humanity Protocol) all have a
company behind them.

It's about liability, not just identity. "Is this a human?" isn't enough; the question is who stands
behind this agent and what they lose if it misbehaves.

It should also last. A seal you issue now should still mean something in decades, so the real design
needs post-quantum cryptography from the start.

Bürge doesn't compete with proof-of-human services like Self, World or the EU Digital Identity
Wallet. It takes them as input and sits on top.

## How it works

```mermaid
flowchart LR
  A[Human] -->|1 - deposit pledge| B[Buerge]
  B -->|2 - issue seal| C[AI agent]
  C -->|3 - act with seal, signed request| D[Website]
  B -. public keys and status list, cacheable .-> D
  D -->|4 - report abuse| B
  B -. pledge frozen, forfeited if upheld .-> A
```

1. A human shows they're real and deposits a pledge.
2. They issue a seal for each of their agents and bind it to the agent's own key. The agent sends
   the seal along with every action and signs each request with that key.
3. The website checks the seal itself: the signatures against Bürge's published keys, the seal's
   entry in a signed status list (valid, pledge frozen, no pledge left, void), and the request
   signature. Both files are public and cacheable, so the website doesn't have to ask Bürge about
   each seal. It can also just ask, which is what the verifier page does.
4. If the agent misbehaves, the website reports it and puts down a small bond. The pledge is frozen
   and the human gets a few minutes to object. No objection: the seal is blocked, the pledge is
   forfeited and goes to the reporter with their bond. Objection: the report goes to arbitration,
   and if it's rejected the reporter loses the bond. Either way the human's other seals stay valid,
   but after a forfeit nothing backs them until a new pledge comes in.

| A valid seal, bound to its agent | A report is running: pledge frozen |
| --- | --- |
| ![Verifier page: every check passed, and the seal taken apart](docs/verifier-valid.png) | ![Verifier page: the pledge is frozen, with the time left to object](docs/verifier-frozen.png) |

### Seals

A seal carries two signatures over the same content: Ed25519 and ML-DSA-65 (FIPS 204, post-quantum).
Both have to verify. If one of the two algorithms falls, the other still holds. The format is a JWS
with the ML-DSA signature as an extra part, so the classic half is an ordinary EdDSA token. Classic
only and post-quantum only exist as settings, mainly for comparison.

The price is size: a seal is about 5 KB, almost all of it the ML-DSA signature. It still fits in
an HTTP header, though not with much room to spare.

The issuer's public keys are listed at `/.well-known/buerge-keys.json`, as a JWK set. Each seal names
its key by ID, so old keys can stay in the list as verify-only once there is rotation.

Each seal also points to its entry in a status list: one small file, modelled on the W3C Bitstring
Status List, with two bits for every seal. It's signed like a seal and may be cached for a minute.
A website that holds the key list and the status list checks seals on its own, and Bürge doesn't
learn who checked which seal when. [examples/verify_offline.py](examples/verify_offline.py) does
exactly that, with nothing but `cryptography` and the standard library.

A seal can be bound to its agent. The agent has its own Ed25519 key, the seal names it, and the
agent signs every request the way DPoP (RFC 9449) does it: method, URL, time, a one-off ID and a
hash of the seal. A site that has seen the seal can't use it, because it can't sign as the agent.

All signatures come from [pyca/cryptography](https://cryptography.io/). Nothing in here is
home-made crypto.

### Reports and the audit log

Every state change (account, pledge, seal, report, objection, decision) goes into an append-only log
where each entry includes the hash of the one before. The verifier page shows it and checks the
chain. That makes quiet edits visible, but it doesn't stop whoever runs the database from rewriting
the whole thing.

## What it is and isn't

It's a prototype you can run, to show the idea and argue about it: a human portal, a verifier page,
an agent simulator and an abuse report. It is not a product, a payment system or an identity
provider.

## Current limits

- The pledge is play money, just a number in a database.
- "I am real" is a button. There's no identity check.
- One server holds the signing keys and knows which human issued which seal, so nothing here is
  anonymous.
- Everything runs on one central server, which for now is the opposite of neutral. The formats are
  meant to let it spread out later; [docs/architecture.md](docs/architecture.md) says how.
- Binding a seal to its agent is optional in the portal. A seal issued without an agent key is a
  bearer token: any site the agent shows it to could use it until it expires.
- A verifier working from a cached status list sees a freeze or a block up to a minute late, or up
  to five minutes if it keeps the list as long as its signature allows.
- Arbitration is two buttons anyone can press. What a fair decision looks like is the big open
  question (see the roadmap).
- The forfeited pledge simply goes to the reporter. That's a placeholder, not a considered rule.
- Accounts are a random key kept in the browser. There's no login, and a lost key is a lost
  account.

## Where it's going

After the prototype: an anonymous proof instead of a seal the server can trace, no single operator,
real arbitration, and a pledge in a stablecoin instead of play money. The hardest open part is
deciding fairly when a report is legitimate. See [ROADMAP.md](ROADMAP.md).

## Try it

**Public demo: [buerge.app](https://buerge.app)** (public demo - data resets daily - play money -
do not enter anything real)

The demo counts page views, the sites visitors came from (host name only) and new accounts, seals
and reports per day, shown on [buerge.app/stats](https://buerge.app/stats); it stores no IP
addresses, cookies or user agents, so it can't tell how many different people visited.

To run it yourself you need Docker with Docker Compose.

```bash
cp .env.example .env          # demo values are fine locally
docker compose up --build
```

Then open http://localhost:8010, which links to the human portal and the verifier page.

It runs with Docker Compose on any host. On a server, put your own random password into `.env`
first. [docs/development.md](docs/development.md) covers the settings, the API, the tests and the
agent simulator, [docs/architecture.md](docs/architecture.md) the parts and how they would scale.
[docs/demo-deploy.md](docs/demo-deploy.md) describes how the public demo is set up.

## How it's built

Bürge is built with heavy use of AI coding assistants. The idea, the design and the decisions are mine.

## Contributing

Feedback and criticism are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE)
