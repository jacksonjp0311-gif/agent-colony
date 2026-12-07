"""Treatment-only second shifted holdout band for the harder higher-n families.

The existing single shifted window (colony.trust.shifted_holdout) is unchanged
and still required for every hard_enable, including the 187 already-enabled
families. When this module is enabled, families in HARDER_BAND must ALSO pass
a second, disjoint shift of the same length (shifts=2). Fail closed.

Enabled only when self_mod is on (treatment) and COLONY_HARDER_HOLDOUT is not
off. Control keeps the single existing shifted window. This is not a loosening
of the Oracle: it adds a constraint, and only on treatment.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

HARDER_BAND: frozenset[str] = frozenset({
    "touchard_congruence",
    "wolstenholme_binomial",
    "menon_identity",
    "jordan_totient_j2",
    "postage_coprime_conductor",
    "sophie_germain_identity",
    "chebyshev_t_recurrence",
    "pick_theorem_lattice",
})


def harder_holdout_enabled() -> bool:
    from colony.arm import self_mod_enabled
    if not self_mod_enabled():
        return False
    v = (os.environ.get("COLONY_HARDER_HOLDOUT") or "live").strip().lower()
    return v not in {"0", "off", "false", "no"}


def harder_window_check(src_path: Path, name: str) -> dict[str, Any]:
    """Run the second shifted band, or skip if the switch is off / name is not in-band."""
    if name not in HARDER_BAND or not harder_holdout_enabled():
        return {
            "ok": True,
            "status": "skipped",
            "applied": False,
            "reason": "harder_holdout_not_applicable",
            "in_band": name in HARDER_BAND,
        }
    from colony.trust.shifted_holdout import shifted_window_check
    out = shifted_window_check(src_path, name, shifts=2)
    out["in_band"] = True
    out["shifts"] = 2
    return out
