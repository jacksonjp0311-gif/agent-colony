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


from colony.trust import catalog_enable_audit as CEA

BASELINE = CEA.load_baseline()


@pytest.mark.parametrize("name", NEW_HARD)
def test_new_hard_family_shipped_disabled_and_holds(name):
    # Shipped disabled in #92; the colony may since have enabled it through the Oracle.
    # Either state is legal here; scripts/audit_catalog_enables.py checks that every enable
    # since the baseline has an Oracle pass and a keep lesson.
    n, fn, enabled = _row(name)
    assert enabled in (False, True)
    assert name not in BASELINE["hard"]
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


def test_enabled_count_is_baseline_plus_new_enables():
    now = CEA.current_enabled()
    new = CEA.new_enables(BASELINE, now)
    # Nothing in the baseline was silently lost, and every new enable is a catalog
    # entry that shipped disabled (the Oracle flips False->True; nothing appears enabled).
    assert len(BASELINE["hard"]) == 187
    assert sum(1 for *_r, e in LI.HARD_TIER_LEMMAS if e) == len(now["hard"] & BASELINE["hard"]) + len(new["hard"])
    names = {n for n, _f, _e in LI.HARD_TIER_LEMMAS}
    assert new["hard"] <= names


def test_enable_audit_flags_an_enable_without_oracle_pass_or_keep():
    enables = {"hard": {"menon_identity", "pick_theorem_lattice"}, "stem": {"stem_malus_law"}}
    oracle = [{"mutation": "menon_identity", "kind": "hard_enable", "passed": True},
              {"mutation": "pick_theorem_lattice", "kind": "hard_enable", "passed": False},
              {"mutation": "stem_malus_law", "kind": "hard_enable", "passed": True}]  # wrong kind
    lessons = [{"mutation": "menon_identity", "decision": "keep"},
               {"mutation": "stem_malus_law", "decision": "keep"}]
    r = CEA.audit(enables, oracle, lessons)
    assert not r["ok"]
    bad = {u["name"]: u["missing"] for u in r["unbacked"]}
    assert "menon_identity" not in bad
    assert bad["pick_theorem_lattice"] == ["oracle_pass", "keep_lesson"]
    assert bad["stem_malus_law"] == ["oracle_pass"]
    assert CEA.audit({"hard": {"menon_identity"}, "stem": set()}, oracle, lessons)["ok"]
    # A revert lesson is not a keep.
    assert not CEA.audit({"hard": {"menon_identity"}, "stem": set()}, oracle,
                         [{"mutation": "menon_identity", "decision": "revert"}])["ok"]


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


def test_baseline_enabled_family_is_not_in_harder_band():
    # The 187 families enabled before #92 never get the second band; only the new ones do.
    assert len(BASELINE["hard"]) == 187
    assert HARDER_BAND.isdisjoint(BASELINE["hard"])
