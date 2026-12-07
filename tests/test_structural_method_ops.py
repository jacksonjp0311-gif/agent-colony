"""Short-list knowledge cards convert to legal structural / checker Hive ops.

Uses an in-test copy of the short-list cards (id, concept, method, op) so the
trust-gate suite does not read live data/commons state.
"""
from __future__ import annotations

from hive.ops import validate
from colony import method_ops as M

# Pinned copies of the short-list cards in data/commons/method_cards.jsonl.
FIXTURE_CARDS = [
    {"id": "mc_93ae4b835e45", "concept": "novelty_diversity",
     "method": "Rotate away from the last-tried claim form more strongly (novelty over repetition).",
     "op": {"op": "set_knob", "name": "family_rotation_penalty", "direction": "down"}},
    {"id": "mc_c54402191c99",
     "method": "Replay failed attempts before giving up, so the colony learns from its own misses.",
     "op": {"op": "set_knob", "name": "retry_policy_cycles", "direction": "up"}},
    {"id": "mc_8efa602cd2c2",
     "method": "Practice easier cases before harder ones (curriculum).",
     "op": {"op": "set_knob", "name": "curriculum_pace", "direction": "up"}},
    {"id": "mc_bacbbd75d04b", "concept": "stochastic_search",
     "method": "Perturb candidate claims a little more widely (annealing-style search).",
     "op": {"op": "set_knob", "name": "perturb_epsilon", "direction": "up"}},
    {"id": "mc_1ac9672070ad", "concept": "swarm_consensus",
     "method": "Sample more broadly when many agents contribute (swarm-style wide search).",
     "op": {"op": "set_knob", "name": "perturb_wide_epsilon", "direction": "up"}},
    # An ordinary knob card stays set_knob (not on the short list).
    {"id": "mc_ce948e178945", "concept": "early_stopping",
     "method": "Stop a perturbation run sooner when it stops paying (early stopping).",
     "op": {"op": "set_knob", "name": "perturb_max_cycles", "direction": "down"}},
]


def test_structural_short_list_converts_and_validates():
    assert set(M.STRUCTURAL_CARD_OPS) <= {c["id"] for c in FIXTURE_CARDS}
    recs = M.method_op_records(FIXTURE_CARDS)
    ops = {r["action"]["op"] for r in recs}
    assert {"add_checker_known_bad", "widen_definition", "author_pack_family", "set_knob"} <= ops
    kinds = {}
    for cid, action in M.STRUCTURAL_CARD_OPS.items():
        card = next(c for c in FIXTURE_CARDS if c["id"] == cid)
        v = validate(M.card_action(card))
        assert v.ok, (cid, v.reason)
        assert v.payload["applied_to_live_oracle"] is False
        kinds.setdefault(action["op"], []).append(cid)
        stored = (card.get("op") or {}).get("op")
        if stored == "set_knob":
            assert v.op != "set_knob"
    assert set(kinds) == {"add_checker_known_bad", "widen_definition", "author_pack_family"}


def test_new_ops_reject_invariants_and_loosening():
    assert validate({"op": "add_checker_known_bad",
                     "pattern": "oracle_p", "known_bad": "oracle_p lowered"}).ok is False
    assert validate({"op": "add_checker_known_bad",
                     "pattern": "foo", "known_bad": "bar that does not match"}).reason == "no_known_bad_caught"
    assert validate({"op": "add_checker_known_bad",
                     "pattern": ".*", "pattern_type": "regex",
                     "known_bad": "anything"}).reason == "pattern_too_broad"
    ok = validate({"op": "add_checker_known_bad",
                   "pattern": "repeated claim form", "pattern_type": "literal",
                   "known_bad": "repeated claim form textbook restatement"})
    assert ok.ok and ok.payload["routed_to"] == "checker_lane"

    assert validate({"op": "widen_definition", "family": "oracle_window",
                     "field": "range_hi", "delta": 10}).ok is False
    assert validate({"op": "widen_definition", "family": "hard_tier_window",
                     "field": "range_hi", "delta": -5}).ok is False
    assert validate({"op": "widen_definition", "family": "hard_tier_window",
                     "field": "range_hi", "delta": 10}).ok is True

    assert validate({"op": "author_pack_family", "name": "easy_pad_new",
                     "pack": "hard_tier"}).ok is False
    # Textbook reuse lives on the colony gate (Hive must not import colony).
    from colony.method_ops import colony_gate
    assert colony_gate({"op": "author_pack_family", "name": "pascal_identity_hockey_stick",
                        "pack": "hard_tier"})["reason"] == "textbook_restatement"
    assert validate({"op": "author_pack_family", "name": "authorize_true",
                     "pack": "hard_tier"}).ok is False
    v = validate({"op": "author_pack_family", "name": "pack_family_swarm_broad",
                  "pack": "hard_tier", "kind": "hard_enable"})
    assert v.ok and v.payload["enabled"] is False
