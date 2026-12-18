# Colony learning loop

The colony proposes trials from public method cards and from its
own failures. Hive's deterministic vote chooses at most one legal
op. A change is **kept** only when the self-heal trial window is
strictly better than its baseline *and* the twin control does not
lead on Oracle passes or verified depth. Fitness alone never
decides a keep. Reverts and voids are recorded too. This is not
AGI, not a novel theorem, and not a breakthrough claim.

- Method cards tried: **4**
- Kept: **37**
- Reverted (including twin-not-better): **47**
- Voided (environment changed mid-trial): **28**
- Inconclusive (no signal in either window; not counted against the action): **6**
- Proposed this snapshot: **13**
- Waiting on a twin judgment: **0**
- Hive decision deferred **1** times (`add_skip_rule:cycles=8:target_kind=already_held_range`), waiting on a clean 6-cycle window (same Wilson 700‰ gate).
- Hive shadow picks: resolved 1, correct 0, pending 199, accuracy 0‰

## Per method card

| Card | Method | Tried | Kept | Reverted | Keep rate |
| --- | --- | ---: | ---: | ---: | ---: |
| `mc_407ba78c887c` | Spend a bounded share of attention on less-used desks and targets. | 1 | 0 | 1 | 0‰ |
| `mc_bacbbd75d04b` | Perturb candidate claims a little more widely (annealing-style search). | 1 | 0 | 1 | 0‰ |
| `mc_ce948e178945` | Stop a perturbation run sooner when it stops paying (early stopping). | 6 | 6 | 0 | 1000‰ |
| `mc_e170e02332fe` | Remember already-tried targets for longer before retrying them (longer working memory). | 3 | 2 | 1 | 666‰ |

## Per op family

| Family | Tried | Kept | Reverted | Keep rate |
| --- | ---: | ---: | ---: | ---: |
| `set_knob:deep_digits` | 6 | 5 | 0 | 833‰ |
| `set_knob:deep_seconds` | 2 | 0 | 1 | 0‰ |
| `set_knob:evaluation_window` | 13 | 3 | 9 | 230‰ |
| `set_knob:fast_term_cap` | 7 | 4 | 0 | 571‰ |
| `set_knob:gf_term_cap` | 33 | 10 | 16 | 303‰ |
| `set_knob:park_cycles` | 21 | 4 | 9 | 190‰ |
| `set_knob:perturb_cooldown_cycles` | 3 | 0 | 2 | 0‰ |
| `set_knob:perturb_epsilon` | 2 | 0 | 1 | 0‰ |
| `set_knob:perturb_max_cycles` | 6 | 6 | 0 | 1000‰ |
| `set_knob:routing_explore_weight` | 1 | 0 | 1 | 0‰ |
| `set_knob:step_size` | 15 | 3 | 7 | 200‰ |
| `set_knob:unused_menu_cycles` | 3 | 2 | 1 | 666‰ |

## Recent outcomes

- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261214T153844Z_28611e` (baseline 14.0, trial 45.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261214T192733Z_ee516f` (baseline 40.0, trial 21.0)
- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261215T041108Z_7799e2` (baseline 15.0, trial 41.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261215T080244Z_bf1f7d` (baseline 39.0, trial 18.0)
- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261215T174853Z_f16ac1` (baseline 19.0, trial 40.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261215T224638Z_1eb938` (baseline 41.0, trial 15.0)
- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261216T162351Z_4ec1b4` (baseline 19.0, trial 52.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261216T214757Z_7a5ee2` (baseline 45.0, trial 31.0)
- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261217T033318Z_d84fad` (baseline 21.0, trial 42.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261217T092139Z_f99dde` (baseline 40.0, trial 39.0)
- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261217T163353Z_5607b6` (baseline 19.0, trial 52.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261218T000210Z_939ef2` (baseline 36.0, trial 33.0)

## Reading breadth (knowledge library)

knowledge: 1443 papers across 14/14 fields, 721 concepts, 335 cards formed, 4 tested, 2 kept.

| Field | Papers | Concepts | Cards formed | Cards tested | Cards kept |
| --- | ---: | ---: | ---: | ---: | ---: |
| automated_reasoning | 151 | 24 | 5 | 0 | 0 |
| cognitive_science | 29 | 12 | 11 | 1 | 1 |
| consciousness_self_models | 42 | 29 | 3 | 0 | 0 |
| learning_theory | 69 | 73 | 3 | 0 | 0 |
| mathematics | 265 | 1 | 1 | 0 | 0 |
| meta_learning | 73 | 50 | 17 | 0 | 0 |
| multi_agent_systems | 39 | 16 | 4 | 0 | 0 |
| neural_architecture | 193 | 137 | 21 | 0 | 0 |
| open_endedness | 143 | 142 | 145 | 0 | 0 |
| optimization_search | 118 | 128 | 63 | 1 | 0 |
| physics_complex_systems | 79 | 21 | 4 | 0 | 0 |
| recursive_self_improvement | 131 | 13 | 14 | 0 | 0 |
| self_learning_loops | 77 | 46 | 18 | 2 | 1 |
| swarm_collective_intelligence | 34 | 29 | 26 | 0 | 0 |

## Architecture ideas (proposals for a human-built PR; never auto-executed)

- `novelty_archive` — 149 papers (consciousness_self_models, mathematics, neural_architecture, open_endedness, optimization_search, recursive_self_improvement): Keep an archive of behaviourally different claim forms and prefer under-explored ones (novelty/quality-diversity archive).
- `specialist_routing` — 113 papers (automated_reasoning, neural_architecture, physics_complex_systems, recursive_self_improvement): A gating step that sends each target to a specialist desk (mixture-of-experts style routing).
- `swarm_topology` — 42 papers (automated_reasoning, consciousness_self_models, multi_agent_systems, neural_architecture, open_endedness, optimization_search, physics_complex_systems, recursive_self_improvement, self_learning_loops, swarm_collective_intelligence): Several improver agents propose over one shared candidate pool and a vote picks one (swarm/consensus topology).
- `self_play_challenger` — 40 papers (recursive_self_improvement, self_learning_loops): A challenger role that generates harder variants of solved targets for the solver desks (self-play curriculum).
- `meta_controller` — 29 papers (meta_learning, neural_architecture, recursive_self_improvement, self_learning_loops): A meta-level desk that learns which kinds of self-heal trials tend to win and orders trials accordingly.

Not AGI. Not discovery. Human authorize still required for durable accepts.

