# Roadmap

A direction, not a schedule. There are no dates here and no promises.

```mermaid
flowchart LR
  subgraph now [Prototype today]
    a1[I-am-real button]
    a2[One central server]
    a3[Traceable post-quantum seal]
    a4[Play money]
    a5[Arbitration button]
  end
  subgraph goal [Where it is going]
    b1[Proof from existing ID services]
    b2[No single operator]
    b3[Anonymous post-quantum proof]
    b4[Stablecoin pledge]
    b5[Decentralized arbitration]
  end
  a1 --> b1
  a2 --> b2
  a3 --> b3
  a4 --> b4
  a5 --> b5
```

## Today

The prototype has a human portal, a verifier page, an agent simulator, reports with a challenge
window and a reporter bond, and a hash-chained audit log. It runs as two containers. Seals are
signed with Ed25519 and ML-DSA-65 together and can be bound to the agent's own key. Websites can
check them without asking the server, from a published key list and a signed status list. The pledge
is play money, one server issues everything, and nobody checks who you are.

## An anonymous proof instead of a traceable seal

A website should learn only that the agent has a valid seal with a pledge behind it, not who the
human is. Seals shouldn't be linkable across websites, and revoking one shouldn't reveal the person
behind it either.

Onboarding should reuse existing proof-of-human services (the EU Digital Identity Wallet, World,
Self) rather than build another one. And it has to rest on established, reviewed constructions. No
home-made cryptography.

## No single operator

The end state is an open protocol that anyone can implement, not a service somebody owns. Nobody
should be able to switch it off, read along, or change the rules on their own. The rules for issuing,
checking and revoking seals need to be public.

## Post-quantum

A seal should still be trustworthy in twenty years. The prototype already signs every seal twice,
with Ed25519 and ML-DSA-65, and the scheme is a setting, so algorithms can change without starting
over. What's missing: SLH-DSA as a second post-quantum option, and above all a post-quantum version
of the anonymous proof. Anonymous credentials that survive a quantum computer are still mostly
research, and seals are already about 5 KB.

## Running it for real

Things that don't matter for a demo and do matter as soon as anyone relies on it:

- **A transparency log instead of the hash chain.** Today whoever runs the database can rewrite the
  whole chain. A Merkle tree with a signed checkpoint every few minutes, kept by independent
  witnesses, closes that: the operator can't change history without the witnesses noticing, and
  appending stays cheap. Certificate Transparency and Sigstore's Rekor work this way.
- **Keys in an HSM or a cloud KMS, and key rotation.** Today the keys are files. The key list
  already marks keys as active or verify-only, so old seals can keep checking out after a
  rotation; the rotation itself isn't built.
- **Database migrations** (Alembic) before any data has to survive an update. Today a schema
  change means starting with an empty database.
- **Seal size.** About 5 KB fits the usual header limits (often 8 KB), but not by much, and it goes
  along with every request. One option: the agent shows the full seal once, and after that only a
  short reference the site has cached.
- **A shared store** for rate limits, counters, the actions feed and the replay cache, so several
  copies of the API can run side by side. The code already goes through one small interface for
  that ([docs/architecture.md](docs/architecture.md)).

## A real pledge, no token of our own

The pledge moves from play money to an existing stablecoin. Bürge won't issue its own coin. When a
pledge is forfeited and where the money goes has to be clear to everyone.

## Fairness and disputes (open question)

The hardest open problem: who decides a report is legitimate, and how to avoid wrongful forfeiture. Two failure modes must be avoided together: griefing (false reports destroy pledges) and impunity (no one can enforce, so the pledge is worthless). The likely answer is a layered design, not a single judge:

- Objective, provable breaches are slashed automatically (an agent reuses one seal, or breaks a signed policy): no judge needed, but this covers only a narrow set.
- A report requires the reporter to stake a bond: upheld, the reporter is compensated; rejected, the bond is lost. False reports become expensive.
- No instant slash: a report only freezes the pledge and opens a challenge window. The human can dispute; undisputed means forfeited, disputed goes to arbitration.
- Subjective cases go to decentralized arbitration (staked, randomly drawn jurors who lose their stake for voting against the outcome), judging without a central authority.

Guards against wrongful forfeiture: freeze rather than destroy (refundable if overturned), graduated slashing instead of all-or-nothing, full transparency of reports and decisions, and an appeal path.

Honest limit: this makes wrongful forfeiture rare, costly and reversible, not impossible. "Who judges, neutrally?" is the deepest tension with the project's neutrality goal, and the main thing to solve before this is more than a prototype.

The prototype has the freeze, the challenge window and the bond. Arbitration is a pair of buttons
anyone can press, and there is no automatic slashing, no graduated slashing and no appeal yet.

## Other open questions

How big is a pledge, and what does one report cost? Right now every report forfeits the whole
pledge. One pledge per agent would be simpler; a shared pledge with partial deductions that escalate
on repeated abuse is probably fairer.

And who gets to change the protocol and its rules once nobody owns it? There is no good answer
yet.

If you have ideas or think this is wrong, open an issue. See [CONTRIBUTING.md](CONTRIBUTING.md).
