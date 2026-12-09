# Agent Colony Evolution Plan (2026-12)

> **Non-claim lock:** This plan governs engineering architecture and measurement gates.
> Nothing here claims AGI, autonomous authority, novel theorems, or unproven capability lift.
> Every durable promotion remains bound by the Oracle, shifted holdouts, twin-control
> comparison, and explicit human authorization.

## Why evolve Agent Colony now

Agent Colony already proved two important things:

1. **Governance works:** strict separation of proposals (`cycle_telemetry.jsonl`) from keeps
   (`crystallized.jsonl`), Oracle vetoes (`FAIL kills keep`), shifted holdouts, one-writer-per-file
   exchange logs (Item 116), and a frozen twin control arm (`control/`).
2. **Scripted-only proposers hit a generalization ceiling:** `holdout_v2` honestly showed zero
   measured lift on unseen problems (coverage grew, generalization did not), and finite-window
   checks cannot catch far counterexamples (e.g., 29-digit Pell-991).

The highest-leverage evolution is **not** adding more civic ceremony or spinning off another repo.
It is connecting Agent Colony's proven governance loop into the wider **PEGASUS + NEXUS GATE**
ecosystem so frontier models (Codex, Grok, Antigravity/Gemini, Claude) and local PEGASUS models
can observe the colony and submit structured priors — while keeping the Oracle, control arm, and
human-authorize ceiling completely unchanged.

---

## Staged Roadmap

### Stage 1 — Governed MCP Bridge & Isolated Prior Channel *(Implemented in this release)*
- **Module:** `colony/mcp_server.py` (stdlib-only JSON-RPC 2.0 stdio MCP server; zero new dependencies).
- **Tools exposed (5, all bounded and non-authorizing):**
  - `colony_status` — read-only snapshot of arm state, external-priors switch, crystallized count,
    self-heal adoptions, and exchange receipt counts.
  - `colony_sense` — read-only sensory, Athanor H7, and recent-failure snapshot via `swarm_facade`.
  - `colony_recall` — read-only memory recall via `swarm_facade` plus recent `crystallized.jsonl` tail.
  - `colony_submit_prior` — appends a structured foreign prior receipt to a dedicated append-only
    file (`data/commons/exchange_nexus.jsonl`), honoring Item 116's one-writer-per-file rule.
    Every record is stamped `authorized: false`, `authority_transfer: false`, `status: "prior_only"`.
  - `colony_verify_invariants` — read-only verification that MCP writes stay isolated from
    `exchange.jsonl` and `crystallized.jsonl` and that control-arm isolation holds.
- **Exchange support:** `NEXUS_EXCHANGE` + `read_nexus_priors()` added to
  `colony/tools/symbiotic_exchange.py`.
- **Tests:** `tests/test_mcp_server.py` verifies protocol handshake, all 5 tools, fail-closed input
  validation, one-writer-per-file isolation, and non-authorization invariants.

### Stage 2 — Frontier-Seeded Conjecture Proposers *(Next — pending twin-control trial)*
- Connect `colony/mcp_server.py` to `nexus-gate/ecosystem.json` so Codex, Grok, Antigravity, and
  PEGASUS can inspect colony gaps (`colony_sense`, `colony_recall`) and propose candidate checks
  via `colony_submit_prior`.
- Keep `control/` completely blind to `exchange_nexus.jsonl` (`self_mod_enabled == False`).
- Measure on the twin scoreboard whether frontier-seeded priors produce real lift on unseen
  `holdout_v2` tasks — not just higher coverage.

### Stage 3 — Symbolic & Exact-Verifier Escalation *(Next)*
- Route finite-window Oracle survivors (such as Pell-991-class claims) through deterministic
  verifiers (`Perci` exact arithmetic / symbolic proof checks) before they can be promoted to
  `crystallized.jsonl`.
- Keep `not_tested` / `timeout` fail-closed.

### Stage 4 — Lineage Consolidation *(Governance cleanup)*
- Treat `agent-colony` as the single canonical evolutionary runner.
- Index spin-offs (`refugia`, `rhizome`, `atharium`, `map-geometry`) as archived research branches
  so all future receipts, holdouts, and twin-scoreboard evidence compound in one repository.

---

## Hard Invariants (Must Never Break)

1. **Proposal ≠ Keep:** No MCP call can write `crystallized.jsonl`, mutate `self_heal.json`, or
   set `authorized: true`.
2. **One Writer Per File (Item 116):** MCP writes only to `data/commons/exchange_nexus.jsonl`;
   CI's evolve job remains the sole writer of `data/commons/exchange.jsonl`.
3. **Control-Arm Purity:** The frozen `control/` arm never reads `exchange_nexus.jsonl`.
4. **Honest Measurement:** Any future capability claim requires a paired treatment-vs-control win
   on unseen holdout tasks, with full failure publication.
