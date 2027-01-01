# Colony learning loop

The colony proposes trials from public method cards and from its
own failures. Hive's deterministic vote chooses at most one legal
op. A change is **kept** only when the self-heal trial window is
strictly better than its baseline *and* the twin control does not
lead on Oracle passes or verified depth. Fitness alone never
decides a keep. Reverts and voids are recorded too. This is not
AGI, not a novel theorem, and not a breakthrough claim.

- Method cards tried: **4**
- Kept: **54**
- Reverted (including twin-not-better): **51**
- Voided (environment changed mid-trial): **28**
- Inconclusive (no signal in either window; not counted against the action): **6**
- Proposed this snapshot: **13**
- Waiting on a twin judgment: **0**
- Hive decision deferred **1** times (`add_skip_rule:cycles=8:target_kind=already_held_range`), waiting on a clean 6-cycle window (same Wilson 700‰ gate).
- Hive shadow picks: resolved 100, correct 0, pending 62, accuracy 0‰

## Per method card

| Card | Method | Tried | Kept | Reverted | Keep rate |
| --- | --- | ---: | ---: | ---: | ---: |
| `mc_407ba78c887c` | Spend a bounded share of attention on less-used desks and targets. | 1 | 0 | 1 | 0‰ |
| `mc_bacbbd75d04b` | Perturb candidate claims a little more widely (annealing-style search). | 7 | 6 | 1 | 857‰ |
| `mc_ce948e178945` | Stop a perturbation run sooner when it stops paying (early stopping). | 6 | 6 | 0 | 1000‰ |
| `mc_e170e02332fe` | Remember already-tried targets for longer before retrying them (longer working memory). | 10 | 9 | 1 | 900‰ |

## Per op family

| Family | Tried | Kept | Reverted | Keep rate |
| --- | ---: | ---: | ---: | ---: |
| `set_knob:deep_digits` | 6 | 5 | 0 | 833‰ |
| `set_knob:deep_seconds` | 2 | 0 | 1 | 0‰ |
| `set_knob:evaluation_window` | 13 | 3 | 9 | 230‰ |
| `set_knob:fast_term_cap` | 7 | 4 | 0 | 571‰ |
| `set_knob:gf_term_cap` | 41 | 14 | 20 | 341‰ |
| `set_knob:park_cycles` | 21 | 4 | 9 | 190‰ |
| `set_knob:perturb_cooldown_cycles` | 3 | 0 | 2 | 0‰ |
| `set_knob:perturb_epsilon` | 8 | 6 | 1 | 750‰ |
| `set_knob:perturb_max_cycles` | 6 | 6 | 0 | 1000‰ |
| `set_knob:routing_explore_weight` | 1 | 0 | 1 | 0‰ |
| `set_knob:step_size` | 15 | 3 | 7 | 200‰ |
| `set_knob:unused_menu_cycles` | 10 | 9 | 1 | 900‰ |

## Recent outcomes

- `kept` · card `mc_e170e02332fe` · family `set_knob:unused_menu_cycles` · cycle `20261222T143506Z_30330d` (baseline 22.0, trial 25.0)
- `kept` · card `mc_e170e02332fe` · family `set_knob:unused_menu_cycles` · cycle `20261223T005646Z_b0ea82` (baseline 17.0, trial 40.0)
- `kept` · card `—` · family `set_knob:gf_term_cap` · cycle `20261223T131745Z_46fd12` (baseline 24.0, trial 25.0)
- `kept` · card `mc_e170e02332fe` · family `set_knob:unused_menu_cycles` · cycle `20261224T073507Z_709850` (baseline 17.0, trial 34.0)
- `kept` · card `mc_e170e02332fe` · family `set_knob:unused_menu_cycles` · cycle `20261225T090703Z_bb3b45` (baseline 17.0, trial 34.0)
- `kept` · card `mc_e170e02332fe` · family `set_knob:unused_menu_cycles` · cycle `20261227T103020Z_cb5220` (baseline 19.0, trial 39.0)
- `kept` · card `mc_bacbbd75d04b` · family `set_knob:perturb_epsilon` · cycle `20261228T044946Z_c9ba75` (baseline 20.0, trial 30.0)
- `kept` · card `mc_bacbbd75d04b` · family `set_knob:perturb_epsilon` · cycle `20261228T111137Z_a1ed61` (baseline 21.0, trial 33.0)
- `kept` · card `mc_bacbbd75d04b` · family `set_knob:perturb_epsilon` · cycle `20261228T183647Z_ab301d` (baseline 21.0, trial 36.0)
- `kept` · card `mc_bacbbd75d04b` · family `set_knob:perturb_epsilon` · cycle `20261230T111608Z_80d330` (baseline 19.0, trial 33.0)
- `kept` · card `mc_bacbbd75d04b` · family `set_knob:perturb_epsilon` · cycle `20261230T194129Z_bb4742` (baseline 21.0, trial 38.0)
- `kept` · card `mc_bacbbd75d04b` · family `set_knob:perturb_epsilon` · cycle `20270101T143129Z_bb6d77` (baseline 19.0, trial 21.0)

## Reading breadth (knowledge library)

knowledge: 2033 papers across 14/14 fields, 991 concepts, 451 cards formed, 4 tested, 3 kept.

| Field | Papers | Concepts | Cards formed | Cards tested | Cards kept |
| --- | ---: | ---: | ---: | ---: | ---: |
| automated_reasoning | 221 | 34 | 5 | 0 | 0 |
| cognitive_science | 33 | 15 | 13 | 1 | 1 |
| consciousness_self_models | 53 | 35 | 4 | 0 | 0 |
| learning_theory | 88 | 94 | 4 | 0 | 0 |
| mathematics | 392 | 2 | 1 | 0 | 0 |
| meta_learning | 97 | 66 | 22 | 0 | 0 |
| multi_agent_systems | 51 | 20 | 6 | 0 | 0 |
| neural_architecture | 261 | 187 | 28 | 0 | 0 |
| open_endedness | 203 | 205 | 205 | 0 | 0 |
| optimization_search | 174 | 187 | 80 | 1 | 0 |
| physics_complex_systems | 113 | 34 | 9 | 0 | 0 |
| recursive_self_improvement | 196 | 16 | 17 | 0 | 0 |
| self_learning_loops | 108 | 59 | 24 | 2 | 2 |
| swarm_collective_intelligence | 43 | 37 | 33 | 0 | 0 |

## Architecture ideas (proposals for a human-built PR; never auto-executed)

- `novelty_archive` — 208 papers (consciousness_self_models, mathematics, neural_architecture, open_endedness, optimization_search, recursive_self_improvement): Keep an archive of behaviourally different claim forms and prefer under-explored ones (novelty/quality-diversity archive).
- `specialist_routing` — 158 papers (automated_reasoning, neural_architecture, physics_complex_systems, recursive_self_improvement): A gating step that sends each target to a specialist desk (mixture-of-experts style routing).
- `swarm_topology` — 58 papers (automated_reasoning, consciousness_self_models, multi_agent_systems, neural_architecture, open_endedness, optimization_search, physics_complex_systems, recursive_self_improvement, self_learning_loops, swarm_collective_intelligence): Several improver agents propose over one shared candidate pool and a vote picks one (swarm/consensus topology).
- `self_play_challenger` — 54 papers (open_endedness, recursive_self_improvement, self_learning_loops): A challenger role that generates harder variants of solved targets for the solver desks (self-play curriculum).
- `meta_controller` — 38 papers (meta_learning, neural_architecture, recursive_self_improvement, self_learning_loops): A meta-level desk that learns which kinds of self-heal trials tend to win and orders trials accordingly.

Not AGI. Not discovery. Human authorize still required for durable accepts.

