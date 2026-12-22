# Colony learning loop

The colony proposes trials from public method cards and from its
own failures. Hive's deterministic vote chooses at most one legal
op. A change is **kept** only when the self-heal trial window is
strictly better than its baseline *and* the twin control does not
lead on Oracle passes or verified depth. Fitness alone never
decides a keep. Reverts and voids are recorded too. This is not
AGI, not a novel theorem, and not a breakthrough claim.

- Method cards tried: **4**
- Kept: **42**
- Reverted (including twin-not-better): **50**
- Voided (environment changed mid-trial): **28**
- Inconclusive (no signal in either window; not counted against the action): **6**
- Proposed this snapshot: **13**
- Waiting on a twin judgment: **0**
- Hive decision deferred **1** times (`add_skip_rule:cycles=8:target_kind=already_held_range`), waiting on a clean 6-cycle window (same Wilson 700‰ gate).
- Hive shadow picks: resolved 100, correct 0, pending 77, accuracy 0‰

## Per method card

| Card | Method | Tried | Kept | Reverted | Keep rate |
| --- | --- | ---: | ---: | ---: | ---: |
| `mc_407ba78c887c` | Spend a bounded share of attention on less-used desks and targets. | 1 | 0 | 1 | 0‰ |
| `mc_bacbbd75d04b` | Perturb candidate claims a little more widely (annealing-style search). | 1 | 0 | 1 | 0‰ |
| `mc_ce948e178945` | Stop a perturbation run sooner when it stops paying (early stopping). | 6 | 6 | 0 | 1000‰ |
| `mc_e170e02332fe` | Remember already-tried targets for longer before retrying them (longer working memory). | 5 | 4 | 1 | 800‰ |

## Per op family

| Family | Tried | Kept | Reverted | Keep rate |
| --- | ---: | ---: | ---: | ---: |
| `set_knob:deep_digits` | 6 | 5 | 0 | 833‰ |
| `set_knob:deep_seconds` | 2 | 0 | 1 | 0‰ |
| `set_knob:evaluation_window` | 13 | 3 | 9 | 230‰ |
| `set_knob:fast_term_cap` | 7 | 4 | 0 | 571‰ |
| `set_knob:gf_term_cap` | 39 | 13 | 19 | 333‰ |
| `set_knob:park_cycles` | 21 | 4 | 9 | 190‰ |
| `set_knob:perturb_cooldown_cycles` | 3 | 0 | 2 | 0‰ |
| `set_knob:perturb_epsilon` | 2 | 0 | 1 | 0‰ |
| `set_knob:perturb_max_cycles` | 6 | 6 | 0 | 1000‰ |
| `set_knob:routing_explore_weight` | 1 | 0 | 1 | 0‰ |
| `set_knob:step_size` | 15 | 3 | 7 | 200‰ |
| `set_knob:unused_menu_cycles` | 5 | 4 | 1 | 800‰ |

## Recent outcomes

- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261217T033318Z_d84fad` (baseline 21.0, trial 42.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261217T092139Z_f99dde` (baseline 40.0, trial 39.0)
- `kept` · card `mc_ce948e178945` · family `set_knob:perturb_max_cycles` · cycle `20261217T163353Z_5607b6` (baseline 19.0, trial 52.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261218T000210Z_939ef2` (baseline 36.0, trial 33.0)
- `kept` · card `mc_e170e02332fe` · family `set_knob:unused_menu_cycles` · cycle `20261218T130329Z_718849` (baseline 20.0, trial 48.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261219T063835Z_88f226` (baseline 45.0, trial 22.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261219T192730Z_9903d6` (baseline 39.0, trial 28.0)
- `kept` · card `—` · family `set_knob:gf_term_cap` · cycle `20261220T024144Z_958183` (baseline 21.0, trial 23.0)
- `kept` · card `—` · family `set_knob:gf_term_cap` · cycle `20261220T102655Z_0e988c` (baseline 18.0, trial 40.0)
- `kept` · card `—` · family `set_knob:gf_term_cap` · cycle `20261220T233334Z_47fc88` (baseline 41.0, trial 44.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261221T043053Z_619455` (baseline 40.0, trial 26.0)
- `kept` · card `mc_e170e02332fe` · family `set_knob:unused_menu_cycles` · cycle `20261221T174655Z_a5dc1c` (baseline 21.0, trial 47.0)

## Reading breadth (knowledge library)

knowledge: 1504 papers across 14/14 fields, 753 concepts, 350 cards formed, 4 tested, 2 kept.

| Field | Papers | Concepts | Cards formed | Cards tested | Cards kept |
| --- | ---: | ---: | ---: | ---: | ---: |
| automated_reasoning | 159 | 25 | 5 | 0 | 0 |
| cognitive_science | 29 | 12 | 11 | 1 | 1 |
| consciousness_self_models | 43 | 30 | 3 | 0 | 0 |
| learning_theory | 70 | 74 | 3 | 0 | 0 |
| mathematics | 278 | 1 | 1 | 0 | 0 |
| meta_learning | 79 | 53 | 18 | 0 | 0 |
| multi_agent_systems | 41 | 16 | 4 | 0 | 0 |
| neural_architecture | 200 | 143 | 21 | 0 | 0 |
| open_endedness | 149 | 149 | 151 | 0 | 0 |
| optimization_search | 121 | 131 | 64 | 1 | 0 |
| physics_complex_systems | 85 | 26 | 6 | 0 | 0 |
| recursive_self_improvement | 135 | 13 | 15 | 0 | 0 |
| self_learning_loops | 79 | 47 | 19 | 2 | 1 |
| swarm_collective_intelligence | 36 | 33 | 29 | 0 | 0 |

## Architecture ideas (proposals for a human-built PR; never auto-executed)

- `novelty_archive` — 155 papers (consciousness_self_models, mathematics, neural_architecture, open_endedness, optimization_search, recursive_self_improvement): Keep an archive of behaviourally different claim forms and prefer under-explored ones (novelty/quality-diversity archive).
- `specialist_routing` — 119 papers (automated_reasoning, neural_architecture, physics_complex_systems, recursive_self_improvement): A gating step that sends each target to a specialist desk (mixture-of-experts style routing).
- `swarm_topology` — 46 papers (automated_reasoning, consciousness_self_models, multi_agent_systems, neural_architecture, open_endedness, optimization_search, physics_complex_systems, recursive_self_improvement, self_learning_loops, swarm_collective_intelligence): Several improver agents propose over one shared candidate pool and a vote picks one (swarm/consensus topology).
- `self_play_challenger` — 42 papers (open_endedness, recursive_self_improvement, self_learning_loops): A challenger role that generates harder variants of solved targets for the solver desks (self-play curriculum).
- `meta_controller` — 30 papers (meta_learning, neural_architecture, recursive_self_improvement, self_learning_loops): A meta-level desk that learns which kinds of self-heal trials tend to win and orders trials accordingly.

Not AGI. Not discovery. Human authorize still required for durable accepts.

