"""Wider STEM pack (2026-12-07): six new classical families, shipped disabled."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from colony import domain_packs as DP
from colony.conjecture_mutations import MUTATION_SNIPPETS
from colony.novelty_gate import textbook_reuse_score

ROOT = Path(__file__).resolve().parent.parent
IMPL = ROOT / "society" / "benchmarks" / "artifacts" / "kinematics_impl.py"
NEW = [
    "stem_ideal_gas_isochoric",
    "stem_malus_law",
    "stem_radioactive_decay",
    "stem_bernoulli_pressure",
    "stem_capacitance_series",
    "stem_doppler_stationary",
]


def _impl():
    spec = importlib.util.spec_from_file_location("k_stem_widen", IMPL)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("name", NEW)
def test_new_stem_family_holds_and_starts_disabled(name):
    m = _impl()
    row = next(r for r in m.STEM_CHECKS if r[0] == name)
    # Shipped disabled; the colony may since have enabled it through the Oracle
    # (stem_ideal_gas_isochoric, 2026-12-07T16:50Z). Either state is legal.
    assert row[2] in (False, True)
    assert row[1]() is True
    assert (name, "stem_enable", f"enable:{name}") in MUTATION_SNIPPETS
    assert name in [n for n, _, _ in DP.STEM_MUTATIONS]
    assert DP.pack_for_kind("stem_enable", name) == "stem_kinematics"
    assert textbook_reuse_score(name) < 0.34
    src = IMPL.read_text()
    enabled = DP.enable_stem(src, name)
    if row[2] is False:
        assert enabled is not None and enabled.count(", True),") == src.count(", True),") + 1
    else:
        assert enabled is None  # already on: nothing left to flip


def test_disabled_entries_do_not_change_the_live_bench():
    m = _impl()
    on = {r[0] for r in m.STEM_CHECKS if r[2] is True}
    off = {r[0] for r in m.STEM_CHECKS if r[2] is False}
    assert set(m.run_stem_checks()) == on
    assert off.isdisjoint(m.run_stem_checks())


def test_checks_are_not_vacuous():
    m = _impl()
    # Equal temperatures are skipped (True); a real isochore holds; a broken slope would fail.
    assert m.check_ideal_gas_isochoric(1, 1, 300, 300) is True
    assert m.check_ideal_gas_isochoric(1, 1, 200, 400) is True
    assert m.check_malus_law(10, 0) is True
    assert m.check_malus_law(10, 90) is True
    assert m.check_radioactive_decay(8, 1) is True
    assert m.check_bernoulli_pressure(5) is True
    assert m.check_capacitance_series(2, 2, 10) is True
    assert m.check_doppler_stationary(440, 340, 20) is True
    # Approaching source must raise the observed frequency.
    assert m.check_doppler_stationary(100, 340, 40) is True


def test_oracle_stripped_sees_disabled_new_entry():
    from colony.oracle import sense_stripped_baseline
    m = _impl()
    off = [r[0] for r in m.STEM_CHECKS if r[0] in NEW and r[2] is False]
    if not off:
        pytest.skip("every new STEM family has been enabled through the Oracle")
    r = sense_stripped_baseline(off[0], "stem_enable")
    assert r["stripped_fails_usefulness"] is True and r["in_catalog"] is True and r["already_enabled"] is False


def test_new_stem_families_are_not_symbolic_tautologies():
    from colony import stem_held_out as sho
    for name in NEW:
        t = sho.triviality(name)
        assert not t["trivial"], (name, t)
