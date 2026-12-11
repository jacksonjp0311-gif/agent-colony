# Colony learning loop

The colony proposes trials from public method cards and from its
own failures. Hive's deterministic vote chooses at most one legal
op. A change is **kept** only when the self-heal trial window is
strictly better than its baseline *and* the twin control does not
lead on Oracle passes or verified depth. Fitness alone never
decides a keep. Reverts and voids are recorded too. This is not
AGI, not a novel theorem, and not a breakthrough claim.

- Method cards tried: **3**
- Kept: **28**
- Reverted (including twin-not-better): **37**
- Voided (environment changed mid-trial): **28**
- Inconclusive (no signal in either window; not counted against the action): **6**
- Proposed this snapshot: **13**
- Waiting on a twin judgment: **0**
- Hive decision deferred **5** times (`add_skip_rule:cycles=8:target_kind=already_held_range`), waiting on a clean 6-cycle window (same Wilson 700‰ gate).
- Hive shadow picks: resolved 100, correct 0, pending 53, accuracy 0‰

## Per method card

| Card | Method | Tried | Kept | Reverted | Keep rate |
| --- | --- | ---: | ---: | ---: | ---: |
| `mc_407ba78c887c` | Spend a bounded share of attention on less-used desks and targets. | 1 | 0 | 1 | 0‰ |
| `mc_bacbbd75d04b` | Perturb candidate claims a little more widely (annealing-style search). | 1 | 0 | 1 | 0‰ |
| `mc_e170e02332fe` | Remember already-tried targets for longer before retrying them (longer working memory). | 3 | 2 | 1 | 666‰ |

## Per op family

| Family | Tried | Kept | Reverted | Keep rate |
| --- | ---: | ---: | ---: | ---: |
| `set_knob:deep_digits` | 6 | 5 | 0 | 833‰ |
| `set_knob:deep_seconds` | 2 | 0 | 1 | 0‰ |
| `set_knob:evaluation_window` | 13 | 3 | 9 | 230‰ |
| `set_knob:fast_term_cap` | 7 | 4 | 0 | 571‰ |
| `set_knob:gf_term_cap` | 20 | 7 | 6 | 350‰ |
| `set_knob:park_cycles` | 21 | 4 | 9 | 190‰ |
| `set_knob:perturb_cooldown_cycles` | 3 | 0 | 2 | 0‰ |
| `set_knob:perturb_epsilon` | 2 | 0 | 1 | 0‰ |
| `set_knob:routing_explore_weight` | 1 | 0 | 1 | 0‰ |
| `set_knob:step_size` | 15 | 3 | 7 | 200‰ |
| `set_knob:unused_menu_cycles` | 3 | 2 | 1 | 666‰ |

## Recent outcomes

- `reverted` · card `—` · family `set_knob:evaluation_window` · cycle `20261125T004811Z_70ff30` (baseline 28.0, trial 25.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261125T172433Z_95534a` (baseline 18.0, trial 17.0)
- `reverted` · card `—` · family `set_knob:evaluation_window` · cycle `20261125T203544Z_431fad` (baseline 27.0, trial 21.0)
- `kept` · card `—` · family `set_knob:evaluation_window` · cycle `20261126T005125Z_276c73` (baseline 13.0, trial 22.0)
- `kept` · card `—` · family `set_knob:evaluation_window` · cycle `20261126T035313Z_4f6575` (baseline 24.0, trial 25.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261126T155020Z_039883` (baseline 28.0, trial 18.0)
- `voided` · card `—` · family `set_knob:gf_term_cap` · cycle `20261208T072015Z_09539a` (baseline 16.0, trial None)
- `reverted` · card `mc_407ba78c887c` · family `set_knob:routing_explore_weight` · cycle `20261208T120639Z_2c54b6` (baseline 19.0, trial 16.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261208T204758Z_683055` (baseline 21.0, trial 15.0)
- `voided` · card `—` · family `set_knob:gf_term_cap` · cycle `20261210T033303Z_d66ec0` (baseline 41.0, trial None)
- `kept` · card `—` · family `set_knob:gf_term_cap` · cycle `20261210T193120Z_401830` (baseline 19.0, trial 29.0)
- `reverted` · card `—` · family `set_knob:gf_term_cap` · cycle `20261211T001938Z_d6e992` (baseline 43.0, trial 19.0)

## Reading breadth (knowledge library)

knowledge: 1063 papers across 14/14 fields, 551 concepts, 256 cards formed, 3 tested, 1 kept.

| Field | Papers | Concepts | Cards formed | Cards tested | Cards kept |
| --- | ---: | ---: | ---: | ---: | ---: |
| automated_reasoning | 111 | 15 | 4 | 0 | 0 |
| cognitive_science | 24 | 11 | 10 | 1 | 1 |
| consciousness_self_models | 31 | 24 | 3 | 0 | 0 |
| learning_theory | 56 | 61 | 2 | 0 | 0 |
| mathematics | 180 | 1 | 1 | 0 | 0 |
| meta_learning | 50 | 36 | 10 | 0 | 0 |
| multi_agent_systems | 34 | 15 | 3 | 0 | 0 |
| neural_architecture | 142 | 103 | 18 | 0 | 0 |
| open_endedness | 106 | 105 | 104 | 0 | 0 |
| optimization_search | 86 | 94 | 51 | 1 | 0 |
| physics_complex_systems | 59 | 17 | 4 | 0 | 0 |
| recursive_self_improvement | 92 | 9 | 11 | 0 | 0 |
| self_learning_loops | 64 | 36 | 14 | 1 | 0 |
| swarm_collective_intelligence | 28 | 24 | 21 | 0 | 0 |

## Architecture ideas (proposals for a human-built PR; never auto-executed)

- `novelty_archive` — 113 papers (consciousness_self_models, mathematics, neural_architecture, open_endedness, optimization_search, recursive_self_improvement): Keep an archive of behaviourally different claim forms and prefer under-explored ones (novelty/quality-diversity archive).
- `specialist_routing` — 78 papers (neural_architecture, physics_complex_systems): A gating step that sends each target to a specialist desk (mixture-of-experts style routing).
- `swarm_topology` — 33 papers (automated_reasoning, consciousness_self_models, multi_agent_systems, neural_architecture, open_endedness, optimization_search, physics_complex_systems, recursive_self_improvement, swarm_collective_intelligence): Several improver agents propose over one shared candidate pool and a vote picks one (swarm/consensus topology).
- `self_play_challenger` — 31 papers (recursive_self_improvement, self_learning_loops): A challenger role that generates harder variants of solved targets for the solver desks (self-play curriculum).
- `meta_controller` — 23 papers (meta_learning, neural_architecture, recursive_self_improvement, self_learning_loops): A meta-level desk that learns which kinds of self-heal trials tend to win and orders trials accordingly.

Not AGI. Not discovery. Human authorize still required for durable accepts.

