"""Hive rule hygiene: one active entry per fingerprint, cooldown, retire, clean baseline."""
from __future__ import annotations

import colony.self_heal as SH
import hive.swarm as SL

from tests.test_swarm_learn import _isolate, _metric, _prime_heal, _with_signal


FP = "add_skip_rule:target_kind=already_held_range:cycles=6"


def _skip_proposal():
    return SL.Proposal(
        role="pathfinder",
        label="already_held_range",
        action={"op": "add_skip_rule", "target_kind": "already_held_range", "cycles": 6},
        fingerprint=FP,
        symptom="already held range",
        ok=True,
    )


def test_active_rules_dedupes_fingerprint_at_read(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    st = SL.load_state()
    # Eight copies of the same skip rule, plus a later adopted one and a trial.
    st["rules"] = [
        {"fingerprint": FP, "action": {"op": "add_skip_rule"}, "active": True, "trial": False,
         "started_cycle": f"c{i}", "cycle_index": i}
        for i in range(8)
    ]
    st["rules"].append({
        "fingerprint": FP, "action": {"op": "add_skip_rule"}, "active": True,
        "trial": True, "started_cycle": "c99", "cycle_index": 99,
    })
    st["rules"].append({
        "fingerprint": "add_park_rule:cycles=12:target_kind=dead_end",
        "action": {"op": "add_park_rule"}, "active": True, "trial": False,
        "started_cycle": "p0", "cycle_index": 1,
    })
    live = SL.active_rules(state=st)
    fps = [r["fingerprint"] for r in live]
    assert fps.count(FP) == 1
    # Adopted (trial False) beats the later in-trial copy.
    chosen = next(r for r in live if r["fingerprint"] == FP)
    assert chosen.get("trial") is False
    assert chosen.get("cycle_index") == 7
    assert len(live) == 2
    # Disk/history is not rewritten by a read.
    assert len(st["rules"]) == 10


def test_revert_sets_cooldown_and_second_revert_retires(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    _prime_heal(7)
    st = SL.load_state()
    park = _skip_proposal()
    assert SL.start_rule_trial(park, cycle_id="c0", state=st)["ok"] is True
    rows = _with_signal([_metric(f"t{i}") for i in range(7)])
    idx = {"i": 0}

    def _collect(cycle_id, stall_state=None):
        r = rows[min(idx["i"], 6)]
        idx["i"] += 1
        return r

    monkeypatch.setattr(SH, "collect_metrics", _collect)
    for i in range(7):
        st = SL.maybe_close_rule_trial(st, f"t{i}")
    assert st["last_decision"]["event"] == "revert"
    assert FP in st["rule_cooldowns"]
    assert st["rule_cooldowns"][FP]["reverts"] == 1
    assert FP not in (st.get("retired_rules") or {})
    # Immediate retry is refused.
    blocked = SL.start_rule_trial(park, cycle_id="c1", state=st)
    assert blocked["ok"] is False
    assert blocked["reason"] == "rule_cooldown"
    # After the cooldown, a second revert retires the fingerprint.
    st["cycle_index"] = int(st.get("cycle_index") or 0) + SL.RULE_REVERT_COOLDOWN_CYCLES
    assert SL.start_rule_trial(park, cycle_id="c2", state=st)["ok"] is True
    idx["i"] = 0
    rows2 = _with_signal([_metric(f"u{i}") for i in range(7)])

    def _collect2(cycle_id, stall_state=None):
        r = rows2[min(idx["i"], 6)]
        idx["i"] += 1
        return r

    monkeypatch.setattr(SH, "collect_metrics", _collect2)
    for i in range(7):
        st = SL.maybe_close_rule_trial(st, f"u{i}")
    assert st["last_decision"]["event"] == "revert"
    assert st["rule_cooldowns"][FP]["reverts"] == 2
    assert FP in st["retired_rules"]
    st["cycle_index"] = int(st.get("cycle_index") or 0) + SL.RULE_REVERT_COOLDOWN_CYCLES
    retired = SL.start_rule_trial(park, cycle_id="c3", state=st)
    assert retired["ok"] is False
    assert retired["reason"] == "rule_retired"


def test_baseline_skips_cycles_when_rule_was_on_or_other_trial_overlapped(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    # 10 clean off-rule rows, then 4 "dirty" (rule on or overlap). Need 7 clean.
    st = SH.load_state()
    fp_env = SH.environment_fingerprint(state=st)["digest"]
    rows = []
    for i in range(10):
        r = _metric(f"b{i}", delta=1 if i % 2 == 0 else -1)
        r["env_fingerprint"] = fp_env
        rows.append(r)
    # Dirty tail that must not be used: four more rows.
    for i in range(10, 14):
        r = _metric(f"x{i}", delta=1)
        r["env_fingerprint"] = fp_env
        rows.append(r)
    st["metrics"] = rows
    st["cycle_index"] = 13
    st["cycles"] = [r["cycle_id"] for r in rows]
    SH.save_state(st)

    swarm = SL.load_state()
    # Treat x10-x12 as this rule having been on, and x13 as some other experiment.
    swarm["evidence"] = [{
        "event": "revert",
        "fingerprint": FP,
        "started_cycle": "x10",
        "cycle_id": "x12",
    }]
    swarm["cycle_index"] = 13

    def _overlap(cycle_id, exclude_id=None):
        if cycle_id == "x13":
            return True
        return False

    import hive.host as host
    monkeypatch.setattr(host, "cycle_has_other_experiment", _overlap)

    out = SL.start_rule_trial(_skip_proposal(), cycle_id="now", state=swarm)
    assert out["ok"] is True, out
    baseline = out["trial"]["baseline_metrics"]
    ids = [r["cycle_id"] for r in baseline]
    assert ids == [f"b{i}" for i in range(3, 10)]  # last 7 clean of b0-b9
    assert all(not cid.startswith("x") for cid in ids)


def test_unreadable_overlap_fails_closed(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    _prime_heal(7)
    import hive.host as host
    monkeypatch.setattr(host, "cycle_has_other_experiment", lambda *a, **k: None)
    out = SL.start_rule_trial(_skip_proposal(), cycle_id="c0", state=SL.load_state())
    assert out["ok"] is False
    assert out["reason"] == "reservation_unreadable"
