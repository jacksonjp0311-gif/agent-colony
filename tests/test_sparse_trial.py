"""WeightCrack loop: localize, one sparse op, host-gate, frozen holdout, receipt."""
from __future__ import annotations

from colony import sparse_trial as ST
from colony import method_ops as M
from tests.test_structural_method_ops import FIXTURE_CARDS


def test_off_on_control(monkeypatch):
    monkeypatch.setenv("COLONY_SELF_MOD", "off")
    r = ST.run_trial(cycle_id="c0")
    assert r["ok"] is False and r["reason"] == "sparse_trial_off"
    assert ST.sparse_trial_enabled() is False


def test_one_sparse_op_gates_holdout_and_appends_receipt(tmp_path, monkeypatch):
    monkeypatch.delenv("COLONY_ARM", raising=False)
    monkeypatch.delenv("COLONY_SELF_MOD", raising=False)
    monkeypatch.delenv("COLONY_SPARSE_TRIAL", raising=False)
    dest = tmp_path / "receipts.jsonl"
    assert ST.sparse_trial_enabled() is True
    first = ST.run_trial(cycle_id="c1", cards=FIXTURE_CARDS, path=dest)
    assert first["ok"] is True, first
    assert first["action"]["op"] in {"add_checker_known_bad", "widen_definition", "author_pack_family"}
    assert first["holdout"]["ok"] is True
    assert dest.is_file()
    lines = dest.read_text().splitlines()
    assert len(lines) == 1
    # Same card+fingerprint is not receipted twice (append-only, no rewrite).
    again = ST.run_trial(cycle_id="c1b", cards=FIXTURE_CARDS, path=dest)
    # Either the next structural card, or nothing left after one if we only had one unreceipted.
    later = dest.read_text().splitlines()
    if again.get("reason") == "nothing_to_localize":
        assert later == lines
    else:
        assert again["ok"] is True
        assert later[0] == lines[0]
        assert len(later) == 2
        assert later[1] != later[0]


def test_all_structural_cards_pass_the_loop(tmp_path, monkeypatch):
    monkeypatch.delenv("COLONY_ARM", raising=False)
    monkeypatch.delenv("COLONY_SELF_MOD", raising=False)
    dest = tmp_path / "receipts.jsonl"
    seen = []
    for _ in range(len(M.STRUCTURAL_CARD_OPS) + 2):
        r = ST.run_trial(cycle_id="c", cards=FIXTURE_CARDS, path=dest)
        if r.get("reason") == "nothing_to_localize":
            break
        assert r["ok"] is True, r
        seen.append(r["card_id"])
    assert set(seen) == set(M.STRUCTURAL_CARD_OPS)
    assert ST.run_trial(cycle_id="done", cards=FIXTURE_CARDS, path=dest)["reason"] == "nothing_to_localize"
    # Prefix of the receipt file is stable (append-only).
    rows = ST.load_receipts(dest)
    assert [row["card_id"] for row in rows] == seen


def test_frozen_holdout_rejects_a_pattern_that_hits_a_good_case():
    action = {
        "op": "add_checker_known_bad",
        "pattern": "enable",  # fires on the good hard_enable snippet
        "pattern_type": "literal",
        "known_bad": "enable a bad restatement",
        "direction": "tighten",
    }
    r = ST.frozen_holdout_test(action)
    assert r["ok"] is False and r["reason"] == "lost_known_good"
