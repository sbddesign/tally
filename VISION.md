# Vision

`tally` is a private, self-hostable accounting system built for a future where AI agents do most of the bookkeeping and humans need a clear, trustworthy window into the books.

It should feel simple in the browser, precise under the hood, and powerful when an agent is connected. The goal is not to recreate QuickBooks with a chatbot bolted on. The goal is to make a system where the human can understand their finances quickly and the agent can safely do the repetitive work against a ledger the user owns.

## What tally is trying to become

Tally should be the accounting engine for a household or small operation that wants:

1. Private books they can host themselves.
2. Plain-text, hledger-compatible financial truth.
3. A browser UI that answers the big questions without overwhelming people.
4. Agent-native workflows for categorization, cleanup, imports, planning, and review.
5. Bitcoin treated as a native financial reality beside fiat currencies.

The browser should help someone answer, within a few seconds: **what came in, what went out, what needs attention, and can I trust the numbers?**

The agent should handle the work behind that view: keeping categories tidy, importing structured transactions, inspecting anomalies, updating entries through validated tools, and helping the human understand the books.

## Principles

### 1. Agent-native, not agent-sprinkled

Tally is designed with agents as first-class operators. Human users can read the UI and find the information they need, but the bulk of management work should be possible through a dedicated agent connection.

That means features should usually be designed in this order:

1. What is the safe accounting operation?
2. What tool/API contract exposes it clearly?
3. How does the agent discover and execute it without guessing?
4. What does the browser need to show so a human can review, approve, or understand it?

Do not hide business logic in the UI. The browser is a window and control surface; the server tools are the operating surface.

### 2. Private and self-hostable first

The current product direction is self-hosting. A user should be able to run their own tally instance in a way that keeps their financial data private. If they choose to expose it insecurely or connect a cloud-backed agent, that is outside what the software can fully prevent, but the default architecture should respect local ownership and private deployment.

The built-in workflow keeps the agent local and talks only to the tally server. Dedicated external agent connections are explicit, revocable choices. Documentation and UI copy should make the data-sharing implications clear without fearmongering.

A hosted service might exist someday. If it does, the likely bar is closer to an end-to-end encrypted product than a conventional SaaS ledger. That is future work, not the current architecture.

### 3. The ledger is the durable truth

Every number should come back to hledger-compatible journal files the user owns. SQLite can cache, index, coordinate syncs, and store identity/control-plane metadata, but transactions and balances belong in the journal.

A tally feature is suspect if it creates a second source of financial truth. If the journal and the UI disagree, the journal wins and the UI is wrong.

### 4. Bitcoin is native

Bitcoin is not an afterthought or a plugin-shaped curiosity. Tally should handle BTC balances, fees, on-chain wallet imports, Lightning-style fee splits, and USD valuation with the same seriousness it applies to dollars.

Fiat currencies matter. Dollars matter. But Bitcoin should feel like a native commodity in the accounting model, not a stringly typed exception.

### 5. The human experience should be calm

Tally should not feel like QuickBooks: dense, modal, and intimidating. It should also not feel like raw hledger for the non-technical household member.

The browser experience should be easy, readable, and high-level first:

- plain-English labels before account paths;
- summaries before ledgers;
- attention items before tables;
- drill-down when needed;
- provenance always reachable, never shoved in someone’s face.

The user should be able to start broad and then zoom all the way down to postings, source IDs, files, sync runs, and commits.

### 6. Move quickly while the clay is wet

This project is still in a phase where shaping the product matters more than preserving compatibility with older releases. Do not break things carelessly, but do not overfit every change around legacy compatibility either.

Prefer small, working improvements with tests over large theoretical architecture. When a feature teaches us something, update the docs, tests, and tool contracts so the next change has a firmer floor.

Later, the project can become slower, stricter, and more stable. Right now the priority is making the product great.

## Feature construction guidance

When adding a feature, ask:

- Does this preserve the journal as source of truth?
- Can an agent perform the core operation through a clear tool/API contract?
- Does the operation preserve provenance, especially import IDs and book scope?
- Is the browser showing the human what they need to trust the result?
- Does this keep private/self-hostable deployment simple?
- Does this avoid collecting or exposing credentials outside operator-controlled surfaces?
- Does the UI stay calm for a non-technical household member?
- Are dangerous or irreversible actions explicitly confirmed and validated?

For agent-facing work, design for exactness. Agents should not infer source IDs, book IDs, account paths, or deletion targets when the system can force explicit values. A failed or ambiguous agent operation should stop cleanly rather than silently doing a nearby thing.

For UI-facing work, design for progressive disclosure. Lead with the understandable answer, then make the technical truth available one tap away.

## Current strategic bets

- **Local/private agents remain important.** The original agent harness for local models is still part of the identity of the project, even while development may use private hosted models to move faster.
- **MCP and HTTP agent connections matter.** Users should be able to bring capable agents to their books through dedicated credentials without handing over the operator key.
- **Book scope matters.** A household agent may need access to personal books without seeing business books. Scoping and revocation should be visible and enforced server-side.
- **Imports need exact identities.** Source-prefixed external IDs are accounting provenance, not cosmetic labels. Losing a prefix can create duplicate payments later.
- **The browser is for understanding and administration.** It should manage books, feeds, connections, and review surfaces, but routine bookkeeping work belongs to agent tools.

## Future possibilities

Possible future directions include:

- a hosted version with a privacy model strong enough for financial data;
- stronger local-model support and better prompt/eval loops;
- richer planning and review agents;
- categorization rules managed by agents and reviewed by humans;
- better Bitcoin wallet onboarding and commodity/holdings support;
- a browser-based agent chat or review surface.

These directions should not be blocked by today’s architecture, but they also should not be prematurely built into every feature. Keep the core simple: owned ledger, private deployment, clear tools, calm UI, exact provenance.
