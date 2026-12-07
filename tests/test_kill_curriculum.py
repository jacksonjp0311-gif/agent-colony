"""Bug2Eval-style discriminating kill curriculum: compact, append-only, treatment-only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from colony import kill_curriculum as KC

SUITE = KC.CASES_PATH


@pytest.fixture
def treatment(monkeypatch):
    monkeypatch.delenv("COLONY_ARM", raising=False)
    monkeypatch.delenv("COLONY_SELF_MOD", raising=False)
    monkeypatch.delenv("COLONY_KILL_CURRICULUM", raising=False)


@pytest.fixture
def control(monkeypatch):
    monkeypatch.setenv("COLONY_SELF_MOD", "off")


def test_committed_suite_discriminates_and_is_compact():
    cases = KC.load_cases()
    rep = KC.validate_suite(cases)
    assert rep["ok"], rep["errors"][:8]
    assert rep["counts"]["oracle_kill"] == 394
    assert rep["counts"]["self_heal_revert"] == 30
    assert rep["counts"]["self_build_revert"] == 16
    assert rep["n"] == 440
    # Compact: no production blobs, no already-green keeps.
    for c in cases:
        assert set(c) <= set(KC._CASE_KEYS)
        assert c["before"]["expect"] == "fail" and c["after"]["expect"] == "pass"
        assert "hear" not in c and "sense" not in c and "collective" not in c


def test_suite_is_append_only(tmp_path):
    src = SUITE.read_text(encoding="utf-8")
    dest = tmp_path / "cases.jsonl"
    dest.write_text(src, encoding="utf-8")
    cases = KC.load_cases(dest)
    first_id = cases[0]["id"]
    # Duplicate id refused.
    dup = dict(cases[0])
    r = KC.append_case(dup, path=dest)
    assert r["ok"] is False and r["reason"] == "id_exists"
    assert KC.load_cases(dest) == cases
    # Non-discriminating row refused (already green / after fails).
    bad = {
        "id": "KC-oracle-9999",
        "source": "oracle_kill",
        "ts": "",
        "cycle_id": "",
        "kind": "process",
        "mutation": "should-not-land",
        "kills": [],
        "before": {"expect": "fail", "signal": "already_green"},
        "after": {"expect": "pass", "signal": "baseline_without_mutation"},
    }
    r = KC.append_case(bad, path=dest)
    assert r["ok"] is False and r["reason"] == "does_not_discriminate"
    # A genuine new fail-before / pass-after case may append; the prefix is preserved.
    good = {
        "id": "KC-oracle-9999",
        "source": "oracle_kill",
        "ts": "2026-12-07T00:00:00Z",
        "cycle_id": "",
        "kind": "process",
        "mutation": "synthetic discriminating mutation",
        "kills": ["held_out:held_out_fail"],
        "before": {"expect": "fail", "signal": "oracle_kill"},
        "after": {"expect": "pass", "signal": "baseline_without_mutation"},
    }
    r = KC.append_case(good, path=dest)
    assert r["ok"] is True and r["n"] == len(cases) + 1
    later = KC.load_cases(dest)
    assert later[:-1] == cases and later[-1]["id"] == "KC-oracle-9999"
    assert first_id == later[0]["id"]


def test_off_on_control(control):
    assert KC.curriculum_enabled() is False
    assert KC.active_cases() == []
    assert KC.recorded_fail_mutations() == frozenset()


def test_on_for_treatment(treatment):
    assert KC.curriculum_enabled() is True
    cases = KC.active_cases()
    assert len(cases) == 440
    muts = KC.recorded_fail_mutations()
    assert len(muts) >= 1
    # Does not read production self-heal/self-build state.
    # (This test only loads the compact committed jsonl.)
    assert SUITE.is_file()
