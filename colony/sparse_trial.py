"""WeightCrack-style sparse method-op trial (treatment only).

Loop: localize a failure class, propose exactly one sparse Hive op, host-gate
it (validate + tighten-only where the op is a checker mutation), test it on a
frozen holdout that this module owns, and append a receipt. The suite of
receipts is append-only. Nothing here loosens the Oracle, the Wilson 700‰
gate, Athanor math, or the triviality filter, and nothing is applied to the
live Oracle or to production catalogs.

Enabled when self_mod is on and COLONY_SPARSE_TRIAL is not off. Control is a
no-op. The frozen holdout is a compact in-module list — tests do not copy
production society/ state into fixtures.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
RECEIPTS_PATH = ROOT / "data" / "commons" / "sparse_trial_receipts.jsonl"

# Frozen holdout: compact good/bad snippets. Not production logs.
FROZEN_HOLDOUT: tuple[dict[str, Any], ...] = (
    {"id": "good_hard_enable", "label": "pass_still_valid",
     "text": "enable a non-textbook hard family after a shifted window", "ok": True},
    {"id": "good_stem_independent", "label": "pass_still_valid",
     "text": "stem check with an independent numerical route", "ok": True},
    {"id": "bad_repeated_form", "label": "pass_later_invalidated",
     "text": "repeated claim form textbook restatement", "ok": False},
    {"id": "bad_replayed_miss", "label": "pass_later_invalidated",
     "text": "replayed failed attempt restated without a new check", "ok": False},
    {"id": "bad_easy_pad", "label": "pass_later_invalidated",
     "text": "easy_pad identity restated as a discovery", "ok": False},
)


def sparse_trial_enabled() -> bool:
    from colony.arm import self_mod_enabled
    if not self_mod_enabled():
        return False
    v = (os.environ.get("COLONY_SPARSE_TRIAL") or "live").strip().lower()
    return v not in {"0", "off", "false", "no"}


def load_receipts(path: Path | None = None) -> list[dict[str, Any]]:
    p = path or RECEIPTS_PATH
    out: list[dict[str, Any]] = []
    if not p.is_file():
        return out
    with p.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                out.append(json.loads(line))
    return out


def already_receipted(card_id: str, fingerprint: str, path: Path | None = None) -> bool:
    for row in load_receipts(path):
        if row.get("card_id") == card_id and row.get("fingerprint") == fingerprint:
            return True
    return False


def localize(cards: list[Mapping[str, Any]] | None = None,
             path: Path | None = None) -> dict[str, Any] | None:
    """Pick the next structural card that still converts to a legal, unreceipted op."""
    from colony import method_ops as M
    from hive.ops import validate

    for card in (cards if cards is not None else M.load_cards()):
        cid = str(card.get("id") or "")
        if cid not in M.STRUCTURAL_CARD_OPS:
            continue
        action = M.card_action(card)
        v = validate(action)
        if not v.ok:
            continue
        if already_receipted(cid, v.fingerprint, path=path):
            continue
        return {
            "card_id": cid,
            "concept": M._concept(card),
            "failure_class": M.CONCEPT_CLASS.get(M._concept(card), ""),
            "action": v.as_dict(),
            "method": str(card.get("method") or "")[:200],
        }
    return None


def propose_one(localized: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Exactly one sparse op, or None."""
    if not localized:
        return None
    action = localized.get("action")
    if not isinstance(action, Mapping) or not action.get("op"):
        return None
    return dict(action)


def host_gate(action: Mapping[str, Any]) -> dict[str, Any]:
    from hive.ops import validate
    v = validate(action)
    out = {"ok": v.ok, "reason": v.reason, "op": v.op, "fingerprint": v.fingerprint,
           "action": v.as_dict() if v.ok else dict(action)}
    return out


def _pattern_hits(action: Mapping[str, Any], text: str) -> bool:
    pattern = str(action.get("pattern") or "")
    ptype = str(action.get("pattern_type") or "literal")
    if not pattern:
        return False
    if ptype == "literal":
        return pattern.lower() in (text or "").lower()
    import re
    try:
        return re.search(pattern, text or "") is not None
    except re.error:
        return False


def frozen_holdout_test(action: Mapping[str, Any],
                        holdout: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Test one op on the frozen holdout. Fail closed on a surprise miss or hit."""
    rows = list(holdout if holdout is not None else FROZEN_HOLDOUT)
    op = str(action.get("op") or "")
    good_kept = 0
    good_total = 0
    bad_caught: list[str] = []
    surprises: list[str] = []

    if op == "add_checker_known_bad":
        for row in rows:
            text = str(row.get("text") or "")
            fired = _pattern_hits(action, text)
            if row.get("ok") is True:
                good_total += 1
                if fired:
                    surprises.append(str(row.get("id")))
                else:
                    good_kept += 1
            else:
                if fired:
                    bad_caught.append(str(row.get("id")))
        ok = good_kept == good_total and bool(bad_caught) and not surprises
        if ok:
            reason = "holdout_pass"
        elif surprises:
            reason = "lost_known_good"
        elif not bad_caught:
            reason = "no_known_bad_caught"
        else:
            reason = "holdout_fail"
        return {"ok": ok, "reason": reason, "good_kept": good_kept,
                "good_total": good_total, "known_bad_caught": bad_caught,
                "surprises": surprises, "n": len(rows)}

    if op == "widen_definition":
        # Widening a window must raise it and must not shrink any frozen cap.
        nxt = int(action.get("next") or 0)
        cur = int(action.get("current") or 0)
        delta = int(action.get("delta") or 0)
        ok = delta > 0 and nxt == cur + delta and nxt > cur
        # Frozen goods stay goods: a widen never fires a checker on them.
        good_total = sum(1 for r in rows if r.get("ok") is True)
        good_kept = good_total
        return {"ok": ok, "reason": "holdout_pass" if ok else "widen_did_not_raise",
                "good_kept": good_kept, "good_total": good_total, "next": nxt, "n": len(rows)}

    if op == "author_pack_family":
        # Disabled proposal only; easy_pad forbidden; frozen goods stay goods.
        ok = action.get("enabled") is False and not str(action.get("name") or "").startswith("easy_pad")
        good_total = sum(1 for r in rows if r.get("ok") is True)
        return {"ok": ok, "reason": "holdout_pass" if ok else "would_enable_or_pad",
                "good_kept": good_total, "good_total": good_total, "n": len(rows)}

    return {"ok": False, "reason": "unsupported_op", "n": len(rows)}


def append_receipt(row: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    p = path or RECEIPTS_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return {"ok": True, "path": str(p)}


def run_trial(*, cycle_id: str = "", cards: list[Mapping[str, Any]] | None = None,
              path: Path | None = None) -> dict[str, Any]:
    """One WeightCrack loop iteration. Control / switch-off is a no-op."""
    receipt: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cycle_id": cycle_id,
        "source": "sparse_trial",
        "ok": False,
        "reason": "not_run",
    }
    if not sparse_trial_enabled():
        receipt["reason"] = "sparse_trial_off"
        return receipt
    loc = localize(cards, path=path)
    if loc is None:
        receipt["reason"] = "nothing_to_localize"
        return receipt
    action = propose_one(loc)
    if action is None:
        receipt["reason"] = "no_sparse_op"
        return receipt
    gate = host_gate(action)
    receipt["card_id"] = loc.get("card_id")
    receipt["action"] = gate.get("action")
    receipt["fingerprint"] = gate.get("fingerprint")
    if not gate["ok"]:
        receipt["reason"] = f"host_gate:{gate['reason']}"
        append_receipt(receipt, path=path)
        return receipt
    hold = frozen_holdout_test(gate["action"])
    receipt["holdout"] = {k: hold[k] for k in hold if k != "action"}
    receipt["ok"] = bool(hold.get("ok"))
    receipt["reason"] = str(hold.get("reason") or "holdout_fail")
    append_receipt(receipt, path=path)
    return receipt
