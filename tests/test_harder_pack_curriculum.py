"""Harder higher-n hard-tier pack, treatment-only second holdout band, and STEM widen."""
from __future__ import annotations

from pathlib import Path

import pytest

import society.benchmarks.artifacts.lemma_impl as LI
from colony.conjecture_mutations import MUTATION_SNIPPETS
from colony.harder_holdout import HARDER_BAND, harder_holdout_enabled, harder_window_check
from colony.novelty_gate import textbook_reuse_score

ROOT = Path(__file__).resolve().parent.parent
LEMMA = ROOT / "society" / "benchmarks" / "artifacts" / "lemma_impl.py"

NEW_HARD = [
    "touchard_congruence",
    "wolstenholme_binomial",
    "menon_identity",
    "jordan_totient_j2",
    "postage_coprime_conductor",
    "sophie_germain_identity",
    "chebyshev_t_recurrence",
    "pick_theorem_lattice",
]


@pytest.fixture
def treatment(monkeypatch):
    monkeypatch.delenv("COLONY_ARM", raising=False)
    monkeypatch.delenv("COLONY_SELF_MOD", raising=False)
    monkeypatch.delenv("COLONY_HARDER_HOLDOUT", raising=False)


@pytest.fixture
def control(monkeypatch):
    monkeypatch.setenv("COLONY_SELF_MOD", "off")


def _row(name):
    return next(r for r in LI.HARD_TIER_LEMMAS if r[0] == name)


@pytest.mark.parametrize("name", NEW_HARD)
def test_new_hard_family_is_disabled_and_holds(name):
    n, fn, enabled = _row(name)
    assert enabled is False
    assert fn() is True
    assert (name, "hard_enable", f"enable:{name}") in MUTATION_SNIPPETS
    assert name in HARDER_BAND
    assert textbook_reuse_score(name) < 0.34


def test_new_hard_families_are_not_in_the_lesson_ledger():
    from pathlib import Path
    import json
    ledger = Path("society/systems/lesson_ledger.json")
    blob = ledger.read_text(encoding="utf-8").lower() if ledger.is_file() else ""
    for name in NEW_HARD:
        assert name not in blob


def test_enabled_count_unchanged():
    # The 187 already-enabled families stay enabled; we only added disabled entries.
    assert sum(1 for *_rest, e in LI.HARD_TIER_LEMMAS if e) == 187
    assert len(LI.HARD_TIER_LEMMAS) == 208


def test_checks_are_not_vacuous():
    assert LI.check_touchard_catalan(5) is True
    # 4 is not prime: skipped (True), but C_5 = 42, 42 % 5 == 2.
    assert LI._catalan_n(5) == 42
    assert LI.check_wolstenholme_binomial(4) is True  # not a prime >= 5
    assert LI.check_wolstenholme_binomial(5) is True
    assert LI.check_menon_identity(1) is True
    assert LI.check_jordan_totient_j2(1) is True
    assert LI.check_frobenius_coin(2, 3) is True
    assert LI.check_frobenius_coin(2, 4) is True  # not coprime: skipped
    assert not LI._representable(1, 4, 7)  # 1 cannot be made with 4 and 7
    assert LI.check_sophie_germain_identity(1, 1) is True
    assert LI.check_chebyshev_t_recurrence(0) is True
    assert LI._chebyshev_t(2, 3) == 2 * 3 * 3 - 1  # T2=2x^2-1 → 17
    assert LI.check_pick_theorem_lattice(1, 1) is True


@pytest.mark.parametrize("name", NEW_HARD)
def test_first_shifted_window_passes(name):
    from colony.trust.shifted_holdout import shifted_window_check
    r = shifted_window_check(LEMMA, name, shifts=1)
    assert r.get("status") == "pass" and r.get("applied") is True and r.get("ok") is True, r


def test_harder_holdout_skipped_on_control(control):
    assert harder_holdout_enabled() is False
    for name in NEW_HARD:
        r = harder_window_check(LEMMA, name)
        assert r["status"] == "skipped" and r["applied"] is False


def test_harder_holdout_passes_on_treatment(treatment):
    assert harder_holdout_enabled() is True
    for name in NEW_HARD:
        r = harder_window_check(LEMMA, name)
        assert r.get("status") == "pass" and r.get("applied") is True and r.get("ok") is True, (name, r)


def test_existing_enabled_family_is_not_in_harder_band():
    enabled = [n for n, _f, e in LI.HARD_TIER_LEMMAS if e]
    assert enabled
    assert HARDER_BAND.isdisjoint(enabled)
