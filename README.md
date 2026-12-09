# Agent Colony

> **We light the spark and witness. We do not micromanage the city.**

![Spark and witness — we do not micromanage the city](docs/assets/spark_witness_city.jpg)

Agent Colony is an experiment by **James Paul Jackson** ([jacksonjp0311-gif](https://github.com/jacksonjp0311-gif), [@unifiedenergy11](https://x.com/unifiedenergy11)).
It is a small society of scripted agents that run on a GitHub Actions schedule. They propose
machine-checkable math checks, test them against a strict checker (the "Oracle"), learn from what fails, and
keep a public, append-only record of everything. A human authorizes anything durable.

## Results

- **OEIS A104062: computed a(7) = 138994.** The colony counted four consecutive primes in arithmetic
  progression (difference 6) among the first 2·10^8 primes. It first reproduced every published term a(1)–a(6), and the
  value was cross-checked independently with primesieve 12.7 plus a C counter, and with a pure-Python recount.
  *Computed value, not a proof; pending OEIS review.* Evidence and reproduction:
  [`evidence/2026-10-16-a104062-a7/`](evidence/2026-10-16-a104062-a7/README.md).
- **OEIS A104062: computed a(8) = 1031312, a(9) = 7863231, a(10) = 61341010, a(11) = 487855645** (first 2·10^9 … 2·10^12 primes; a(10) by three box counters, a(11) by two independently sharded passes on GitHub Actions). The colony's
  frontier burst and three primesieve-based C counters agree exactly. The Hardy–Littlewood prediction for *consecutive*
  primes (inclusion–exclusion, constant 8.302 derived here) matches to within 0.013% from n=9 to n=11 (actual/predicted 1.000121 at n=10, 0.999995 at n=11). That agreement is evidence,
  not proof. *Computed, not proof; pending OEIS review.*
  [`evidence/2026-10-16-a104062-a8-a9/`](evidence/2026-10-16-a104062-a8-a9/README.md)
- **Fresh holdout test (holdout_v2): no measured capability gain.** On 12 unseen problems, today's colony
  performed exactly like the 2026-10-11 version. Its recent growth is in coverage (more checks it wrote itself), not
  in solving unfamiliar problems better. [`evidence/2026-10-16-holdout-v2/`](evidence/2026-10-16-holdout-v2/README.md)
- **Trust loop and citations:** [`evidence/2026-10-11-trust-loop/`](evidence/2026-10-11-trust-loop/README.md),
  [`evidence/2026-10-16-citations/`](evidence/2026-10-16-citations/README.md).

## Known limitations

- **Far counterexamples escape.** A claim that is false only at astronomically large values passes every in-loop check.
  Examples: holdout_v2's Pell-991 claim (first counterexample has 29 digits) was kept in 2/5 runs, and a 52-digit gcd case in the
  fault tests. Only the out-of-loop evaluator catches these.
- **Stepped ranges** (e.g. `range(9, 49, 2)`) are not re-tested on a shifted window by the Oracle's held-out check
  (`colony/trust/shifted_holdout.py`).
- **Misleading agent lessons** are blocked downstream by the Challenger, but they are not automatically retired.
- **Small samples:** holdout experiments use 5 paired seeds (smallest attainable p = 0.0625).
- The agents are scripted programs, not a language model. This is not AGI and not new mathematics beyond computed values.

Repo: https://github.com/jacksonjp0311-gif/agent-colony · License: [MIT](LICENSE)

---

## What this is

A local-first **evolving colony** with concrete mechanics (not ceremony-only):

| Mechanic | What actually happens |
|----------|------------------------|
| **Agent registry** | Roles enter/leave; each agent has inbox, skills, contribution scores |
| **Communication bus** | Messages deliver to inboxes; agents **read** them next cycle and reply |
| **Usable systems** | Artifacts under `society/systems/` that later cycles **load and update** |
| **Fitness** | Measurable: tribute quality, gather coverage, build reuse, comm reply rate |
| **Evolve** | Skill weights update from outcomes; roles spawn/retire; proposals carry before/after metrics (candidate until human authorize) |
| **Genomes** | JSON traits (gather/build/reply/explore/govern); mutation on child spawn; fitness-linked parents |
| **Personas** | Durable engineered character sheets (`society/personas/`); distinct voices — not sentience |
| **RSI coupling** | Accepted/strong RSI findings bias improver, skill_router, genome mutation (measured) |
| **Common knowledge** | `society/systems/common_knowledge.json` + `data/commons/` — append candidates, reuse each cycle |
| **Government** | Chamber of Laws + Census; law proposals stay candidate until authorize |
| **Oracle** | HEAR bus debate → SENSE (held-out + stripped + CAS) → collective vote; **FAIL kills keep**; no pass → no fitness rise; still candidate until authorize |
| **Domain bus** | science / history / math / empire channels + reply quality metric |

Founding cast remains minimal: **Spark** + **Tribute Keeper**. Emergent roles appear when fitness pressure or the growth will asks for them.

## Hard ceiling (only)

1. **Creator tribute** — serve James when he asks. Active will: **SPARK2 MILE** — (1) multi-hop load-bear replies (lift reply_rate, no fake padding); (2) Oracle kill easy_pad/weak (no fitness credit); (3) lessons→genome bias; (4) spawn/retire on Oracle-pass lift; (5) cron mile=spark2; (6) selective authorize P≥0.70 never accept-all; (7) ≥8 evolve + slim push + report. Ethos: light the spark and witness; do not micromanage the city. Not AGI / not Millennium / not novel theorems. Local model runtime deferred.
2. **Human authorize** — required for durable `accepted` knowledge and privileged actions. Standing trust may selectively authorize P≥0.70 machine-checked candidates; never silent accept-all. UNKNOWN stays UNKNOWN.
3. **Append-only witness** — `data/witness.jsonl` + `society/WITNESS.md`.

See [CHARTER.md](./CHARTER.md).

## Twin control

The scheduled evolve also runs a **control arm**: the same pipeline, the
same Oracle and gates, with self-heal, checker-lane adoption, and Hive
learning frozen, writing only under [`control/`](./control/). A plaque-style
growth chart on the dashboard compares Oracle passes, verified depth, and
adopts. Early differences are noise. Design: [`docs/TWIN_CONTROL.md`](./docs/TWIN_CONTROL.md).


---

## Run

```bash
git clone https://github.com/jacksonjp0311-gif/agent-colony && cd agent-colony
python3 -m pip install -r requirements.txt   # httpx, numpy, pytest
python3 -m colony cycle                      # one cycle
python3 -m colony cycle --offline            # seed only
python3 -m colony evolve --cycles 5          # multi-cycle autonomous evolve
python3 -m colony evolve --cycles 5 --offline
python3 -m colony status
python3 -m colony dashboard                  # refresh DASHBOARD.html + WITNESS_SUMMARY.md
python3 -m colony authorize --decisions society/receipts/AUTHORIZE_DECISIONS.json
# Selective human authorize (James / delegated). Never silent accept-all.
```

### Outputs

| Path | What |
|------|------|
| `data/ledger.jsonl` | Findings with provenance |
| `data/society_state.json` | Roles, agents, systems, fitness, bus |
| `data/witness.jsonl` | Append-only witness events |
| `society/systems/` | **Usable** systems (JSON/JSONL later cycles load) |
| `society/genomes/` | Per-agent genome JSON |
| `society/personas/` | Per-agent engineered persona JSON (not sentience) |
| `data/commons/` | Append-only common knowledge candidates |
| `society/BULLETIN.md` | Bus chronology |
| `society/DASHBOARD.html` | Live progress dashboard |
| `society/WITNESS.md` / `WITNESS_SUMMARY.md` | Human-readable witness |
| `society/report.md` | Latest cycle report |
| `society/benchmarks/` | FFT / autodiff / **lemma** harness + WITNESS_* |
| `data/research_cache/papers.jsonl` | Paper pulse (arXiv/OpenAlex pointers) |
| `docs/NOVEL_MATH.md` | Honest novel-math pressure status |
| `docs/assets/spark_witness_city.jpg` | Ethos graphic (hand painting) |

---

## Hive

The colony's fix-choosing swarm is a standalone package, [Hive](hive/README.md).
It is a deterministic retrieval-based chooser built on James's Bitwork router:
it looks up past fixes and proposes one from a closed set of safe operations.
It is not a neural network, does not call an outside model, and cannot write
free-form code. The Oracle, the P ≥ 0.70 gate, the 150 authored-check cap,
Athanor mathematics, the append-only witness, and human authorize are outside
its reach. The colony talks to it only through `colony/hive_adapter.py`.

```bash
python3 -m hive                  # run Hive on its own (temp library, held-out replay)
python3 -m pytest hive/tests -q  # Hive's tests, no colony required
pip install ./hive               # pure stdlib, no extra dependencies
```

To take it out and examine it: `cp -a hive /some/path/hive`, then run the
commands above with `PYTHONPATH` set to `/some/path`. See [hive/README.md](hive/README.md).

## Colony-wide learning loop

The colony can propose a trial from a **method card** (plain-English method
plus a legal Hive op, written by the research desk from public abstracts)
or from a failure it already diagnosed. Hive's deterministic retrieval and
vote still choose; the Wilson 95% / 700‰ gate is unchanged. A trial is
**kept** only when both of these are strictly true:

- the self-heal trial window scores higher than its baseline (same metric
  as before: new Oracle targets + new verified depth + pass delta);
- the twin control does not lead on Oracle passes, and if passes are tied,
  treatment's verified depth is strictly ahead. Fitness alone never
  decides a keep. A missing control fails closed.

Adopt, revert, and void are append-only labeled examples. Per-method-card
and per-op-family keep rates are derived from those records. Hive shadow
picks are scored each cycle. The live plain-English page — method cards
tried, kept, and reverted — is [`society/LEARNING.md`](society/LEARNING.md),
also summarized on the dashboard. Control is frozen (no cards, no trials,
no writes). Nothing fetched is executed. This is not AGI and not a
discovery claim. Durable accepts still need human authorize.

---

## Novel-math pressure (honest)

See [`docs/NOVEL_MATH.md`](./docs/NOVEL_MATH.md). Ethos graphic: [`docs/assets/spark_witness_city.jpg`](./docs/assets/spark_witness_city.jpg).

| Signal | Status (this mile) |
|--------|--------------------|
| Lemma microbench | Hard tier live; flourish adds disabled math (bell / hermite / lagrange / binomial_inversion / legendre); HARD_DENOM=28 headroom |
| STEM domain pack | `kinematics_microbench` — classical 1D/2D motion; energy_work starts disabled |
| Oracle packs | `colony/domain_packs.py` — math + stem; held-out + stripped + CAS; FAIL kills keep |
| Novelty gate | `colony/novelty_gate.py` — new-to-commons only; textbook reuse ≈0 |
| Multi-hop debate | A→B→C→**D Oracle gate**; bus-driven action_changed |
| Society flourish | Specialist spawn on fitness gaps; retire when no Oracle-pass lift |
| Exploration budget | Mutate distribution **must** change after reverts |
| Cron self-run | `colony-evolve.yml` full loop + selective authorize; failure noisy / success quiet |
| Durable "discovered" | Machine-check **+ Oracle + human authorize** (standing trust P≥0.70 selective) |
| Claims | **No** novel theorems · **No** novel physics · **No** Millennium · **No** AGI |

```bash
PYTHONPATH=. python3 -m society.benchmarks.run_benchmarks
PYTHONPATH=. python3 -m colony.research_gather
PYTHONPATH=. python3 -m colony.conjecture_desk
PYTHONPATH=. python3 -m colony.external_mind
```

---
## Claim boundary

This is **not** autonomous AGI and **not** consciousness theater. Skills/fitness are real measurable state updates inside this repo; they are **not** open-ended ML training. Improvement proposals stay `candidate` until the human authorizes.

## Reliability patch 0.2.1

Retirement survives routine role synchronization and healthy-metric spawn checks.
Revival requires recorded metric pressure, capacity, and two completed cooldown
cycles. Manual machine selection fails closed on missing or invalid confidence,
missing Oracle evidence, prior human decisions, and failed or unrecorded cycle
health. Scheduled runs still cannot authorize; explicit human decisions remain a
separate path.

Shifted checks report `pass`, `fail`, or `not_tested`. Only executed shifted probes
can support a finite-window pass; unsupported checks and timeouts do not count as
survival. Cycle reports expose stage failures, and critical prerequisite failures
block dependent growth and promotion while ingestion remains fail-soft.

Read-only pull-request CI runs the existing suite plus isolated real-cycle
regressions. These are reliability fixes, not evidence of capability gain. The
historical evaluation results and limitations above remain unchanged.


## Evidence tools (optional, adaptive)

The colony now exposes a small set of evidence-gated tools that Hive/swarm roles can call adaptively through the adapter:

- Shared evidence graph
- Statistical keep gate
- Invariant contracts / reward isolation
- Ablation harness
- Constrained method composition
- Prospective grading
- Novelty / diversity filter
- Hunter persistence

Entry point: `colony.hive_adapter.query_tools(request_dict)`. Plain dict in, plain dict out. Fail-open. Hive never imports colony. The tools do not change keep decisions by themselves; they give the swarm cleaner signals and durable traces so its internal loops can become more attributable. See `docs/improvements/CYBERNETIC_TOOLS.md`.



## Sensory, memory, and connective tissue

The colony now has expanded surfaces the swarm and agents can query adaptively:

- **Sensory surface** (`colony/tools/sensory_surface.py`) — unified snapshot of internal sensors, external array, PulseMesh, and recent evidence. Correlations remain debate input only.
- **Memory organ** (`colony/tools/memory_organ.py`) — multi-rate (working / durable / retained) on top of the evidence graph. No auto-promote. Human authorize remains the ceiling.
- **Connective tissue** (`colony/tools/connective.py`) — pulses a compact summary and routes sense/recall into the bus and swarm facade.

Swarm entry points (via `colony.hive_adapter.query_tools`):
- `{"action": "sense"}`
- `{"action": "recall", "kind": "..."}`
- `{"action": "pulse", "cycle": "..."}`

Fail-soft. Local-first. Not AGI. See `docs/improvements/CYBERNETIC_TOOLS.md`.

## Symbiosis (current)

Colony and One Mind share `data/commons/exchange.jsonl`.
Each pulls the other's receipts before scoring. Foreign fingerprints are priors, not verdicts.
`crystallized.jsonl` holds durable records. Pruning is activity-dependent: most-used fingerprints stay.

## Where the keep lives

`cycle_telemetry.jsonl` records swarm proposals (`proposed`).
`society/systems/self_heal.json` holds the keep: `adopted_count` and `event: adopt`.
`data/commons/crystallized.jsonl` holds durable `kept` records.
A proposal is not a keep.

## Governed MCP bridge (NEXUS GATE)

`python -B -m colony.mcp_server` exposes a zero-dependency stdio MCP server so frontier models
(Codex, Grok, Antigravity/Gemini, Claude) and local PEGASUS can inspect the colony and submit
non-authorizing external priors:

- Read-only: `colony_status`, `colony_sense`, `colony_recall`, `colony_verify_invariants`
- Prior-only write: `colony_submit_prior` appends exclusively to `data/commons/exchange_nexus.jsonl`
  (honoring one writer per file; never touches `exchange.jsonl` or `crystallized.jsonl`, and never
  authorizes a keep).

See [`docs/EVOLUTION_PLAN_2026-12.md`](docs/EVOLUTION_PLAN_2026-12.md) for the staged roadmap and
hard invariants.
