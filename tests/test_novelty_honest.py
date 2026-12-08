"""Honest novelty: pack identities we handed in are not new-to-commons (treatment only)."""
from __future__ import annotations

import pytest

import colony.novelty_honest as NH


def test_catalog_names_are_handed_in():
    names = NH.handed_in_names()
    for n in ("touchard_congruence", "stem_malus_law", "cassini", "pick_theorem_lattice"):
        assert n in names
    # colony-authored compositions and pads are not catalog enables
    assert "authored_cassini__binomial_inversion_small_w1" not in names
    assert "stem_easy_pad_units" not in names


def test_honest_kills_catalog_only_without_oeis():
    assert NH.honest_kills("stem_malus_law", use_oeis=False) == ["handed_in_pack"]
    assert NH.honest_kills("authored_cassini__binomial_inversion_small_w1", use_oeis=False) == []
    assert NH.honest_kills("", use_oeis=False) == []


def test_oeis_kill_only_at_threshold(monkeypatch):
    import colony.novelty_shadow as NS
    monkeypatch.setattr(NS, "shadow_score", lambda n, c="": {"status": "ok", "shadow_textbook_reuse": 0.8})
    assert NH.honest_kills("authored_x", handed=set()) == ["oeis_names_match=0.8"]
    monkeypatch.setattr(NS, "shadow_score", lambda n, c="": {"status": "ok", "shadow_textbook_reuse": 0.5})
    assert NH.honest_kills("authored_x", handed=set()) == []
    monkeypatch.setattr(NS, "shadow_score", lambda n, c="": {"status": "corpus_absent"})
    assert NH.honest_kills("authored_x", handed=set()) == []


def test_off_on_control_and_by_switch(monkeypatch):
    monkeypatch.delenv(NH.SWITCH, raising=False)
    monkeypatch.setattr("colony.arm.self_mod_enabled", lambda: True)
    assert NH.enabled() is True
    monkeypatch.setenv(NH.SWITCH, "off")
    assert NH.enabled() is False
    monkeypatch.delenv(NH.SWITCH, raising=False)
    monkeypatch.setattr("colony.arm.self_mod_enabled", lambda: False)  # control arm
    assert NH.enabled() is False


def test_recount_flips_catalog_hits_only():
    rows = [
        {"mutation": "stem_malus_law", "novel_to_commons": True},
        {"mutation": "authored_cassini__binomial_inversion_small_w1", "novel_to_commons": True},
        {"mutation": "authored_mut_widen_range_x", "novel_to_commons": False},
    ]
    r = NH.recount(rows)
    assert r["old"]["hits"] == 2 and r["honest"]["hits"] == 1
    assert r["flipped"] == ["stem_malus_law"]
    assert rows[0]["novel_to_commons"] is True  # rows are never edited


def test_gate_adds_honest_kill_when_on(monkeypatch, tmp_path):
    import colony.novelty_gate as NG
    monkeypatch.setattr(NG, "GATE_LOG", tmp_path / "gate.jsonl")
    monkeypatch.setattr(NG, "GATE_SYSTEM", tmp_path / "gate.json")
    monkeypatch.setattr(NG, "KNOWN", tmp_path / "known.json")
    monkeypatch.setattr(NG, "LESSONS", tmp_path / "lessons.jsonl")
    monkeypatch.setattr(NG, "HISTORY", tmp_path / "hist.jsonl")
    monkeypatch.setattr(NH, "enabled", lambda: True)
    monkeypatch.setattr(NH, "honest_kills", lambda n, c="": ["handed_in_pack"])
    v = NG.evaluate(mutation="stem_malus_law", kind="stem_enable", cycle_id="c1",
                    oracle_verdict={"mutation": "stem_malus_law", "kind": "stem_enable",
                                    "cycle_id": "c1", "passed": True},
                    oracle_verdict_required=True)
    assert "handed_in_pack" in v["kills"] and v["novel_to_commons"] is False
    assert v["honest_novelty"] == {"on": True, "kills": ["handed_in_pack"]}
    monkeypatch.setattr(NH, "enabled", lambda: False)
    v2 = NG.evaluate(mutation="stem_malus_law", kind="stem_enable", cycle_id="c1",
                     oracle_verdict={"mutation": "stem_malus_law", "kind": "stem_enable",
                                     "cycle_id": "c1", "passed": True},
                     oracle_verdict_required=True)
    assert "handed_in_pack" not in v2["kills"] and "honest_novelty" not in v2
