"""Honest novelty (treatment only): "new to commons" must also mean "not handed in".

The live gate (colony.novelty_gate) already kills names found in the lesson ledger / recent
conjecture history and names on its 17-entry textbook list. It did NOT know that every pack
identity the colony can enable (``enable:<name>`` rows in the hand-written catalogs) is a
textbook result we wrote for it, so enabling one counted as a novelty hit. With this switch
on, the gate adds these kills:

  * ``handed_in_pack`` - the name is a hand-written catalog entry
    (conjecture_mutations.MUTATION_SNIPPETS, domain_packs.STEM_MUTATIONS,
    harder_holdout.HARDER_BAND).
  * ``oeis_names_match=<s>`` - the local OEIS sequence-names index (colony.novelty_shadow,
    built by a cache-gated CI step; never fetched here) covers the name's terms with
    coverage >= OEIS_KILL_AT (the shadow's own flag threshold). No index -> no OEIS kill.

Only the novelty label changes. Keep/revert, the Oracle and every other gate are untouched.
Switch: COLONY_NOVELTY_HONEST = live (default) | off. Always off on the control arm
(colony.arm.self_mod_enabled is False there). Not discovery. Not AGI.
"""
from __future__ import annotations

import os
from typing import Any, Iterable, Mapping

SWITCH = "COLONY_NOVELTY_HONEST"
OEIS_KILL_AT = 0.75  # == colony.novelty_shadow flag_threshold


def enabled() -> bool:
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return False
    except Exception:  # noqa: BLE001 - cannot tell the arm: stay off
        return False
    v = (os.environ.get(SWITCH) or "live").strip().lower()
    return v not in {"0", "off", "false", "no"}


def handed_in_names() -> set[str]:
    names: set[str] = set()
    try:
        from colony.conjecture_mutations import MUTATION_SNIPPETS
        names |= {str(n).lower() for n, _k, s in MUTATION_SNIPPETS if str(s).startswith("enable:")}
    except Exception:  # noqa: BLE001
        pass
    try:
        from colony.domain_packs import STEM_MUTATIONS
        names |= {str(n).lower() for n, _k, s in STEM_MUTATIONS if str(s).startswith("enable:")}
    except Exception:  # noqa: BLE001
        pass
    try:
        from colony.harder_holdout import HARDER_BAND
        names |= {str(n).lower() for n in HARDER_BAND}
    except Exception:  # noqa: BLE001
        pass
    return names


def honest_kills(name: str, claim_text: str = "", *, use_oeis: bool = True,
                 handed: set[str] | None = None) -> list[str]:
    n = (name or "").strip().lower()
    if not n:
        return []
    kills: list[str] = []
    if n in (handed_in_names() if handed is None else handed):
        kills.append("handed_in_pack")
    if use_oeis:
        try:
            from colony.novelty_shadow import shadow_score
            r = shadow_score(name, claim_text)
            s = float(r.get("shadow_textbook_reuse") or 0.0)
            if r.get("status") == "ok" and s >= OEIS_KILL_AT:
                kills.append(f"oeis_names_match={s}")
        except Exception:  # noqa: BLE001 - no index / unreadable: no OEIS kill
            pass
    return kills


def recount(rows: Iterable[Mapping[str, Any]], *, window: int = 30) -> dict[str, Any]:
    """Old vs honest novelty on logged gate rows (report only; rows are never edited).

    Same window and per-target-latest counting as novelty_gate._persist_system /
    fitness._novelty_term. The honest pass applies ``handed_in_pack`` only (OEIS is
    query-dependent on the claim text, which rows do not keep in full).
    """
    from colony.novelty_gate import per_target_tally
    recent = list(rows)[-window:]
    handed = handed_in_names()
    old_h, old_k = per_target_tally(recent)
    honest_rows = []
    flipped: list[str] = []
    for r in recent:
        r2 = dict(r)
        if r2.get("novel_to_commons") and honest_kills(str(r2.get("mutation") or ""), use_oeis=False,
                                                       handed=handed):
            r2["novel_to_commons"] = False
            flipped.append(str(r2.get("mutation")))
        honest_rows.append(r2)
    new_h, new_k = per_target_tally(honest_rows)

    def _nov(h: int, k: int) -> float:
        return round(min(1.0, h / (h + k)), 4) if (h + k) else 0.4
    return {"window": len(recent), "old": {"hits": old_h, "kills": old_k, "novelty": _nov(old_h, old_k)},
            "honest": {"hits": new_h, "kills": new_k, "novelty": _nov(new_h, new_k)},
            "flipped": flipped}


if __name__ == "__main__":
    import json
    from colony.novelty_gate import GATE_LOG
    rows = []
    if GATE_LOG.exists():
        for ln in GATE_LOG.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(ln))
            except ValueError:
                continue
    print(json.dumps(recount(rows), indent=2))
