"""Hive: agents label failures, retrieve fixes, and learn.

Each evolve cycle:

* every swarm role independently labels observed failures and proposes
  a bounded fix action from the closed vocabulary in ``hive.ops``
* proposals are scored by Bitwork retrieval against the shared,
  append-only fix library
* disagreements are resolved by a vote plus Bitwork confidence; the
  Wilson 95% gate abstains when the calibrated lower bound is below
  700 permille
* at most ``MAX_ACTIONS_PER_CYCLE`` accepted actions are applied,
  knob changes through the existing self-heal trial / adopt / revert
  machinery (and its corrected ``new_depth`` metric), other ops
  through an equivalent windowed trial using the same fixed metric
* outcomes (adopt = positive example, revert = negative example) are
  written back to the shared library so the next cycle's routing
  compounds what just happened

The Oracle, the P ≥ 0.70 gate, the 150 cap, Athanor math, the
append-only witness, and human authorize are not in this loop and
cannot be set. Failures here never break the evolve cycle. No
external model is called.
"""
from __future__ import annotations

import os

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

import hive.ops as FA
import hive.library as FL
from hive.bitwork import (
    WILSON_ACCEPT_PERMILLE,
    Match,
    Router,
    action_fingerprint,
    margin_bucket,
    wilson_lower_permille,
)

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "society" / "systems" / "swarm_learn.json"
EVENT_LOG = ROOT / "data" / "commons" / "swarm_learn.jsonl"
RULES_PATH = ROOT / "society" / "systems" / "swarm_rules.json"

# At most this many accepted actions begin a trial on one cycle.
# One is enough: self-heal already allows only one knob trial at a time.
MAX_ACTIONS_PER_CYCLE = 1

# Existing colony personas used as swarm roles. Each has a focus.
SWARM_ROLES: tuple[str, ...] = (
    "improver",
    "pathfinder",
    "stem_checker",
    "surveyor",
    "archivist",
    "legislator",
)

# Role → diagnosis kinds it will label, and ops it may propose.
_ROLE_FOCUS: dict[str, dict[str, Any]] = {
    "improver": {
        "labels": (
            "repeated_targets", "no_progress_perturb", "immediate_reentry",
            "dead_end_streak", "flat_passes", "high_revert_rate",
            "empty_perturb_pool", "method_card",
        ),
        "ops": ("set_knob", "add_family_rotation", "reorder_desk"),
        "preferred_knobs": (
            "perturb_epsilon", "unused_menu_cycles", "perturb_cooldown_cycles",
            "step_size", "park_cycles",
            "desk_budget", "curriculum_pace", "retry_policy_cycles",
            "routing_explore_weight",
        ),
    },
    "pathfinder": {
        # Pathfinder yields on empty_perturb_pool: a skip of already-held
        # ranges cannot fill an empty candidate pool.
        "labels": (
            "repeated_targets", "no_progress_perturb", "dead_end_streak",
            "empty_claim_label", "parked_proof_chain", "immediate_reentry",
        ),
        "ops": ("add_skip_rule", "add_park_rule"),
        "preferred_knobs": (),
    },
    "stem_checker": {
        "labels": ("trivial_claim", "empty_claim_label"),
        "ops": ("add_triviality_candidate",),
        "preferred_knobs": (),
    },
    "surveyor": {
        "labels": ("depth_at_physical_cap", "empty_perturb_pool"),
        "ops": ("set_knob", "mark_ceiling"),
        "preferred_knobs": (
            "fast_term_cap", "gf_term_cap", "deep_term_cap",
            "deep_digits", "deep_seconds",
        ),
    },
    "archivist": {
        # Pure retrieval: any label, whatever Bitwork ranks first.
        "labels": (),
        "ops": tuple(FA.OPS),
        "preferred_knobs": (),
    },
    "legislator": {
        "labels": ("invariant_touch",),
        "ops": (),  # votes, does not propose
        "preferred_knobs": (),
    },
}

METRICS_KEEP = 48
EVIDENCE_KEEP = 200
CURVE_KEEP = 200

# One rule fingerprint: cooldown after a revert, retire after two reverts.
RULE_REVERT_COOLDOWN_CYCLES = 7
RULE_REVERTS_TO_RETIRE = 2


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _event_id() -> str:
    return uuid.uuid4().hex[:16]


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _append_jsonl(path: Path, record: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(dict(record), sort_keys=True, default=str, ensure_ascii=False)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "seeded": False,
        "trial": None,
        "rules": [],
        "evidence": [],
        "curve": [],
        "adopted_count": 0,
        "reverted_count": 0,
        "abstained_count": 0,
        "applied_count": 0,
        "proposals_count": 0,
        "library_size": 0,
        "library_records": 0,
        "last_replay": None,
        "last_decision": None,
        "first_seen": {},
        "first_adopted": {},
        "seen_heal_ids": [],
        "seen_shadow_ids": [],
        "cycle_index": 0,
        "cycles": [],
        "calibration": None,
        "replay_calibrated": None,
        "shadows": [],
        "library_persisted": False,
        "pending_apply": None,
        "retired_actions": {},
        "rule_cooldowns": {},
        "retired_rules": {},
    }


def load_state() -> dict[str, Any]:
    st = _empty_state()
    if not STATE_PATH.exists():
        return st
    try:
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return st
    if not isinstance(raw, dict):
        return st
    for k in st:
        if k in raw:
            st[k] = raw[k]
    for k in ("pending_defer_ledger", "pending_capped"):  # item 120 (only written with the cap on)
        if k in raw:
            st[k] = raw[k]
    st["adopted_count"] = int(st.get("adopted_count") or 0)
    st["reverted_count"] = int(st.get("reverted_count") or 0)
    st["abstained_count"] = int(st.get("abstained_count") or 0)
    st["applied_count"] = int(st.get("applied_count") or 0)
    st["proposals_count"] = int(st.get("proposals_count") or 0)
    st["library_size"] = int(st.get("library_size") or 0)
    st["library_records"] = int(st.get("library_records") or 0)
    st["cycle_index"] = int(st.get("cycle_index") or 0)
    st["seen_heal_ids"] = list(st.get("seen_heal_ids") or [])[-400:]
    st["cycles"] = list(st.get("cycles") or [])[-200:]
    st["evidence"] = list(st.get("evidence") or [])[-EVIDENCE_KEEP:]
    st["curve"] = list(st.get("curve") or [])[-CURVE_KEEP:]
    st["rules"] = [r for r in list(st.get("rules") or []) if isinstance(r, dict)]
    st["shadows"] = [s for s in list(st.get("shadows") or []) if isinstance(s, dict)]
    st["seen_shadow_ids"] = list(st.get("seen_shadow_ids") or [])[-400:]
    if not isinstance(st.get("calibration"), dict):
        st["calibration"] = None
    if not isinstance(st.get("pending_apply"), dict):
        st["pending_apply"] = None
    if not isinstance(st.get("retired_actions"), dict):
        st["retired_actions"] = {}
    if not isinstance(st.get("rule_cooldowns"), dict):
        st["rule_cooldowns"] = {}
    if not isinstance(st.get("retired_rules"), dict):
        st["retired_rules"] = {}
    return st


def save_rules(rules: list[Any] | None = None) -> None:
    """Write the committed rules snapshot, even when the list is empty.

    Item 40: ``swarm_rules.json`` was listed as a committed snapshot
    but was never written, so a later non-empty rules list would not
    persist across CI runs.
    """
    rows = [r for r in list(rules or []) if isinstance(r, dict)]
    payload = {
        "version": 1,
        "rules": rows,
        "n": len(rows),
        "updated_at": _utc(),
        "applied_to_live_oracle": False,
        "authorized": False,
        "note": (
            "Active non-knob Hive rules. An empty list is a valid "
            "snapshot and must be written so the file persists."
        ),
    }
    _atomic_write(RULES_PATH, json.dumps(payload, indent=2, sort_keys=True, default=str))


def save_state(state: dict[str, Any]) -> None:
    cleaned = dict(state)
    cleaned["evidence"] = list(cleaned.get("evidence") or [])[-EVIDENCE_KEEP:]
    cleaned["curve"] = list(cleaned.get("curve") or [])[-CURVE_KEEP:]
    cleaned["applied_to_live_oracle"] = False
    cleaned["authorized"] = False
    _atomic_write(STATE_PATH, json.dumps(cleaned, indent=2, sort_keys=True, default=str))
    # Always write the rules snapshot next to the other Hive snapshots.
    try:
        save_rules(cleaned.get("rules") or [])
    except Exception:
        pass


def append_log(record: Mapping[str, Any]) -> None:
    row = dict(record)
    row.setdefault("ts", _utc())
    row.setdefault("id", _event_id())
    row["applied_to_live_oracle"] = False
    row["authorized"] = False
    _append_jsonl(EVENT_LOG, row)


def append_evidence(state: dict[str, Any], event: Mapping[str, Any]) -> dict[str, Any]:
    ev = dict(event)
    ev.setdefault("id", _event_id())
    ev.setdefault("ts", _utc())
    ev["applied_to_live_oracle"] = False
    ev["authorized"] = False
    evidence = list(state.get("evidence") or [])
    evidence.append(ev)
    state["evidence"] = evidence[-EVIDENCE_KEEP:]
    append_log(ev)
    return ev


# ---------------------------------------------------------------------------
# Observations and role proposals
# ---------------------------------------------------------------------------

def observe(cycle_id: str = "") -> list[dict[str, Any]]:
    """Current-cycle findings, plus any raw failures just mined."""
    findings: list[dict[str, Any]] = []
    try:
        from hive import host
        findings.extend(host.diagnose(cycle_id) or [])
    except Exception:
        pass
    return [f for f in findings if isinstance(f, dict) and f.get("kind")]


@dataclass
class Proposal:
    role: str
    label: str
    action: dict[str, Any]
    fingerprint: str
    symptom: str
    match: Match | None = None
    ok: bool = True
    reason: str = "ok"
    veto: bool = False
    card_id: str = ""
    method: str = ""

    def as_dict(self) -> dict[str, Any]:
        m = self.match
        return {
            "role": self.role,
            "label": self.label,
            "action": self.action,
            "fingerprint": self.fingerprint,
            "symptom": self.symptom,
            "ok": self.ok,
            "reason": self.reason,
            "veto": self.veto,
            "card_id": self.card_id,
            "method": self.method,
            "score": None if m is None else m.score,
            "margin": None if m is None else m.margin,
            "lower_permille": None if m is None else m.lower_permille,
            "abstained": None if m is None else m.abstained,
            "accepted": None if m is None else m.accepted,
            "prototype_key": None if m is None else m.prototype_key,
        }


def _symptom_for(finding: Mapping[str, Any]) -> str:
    """Build the Bitwork query from a live finding.

    Uses the same structured tokens as seed ``feature_text`` (failure
    class, exit_reason, cap_reason, desk, stall_reason, target_kind).
    Unique cycle ids and raw evidence dumps are omitted so a live
    finding can actually match the seed it is supposed to retrieve.
    """
    kind = str(finding.get("kind") or finding.get("label") or "")
    rec = dict(finding)
    rec.setdefault("failure_class", kind)
    rec.setdefault("label", kind)
    ev = rec.get("evidence") if isinstance(rec.get("evidence"), Mapping) else {}
    # Lift structured fields from evidence so feature_text sees them
    # at the top level, without dumping the rest of the evidence.
    for key in FL.STRUCTURED_KEYS:
        if not rec.get(key) and ev.get(key):
            rec[key] = ev[key]
    if not rec.get("symptom"):
        rec["symptom"] = kind.replace("_", " ")
    return FL.feature_text(rec)


def _unused_family_for(evidence: Mapping[str, Any]) -> str | None:
    """First unused closed-set family, from evidence or the host. Deterministic."""
    listed = evidence.get("unused_families") if isinstance(evidence, Mapping) else None
    if isinstance(listed, list):
        for f in listed:
            name = str(f or "").strip().lower()
            if name and name in FA.KNOWN_FAMILIES:
                return name
    try:
        from hive import host
        getter = getattr(host, "unused_rotation_families", None)
        families = list(getter() if getter else [])
        for f in families:
            name = str(f or "").strip().lower()
            if name and name in FA.KNOWN_FAMILIES:
                return name
    except Exception:
        pass
    known = sorted(FA.KNOWN_FAMILIES)
    return known[0] if known else None


def _is_empty_pool_skip(finding: Mapping[str, Any], action: Mapping[str, Any] | None) -> bool:
    """True when a retrieved skip would be applied to an empty pool."""
    if not action:
        return False
    kind = str(finding.get("kind") or finding.get("label") or "")
    if kind != "empty_perturb_pool":
        return False
    return (
        str(action.get("op") or "") == "add_skip_rule"
        and str(action.get("target_kind") or "") == "already_held_range"
    )


def skip_bound_knobs_enabled() -> bool:
    """Item 101 kill switch (HIVE_SKIP_BOUND_KNOBS=off restores the old first-suggestion pick)."""
    return (os.environ.get("HIVE_SKIP_BOUND_KNOBS") or "on").strip().lower() != "off"


def _first_legal_knob(cands: list[dict[str, Any]]) -> dict[str, Any]:
    """Item 101: the first candidate knob move that is still legal.

    The failure log showed 22 of 23 Hive picks that started nothing abstained with
    ``no_legal_proposal``: the only finding was ``depth_at_physical_cap`` and every role proposed
    ``fast_term_cap up``, which is already at its bound (``step_hits_bound``), although
    ``gf_term_cap up`` (the next self-heal suggestion for the same finding) was legal. This
    skips suggestions that cannot move and keeps the order otherwise. Candidate side only: the
    validation, the legislator veto, the vote and the Wilson 700 permille gate are unchanged.
    When none is legal it returns the first candidate (the old behaviour, still rejected).
    """
    if not skip_bound_knobs_enabled() or len(cands) == 1:
        return dict(cands[0])
    for a in cands:
        try:
            if FA.validate(_with_frontier_value(dict(a))).ok:
                return dict(a)
        except Exception:  # noqa: BLE001
            continue
    return dict(cands[0])


def _action_for_role(
    role: str,
    finding: Mapping[str, Any],
    retrieved: Match | None,
) -> dict[str, Any] | None:
    """Pick a legal action for this role, preferring a Bitwork retrieval."""
    focus = _ROLE_FOCUS[role]
    kind = str(finding.get("kind") or "")
    ev = finding.get("evidence") if isinstance(finding.get("evidence"), Mapping) else {}
    # A method-card or colony-improver suggestion, if the op is in this
    # role's closed set. Hive still validates and votes; this only picks
    # the candidate. The Wilson 700‰ gate is unchanged.
    focus_ops = focus.get("ops") or ()
    card_action = finding.get("card_action") or ev.get("card_action")
    if isinstance(card_action, Mapping) and str(card_action.get("op") or "") in focus_ops:
        return dict(card_action)
    # Archivist: whatever Bitwork retrieved, if the op is legal.
    if role == "archivist" and retrieved is not None:
        # retrieved.action_key is a fingerprint; we need the action dict
        # from the prototype source. Fall through if we cannot parse it.
        return None  # filled by the caller with the library action
    ops = focus.get("ops") or ()
    if kind == "empty_perturb_pool":
        # Pathfinder yields. Improver rotates in an unused family.
        # Surveyor proposes a cap raise only when holds sit at a cap.
        if "add_family_rotation" in ops:
            family = _unused_family_for(ev)
            if family:
                return {"op": "add_family_rotation", "family": family}
        if "set_knob" in ops:
            suggest = list(finding.get("suggest") or ev.get("suggest") or [])
            knobs = list(focus.get("preferred_knobs") or [])
            for knob, direction in suggest:
                if knobs and knob not in knobs:
                    continue
                return {"op": "set_knob", "name": knob, "direction": direction}
            if ev.get("cap_holds"):
                return {"op": "set_knob", "name": "fast_term_cap", "direction": "up"}
        return None
    if "set_knob" in ops:
        knobs = list(focus.get("preferred_knobs") or [])
        # Prefer a diagnosis suggestion from self-heal when the knob is
        # in this role's list.
        cands: list[dict[str, Any]] = []
        try:
            from hive import host
            for knob, direction in host.DIAGNOSIS_SUGGESTIONS.get(kind, []):
                if knobs and knob not in knobs:
                    continue
                cands.append({"op": "set_knob", "name": knob, "direction": direction})
        except Exception:
            pass
        if knobs:
            cands.append({"op": "set_knob", "name": knobs[0], "direction": "up"})
        if cands:
            return _first_legal_knob(cands)
    if "add_skip_rule" in ops and kind in (
        "repeated_targets", "no_progress_perturb", "empty_claim_label",
    ):
        targets = list(ev.get("targets") or ev.get("session_targets") or [])
        target = str(targets[0]) if targets else ""
        kind_tag = {
            "empty_claim_label": "empty_label",
            "no_progress_perturb": "already_held_range",
            "repeated_targets": "repeated_target",
        }.get(kind, kind)
        action: dict[str, Any] = {"op": "add_skip_rule", "cycles": 8, "target_kind": kind_tag}
        if target and FA._clean_id(target):
            action["target"] = FA._clean_id(target)
        return action
    if "add_park_rule" in ops and kind in ("dead_end_streak", "parked_proof_chain"):
        return {"op": "add_park_rule", "cycles": 12, "target_kind": "proof_chain_parked" if "proof" in kind else "dead_end"}
    if "mark_ceiling" in ops and kind == "depth_at_physical_cap":
        target = FA._clean_id(ev.get("target") or ev.get("id") or "held-at-cap") or "held-at-cap"
        depth = ev.get("depth") or ev.get("cap") or 1200
        return {"op": "mark_ceiling", "target": target, "depth": depth, "reason": "evaluator_cap"}
    if "set_knob" in ops and kind == "depth_at_physical_cap":
        return {"op": "set_knob", "name": "fast_term_cap", "direction": "up"}
    if "add_triviality_candidate" in ops:
        pattern = str(ev.get("pattern") or "textbook identity restated")[:FA.PATTERN_LEN_HI]
        return {
            "op": "add_triviality_candidate",
            "pattern": pattern,
            "pattern_type": "literal",
        }
    return None


def _library_action(router: Router, match: Match | None) -> dict[str, Any] | None:
    if match is None:
        return None
    # Recover the action dict from the prototype key via the library.
    try:
        for row in FL.load_records():
            if str(row.get("id") or "") == match.prototype_key:
                action = row.get("action")
                if isinstance(action, Mapping):
                    return dict(action)
    except Exception:
        return None
    return None


def _with_frontier_value(action: Mapping[str, Any]) -> dict[str, Any]:
    """Item 67: a direction-only cap raise takes its value from the live frontier.

    The value is the first step past a bound target's recorded cap that
    the read-only predictor says binds a target, clamped to the knob's
    existing bounds. Explicit values and non-cap knobs are unchanged.
    """
    out = dict(action)
    if str(out.get("op") or "") != "set_knob" or out.get("value") is not None:
        return out
    name = str(out.get("name") or "")
    direction = str(out.get("direction") or "")
    if not name or direction != "up":
        return out
    try:
        from hive import host
        if not host.heal_is_cap_knob(name):
            return out
        nxt = host.heal_frontier_cap_value(name, direction, current=host.heal_current_knob(name))
    except Exception:
        return out
    if nxt is not None:
        out["value"] = nxt
    return out


# ---------------------------------------------------------------------------
# Item 67: retire an action that was deferred as no_bound_predicted_target
# ---------------------------------------------------------------------------

RETIRE_REASON = "no_bound_predicted_target"
RETIRED_KEEP = 50


def _retire_key_for(action: Mapping[str, Any] | None) -> str:
    if not isinstance(action, Mapping) or str(action.get("op") or "") != "set_knob":
        return ""
    try:
        from hive import host
        return str(host.heal_cap_retire_key(str(action.get("name") or "")) or "")
    except Exception:
        return ""


def retire_action(
    state: dict[str, Any],
    proposal: "Proposal",
    cycle_id: str,
    *,
    reason: str = RETIRE_REASON,
    detail: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Mark this exact action (knob, direction, value) dead under the current state.

    Recorded append-only as an ``action_retired`` evidence row. The
    retirement lapses when the state key (knob value plus the bound
    targets' recorded caps) changes. Gates are not touched.
    """
    key = _retire_key_for(proposal.action)
    if not key:
        return None
    retired = dict(state.get("retired_actions") or {})
    fp = str(proposal.fingerprint or "")
    prev = retired.get(fp) if isinstance(retired.get(fp), dict) else None
    if prev and str(prev.get("key") or "") == key:
        return prev
    ev = append_evidence(state, {
        "event": "action_retired",
        "cycle_id": cycle_id,
        "reason": reason,
        "fingerprint": fp,
        "action": dict(proposal.action or {}),
        "label": proposal.label,
        "role": proposal.role,
        "retire_key": key,
        **({"detail": dict(detail)} if detail else {}),
    })
    rec = {"key": key, "cycle_id": cycle_id, "reason": reason, "evidence_id": ev.get("id")}
    retired[fp] = rec
    if len(retired) > RETIRED_KEEP:
        retired = dict(list(retired.items())[-RETIRED_KEEP:])
    state["retired_actions"] = retired
    return rec


def is_retired(state: Mapping[str, Any], proposal: "Proposal") -> bool:
    rec = (state.get("retired_actions") or {}).get(str(proposal.fingerprint or ""))
    if not isinstance(rec, Mapping):
        return False
    key = _retire_key_for(proposal.action)
    return bool(key) and str(rec.get("key") or "") == key


def drop_retired_proposals(state: dict[str, Any], proposals: list["Proposal"]) -> list[str]:
    """Make retired proposals ineligible so the runner-up or a fresh proposal can win."""
    dropped: list[str] = []
    for p in proposals:
        if p.ok and not p.veto and is_retired(state, p):
            p.ok = False
            p.reason = "retired_dead_action"
            dropped.append(str(p.fingerprint or ""))
    return dropped



def _priors(name: str, *args: Any, default: Any = 0) -> Any:
    """Item 115: host-bound priors (see ``hive.host.bind_priors``). Unbound = ``default``."""
    try:
        from hive import host
        return host.priors_call(name, *args, default=default)
    except Exception:  # noqa: BLE001
        return default


def _failure_penalty(fingerprint: str, limit: int = 20) -> int:
    """Non-positive penalty from recent identical self-change failures (host prior; 0 unbound/off)."""
    try:
        return int(_priors("failure_penalty", fingerprint, limit, default=0) or 0)
    except (TypeError, ValueError):
        return 0


def _ucb_bonus(fingerprint: str, c: int = 80) -> int:
    """UCB-style exploration bonus (host prior; 0 unbound/off)."""
    try:
        return int(_priors("ucb_bonus", fingerprint, c, default=0) or 0)
    except (TypeError, ValueError):
        return 0


def _apply_evolutionary_bias(proposal: "Proposal") -> "Proposal":
    """Fail-open score adjustment from the host's priors (item 115: behind the host switch).

    Creates a new Match (frozen dataclass) with adjusted score.
    Does not mutate. Does not change the Wilson gate or vote structure.
    """
    if proposal is None or proposal.match is None:
        return proposal
    try:
        from dataclasses import replace
        try:
            delta = int(_priors("bias_delta", proposal, default=0) or 0)
        except (TypeError, ValueError):
            delta = 0
        if delta == 0:
            return proposal
        old = proposal.match
        new_match = replace(old, score=int(getattr(old, "score", 0)) + delta)
        try:
            return replace(proposal, match=new_match)
        except Exception:  # noqa: BLE001
            proposal.match = new_match
            return proposal
    except Exception:  # noqa: BLE001
        return proposal


def propose_for_role(
    role: str,
    findings: list[dict[str, Any]],
    router: Router,
) -> Proposal | None:
    """One proposal from one role. Deterministic given findings and library."""
    focus = _ROLE_FOCUS[role]
    wanted = set(focus.get("labels") or ())
    # Legislator never proposes; it only vetoes later.
    if role == "legislator":
        return None
    # Prefer a finding this role cares about; archivist takes the first.
    # Improver: a legal method-card finding is this role's proposal so
    # the card reaches the vote and competes with other roles' failure
    # actions. The vote (and the Wilson gate) still decide the winner;
    # this does not auto-apply the card.
    chosen: dict[str, Any] | None = None
    if role == "improver":
        for f in findings:
            if str(f.get("kind") or "") != "method_card":
                continue
            if isinstance(f.get("card_action"), Mapping) or f.get("suggest"):
                chosen = f
                break
    if chosen is None:
        for f in findings:
            kind = str(f.get("kind") or "")
            if not wanted or kind in wanted:
                chosen = f
                break
    if chosen is None and role == "archivist" and findings:
        chosen = findings[0]
    if chosen is None:
        return None
    symptom = _symptom_for(chosen)
    retrieved = router.classify(symptom)
    action = None
    if role == "archivist":
        action = _library_action(router, retrieved)
        if _is_empty_pool_skip(chosen, action):
            action = None
    if action is None:
        action = _action_for_role(role, chosen, retrieved)
    if action is None:
        return None
    action = _with_frontier_value(action)
    validated = FA.validate(action)
    ev = chosen.get("evidence") if isinstance(chosen.get("evidence"), Mapping) else {}
    card_id = str(chosen.get("card_id") or ev.get("card_id") or "")
    method = str(chosen.get("method") or ev.get("method") or "")
    if not validated.ok:
        return Proposal(
            role=role,
            label=str(chosen.get("kind") or ""),
            action=dict(action),
            fingerprint=validated.fingerprint,
            symptom=symptom,
            match=retrieved,
            ok=False,
            reason=validated.reason,
            card_id=card_id,
            method=method,
        )
    # Score the accepted action against the library.
    scored = router.score_action(symptom, validated.fingerprint)
    prop = Proposal(
        role=role,
        label=str(chosen.get("kind") or ""),
        action=validated.as_dict(),
        fingerprint=validated.fingerprint,
        symptom=symptom,
        match=scored or retrieved,
        ok=True,
        reason="ok",
        card_id=card_id,
        method=method,
    )
    biased = _apply_evolutionary_bias(prop)
    _priors("after_propose", prop, biased, default=None)
    return biased


def swarm_propose(
    findings: list[dict[str, Any]],
    router: Router,
) -> list[Proposal]:
    """Every role proposes independently, in a fixed role order."""
    out: list[Proposal] = []
    for role in SWARM_ROLES:
        p = propose_for_role(role, findings, router)
        if p is not None:
            out.append(p)
    return out


def _legislator_veto(proposals: list[Proposal]) -> list[Proposal]:
    """Mark proposals that touch a frozen rule. They cannot win a vote."""
    for p in proposals:
        if FA.touches_invariant(p.fingerprint) or FA.touches_invariant(p.action.get("name") or ""):
            p.veto = True
            p.ok = False
            p.reason = "legislator_veto_invariant"
        if str(p.action.get("op") or "") == "set_knob":
            if FA.touches_invariant(str(p.action.get("name") or "")):
                p.veto = True
                p.ok = False
                p.reason = "legislator_veto_invariant"
        v = FA.validate(p.action)
        if not v.ok and v.reason == "invariant":
            p.veto = True
            p.ok = False
            p.reason = "legislator_veto_invariant"
    return proposals


@dataclass
class VoteResult:
    winner: Proposal | None
    abstained: bool
    reason: str
    tallies: dict[str, int]
    lower_permille: int
    margin: int
    n_votes: int
    n_vetoes: int
    bucket: int = 0
    bucket_n: int = 0
    runner_up: Proposal | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "winner": None if self.winner is None else self.winner.as_dict(),
            "abstained": self.abstained,
            "reason": self.reason,
            "tallies": self.tallies,
            "lower_permille": self.lower_permille,
            "margin": self.margin,
            "n_votes": self.n_votes,
            "n_vetoes": self.n_vetoes,
            "bucket": self.bucket,
            "bucket_n": self.bucket_n,
            "runner_up": None if self.runner_up is None else self.runner_up.as_dict(),
            "wilson_gate": WILSON_ACCEPT_PERMILLE,
        }


def vote_audit_fields(result: VoteResult) -> dict[str, Any]:
    """Vote numbers written on every gate decision, for later audit.

    Used by ``abstain``, ``trial_start`` (apply), and ``apply_deferred``.
    The Wilson 95% lower bound and the 700 permille accept threshold
    are not changed here. ``reason`` is left to the caller so a
    deferred record can keep its deferral reason.
    """
    bucket = int(result.bucket)
    if not bucket and int(result.margin) > 0:
        bucket = int(margin_bucket(int(result.margin)))
    return {
        "margin": int(result.margin),
        "lower_permille": int(result.lower_permille),
        "bucket": bucket,
        "bucket_n": int(result.bucket_n),
        "tallies": dict(result.tallies),
        "n_votes": int(result.n_votes),
        "n_vetoes": int(result.n_vetoes),
        "winner": None if result.winner is None else result.winner.as_dict(),
        "runner_up": None if result.runner_up is None else result.runner_up.as_dict(),
        "wilson_gate": WILSON_ACCEPT_PERMILLE,
    }


def vote(
    proposals: list[Proposal],
    router: Router,
) -> VoteResult:
    """Majority of legal, non-vetoed proposals; ties broken by Bitwork score.

    The Wilson gate abstains when the winning margin's calibrated lower
    bound is below 700 permille (including when the bucket is empty).
    """
    _legislator_veto(proposals)
    legal = [p for p in proposals if p.ok and not p.veto]
    n_vetoes = sum(1 for p in proposals if p.veto)
    if not legal:
        return VoteResult(None, True, "no_legal_proposal", {}, 0, 0, 0, n_vetoes)
    tallies: dict[str, int] = {}
    by_fp: dict[str, list[Proposal]] = {}
    for p in legal:
        tallies[p.fingerprint] = tallies.get(p.fingerprint, 0) + 1
        by_fp.setdefault(p.fingerprint, []).append(p)
    # Sort: more votes, then higher Bitwork score, then fingerprint.
    def _key(fp: str) -> tuple[int, int, str]:
        score = max((p.match.score if p.match is not None else -10**9) for p in by_fp[fp])
        return (tallies[fp], score, fp)

    ranked = sorted(tallies, key=_key, reverse=True)
    winner_fp = ranked[0]
    winner = sorted(
        by_fp[winner_fp],
        key=lambda p: (-(p.match.score if p.match is not None else -10**9), p.role),
    )[0]
    margin = 0
    if winner.match is not None:
        margin = int(winner.match.margin)
    accepted, lower, bucket_n = router.would_accept(margin)
    # If this exact action has a scored match, prefer that gate.
    if winner.match is not None:
        lower = int(winner.match.lower_permille)
        accepted = bool(winner.match.accepted)
        bucket_n = int(winner.match.bucket_n)
    bucket = int(margin_bucket(margin))
    runner_up = None
    if len(ranked) > 1:
        rfp = ranked[1]
        runner_up = sorted(
            by_fp[rfp],
            key=lambda p: (-(p.match.score if p.match is not None else -10**9), p.role),
        )[0]
    if not accepted:
        return VoteResult(
            winner, True, "wilson_abstain", tallies, lower, margin,
            len(legal), n_vetoes, bucket, bucket_n, runner_up,
        )
    return VoteResult(
        winner, False, "accepted", tallies, lower, margin,
        len(legal), n_vetoes, bucket, bucket_n, runner_up,
    )


# ---------------------------------------------------------------------------
# Applying a winner through self-heal or an equivalent rule trial
# ---------------------------------------------------------------------------

def _baseline_is_confounded(
    window_rows: list[dict[str, Any]],
    *,
    heal_state: dict[str, Any] | None,
    host: Any,
) -> bool:
    """True when Hive must defer: real code/cap change, or no fingerprint.

    An in-flight or just-closed self-heal trial knob is excluded on both
    sides, matching ``trial_fingerprint_mismatch``. That is not a
    confound. A code, tree, or other-knob change still is.
    """
    fn = getattr(host, "heal_baseline_environment_confounded", None)
    if callable(fn):
        try:
            return bool(fn(window_rows, state=heal_state))
        except Exception:
            pass
    # Fallback: full-digest compare (legacy, treats a trial knob as a confound).
    try:
        if heal_state is not None:
            current_fp = str(host.heal_environment_fingerprint(state=heal_state).get("digest") or "")
        else:
            current_fp = str(host.heal_environment_fingerprint().get("digest") or "")
    except Exception:
        current_fp = ""
    if not current_fp:
        return True
    return any(str(r.get("env_fingerprint") or "") != current_fp for r in window_rows)


_SIGNAL_FIELDS = ("score", "new_oracle_targets", "new_depth", "oracle_pass_delta")


def _rows_have_signal(rows: Iterable[Mapping[str, Any]] | None) -> bool:
    """False for an empty window or all-zero rows (item 58). Hive-local copy."""
    for r in list(rows or []):
        if not isinstance(r, Mapping):
            continue
        for key in _SIGNAL_FIELDS:
            try:
                if float(r.get(key) or 0) != 0.0:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _reservation_holder(requester: str) -> str | None:
    """Item 104: the host's exclusive experiment reservation (None = free / standalone)."""
    try:
        from hive import host
        fn = getattr(host, "experiment_holder", None)
        return fn(requester) if callable(fn) else None
    except Exception:  # noqa: BLE001
        return "reservation_unreadable"


# Item 104: a Wilson-passing winner deferred only because another experiment holds the
# reservation is kept as pending_apply (same as a confounded baseline), not discarded.
# The gate is unchanged: it applies only if a later fresh vote passes Wilson again.
RESERVATION_DEFER_REASONS = (
    "self_heal_trial_running", "self_heal_trial_open", "self_build_trial_open",
    "hive_rule_trial_open", "reservation_unreadable",
)


def _pending_on_reservation() -> bool:
    import os
    return (os.environ.get("HIVE_PENDING_ON_RESERVATION") or "on").strip().lower() != "off"


def _heal_busy() -> bool:
    try:
        from hive import host
        return bool(host.heal_load_state().get("trial"))
    except Exception:
        return False


def _heal_window_rows(window: int) -> list[dict[str, Any]]:
    """Metric rows rescored with the corrected ``new_depth`` (PR #7)."""
    try:
        from hive import host
        st = host.heal_load_state()
        rows = [host.heal_rescore_metric_row(r) for r in list(st.get("metrics") or [])[-int(window):]]
        return rows
    except Exception:
        return []


def _heal_window_score(window: int) -> float | None:
    try:
        from hive import host
        w = int(window or host.heal_current_knob("evaluation_window"))
        rows = _heal_window_rows(w)
        if len(rows) < w:
            return None
        return float(host.heal_window_score(rows))
    except Exception:
        return None


def start_knob_trial(proposal: Proposal, *, cycle_id: str, state: dict[str, Any]) -> dict[str, Any]:
    """Hand a set_knob winner to self-heal's ``start_trial``."""
    if _heal_busy():
        return {"ok": False, "reason": "self_heal_trial_running"}
    held = _reservation_holder("self_heal")
    if held:
        return {"ok": False, "reason": held}
    action = proposal.action
    name = str(action.get("name") or "")
    direction = str(action.get("direction") or "up")
    try:
        from hive import host
        current_knob = host.heal_current_knob
        stepped_value = host.heal_stepped_value
        replay_proposal = host.heal_replay_proposal
        load_heal = host.heal_load_state
        start_trial = host.heal_start_trial
        window_score = host.heal_window_score
        rescore_metric_row = host.heal_rescore_metric_row
        KNOB_SPECS = host.KNOB_SPECS
        is_invariant_name = host.heal_is_invariant_name
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"self_heal_unavailable:{exc}"}
    if is_invariant_name(name) or name not in KNOB_SPECS:
        return {"ok": False, "reason": "unknown_or_invariant_knob"}
    st = load_heal()
    window = int(current_knob("evaluation_window"))
    metrics = list(st.get("metrics") or [])
    if len(metrics) < window:
        return {"ok": False, "reason": "not_enough_metrics"}
    cur = current_knob(name)
    is_cap = bool(host.heal_is_cap_knob(name))
    if is_cap and direction == "up" and action.get("direction"):
        # Item 67: same live-frontier value the proposal carried.
        nxt = host.heal_frontier_cap_value(name, direction, current=cur)
    elif "value" in action and action.get("direction"):
        nxt = stepped_value(name, direction, current=cur)
    elif "value" in action:
        nxt = action.get("value")
    else:
        nxt = stepped_value(name, direction, current=cur)
    if nxt is None:
        return {"ok": False, "reason": "step_hits_bound"}
    replay = replay_proposal(name, cur, nxt, direction=direction, evidence=list(st.get("evidence") or []))
    if not replay.get("accepted"):
        return {"ok": False, "reason": "self_heal_replay_rejected", "replay": replay}
    baseline_rows = [rescore_metric_row(r) for r in metrics[-window:]]
    if _baseline_is_confounded(baseline_rows, heal_state=st, host=host):
        return {"ok": False, "reason": "confounded_baseline"}
    explore: dict[str, Any] = {}
    has_signal = _rows_have_signal(baseline_rows)
    # Item 66: a Hive/swarm cap-knob trial runs the same read-only
    # predictor as a self-heal cap trial (with the item 63 cap_reason ->
    # knob binding), so it carries predicted_targets and is scored on
    # depth gain at those targets (item 64). start_trial snapshots
    # pre_trial_depths before the first trial cycle.
    predicted: list[str] = []
    if is_cap or not has_signal:
        try:
            predicted = [str(x) for x in (host.heal_predicted_new_targets(name, nxt) or []) if x]
        except Exception:
            predicted = []
    if not has_signal:
        # Same exception as self-heal: a cap change that makes new real
        # targets eligible may run as an exploratory, attributed trial.
        if not predicted:
            return {"ok": False, "reason": "no_signal_baseline"}
        explore = {"exploratory": True, "baseline_signal": False, "predicted_targets": predicted}
    elif is_cap:
        if not predicted:
            # Tighten-only: no target binds to this knob, so the trial
            # would fall back to the noisy new_oracle_targets score.
            return {
                "ok": False,
                "reason": "no_bound_predicted_target",
                "detail": {"knob": name, "from": cur, "to": nxt},
            }
        explore = {"predicted_targets": predicted}
    trial = {
        **explore,
        "knob": name,
        "from": cur,
        "to": nxt,
        "direction": direction,
        "reason": proposal.label or "swarm",
        "finding": {"kind": proposal.label, "source": "swarm", "role": proposal.role},
        "replay": {k: replay.get(k) for k in ("accepted", "reasons", "simulated", "note")},
        "window": window,
        "baseline_score": window_score(baseline_rows),
        "baseline_metrics": [
            {k: r.get(k) for k in (
                "cycle_id", "new_oracle_targets", "new_depth",
                "oracle_pass_delta", "oracle_passes", "score",
                "env_fingerprint",
            ) if k in r}
            for r in baseline_rows
        ],
        "trial_metrics": [],
        "started_cycle": cycle_id,
        "started_index": int(st.get("cycle_index") or 0),
        "applied_to_live_oracle": False,
        "authorized": False,
        "source": "swarm",
        "swarm_fingerprint": proposal.fingerprint,
    }
    after = start_trial(trial, state=st, cycle_id=cycle_id)
    if isinstance(after, dict) and "knobs" in after and not after.get("trial"):
        # Item 104: the host refused (its own reservation check); nothing was applied.
        skip = after.get("trial_skip") if isinstance(after.get("trial_skip"), dict) else {}
        return {"ok": False, "reason": str(skip.get("reason") or "self_heal_refused")}
    return {"ok": True, "reason": "trial_started", "trial": trial, "via": "self_heal"}



def _rule_cycle_rank(rule: Mapping[str, Any]) -> tuple[int, int, int]:
    """Later / adopted entries win when deduping a fingerprint."""
    adopted = 1 if (rule.get("active") and not rule.get("trial")) else 0
    # Prefer an explicit cycle_index when present, else list order is applied by the caller.
    try:
        idx = int(rule.get("cycle_index"))
    except (TypeError, ValueError):
        idx = -1
    try:
        started = str(rule.get("adopted_cycle") or rule.get("started_cycle") or "")
    except Exception:
        started = ""
    return (adopted, idx, 1 if started else 0)


def _dedupe_rules_by_fingerprint(rules: list[Any]) -> list[dict[str, Any]]:
    """One entry per fingerprint; prefer adopted over in-trial, then a later cycle."""
    best: dict[str, tuple[int, dict[str, Any]]] = {}
    order: list[str] = []
    for i, raw in enumerate(list(rules or [])):
        if not isinstance(raw, dict):
            continue
        fp = str(raw.get("fingerprint") or "")
        if not fp:
            continue
        rank = _rule_cycle_rank(raw) + (i,)
        if fp not in best:
            order.append(fp)
            best[fp] = (rank, raw)
            continue
        if rank > best[fp][0]:
            best[fp] = (rank, raw)
    return [best[fp][1] for fp in order]


def _rule_was_on(state: Mapping[str, Any], fingerprint: str, cycle_id: str) -> bool:
    """True if this rule fingerprint was in trial or adopted during ``cycle_id``."""
    fp = str(fingerprint or "")
    cid = str(cycle_id or "")
    if not fp or not cid:
        return False
    # Evidence of a closed window covering this cycle.
    for ev in list(state.get("evidence") or []):
        if not isinstance(ev, dict):
            continue
        if str(ev.get("fingerprint") or "") != fp:
            continue
        if ev.get("event") not in ("adopt", "revert", "trial_voided_confound"):
            continue
        start = str(ev.get("started_cycle") or "")
        end = str(ev.get("cycle_id") or "")
        if start and end and start <= cid <= end:
            return True
        # An adopt stays on after the close until a later revert of the same fp.
        if ev.get("event") == "adopt" and end and cid > end:
            later_revert = False
            for ev2 in list(state.get("evidence") or []):
                if not isinstance(ev2, dict):
                    continue
                if str(ev2.get("fingerprint") or "") != fp:
                    continue
                if ev2.get("event") == "revert" and str(ev2.get("cycle_id") or "") >= end                         and str(ev2.get("cycle_id") or "") < cid:
                    later_revert = True
                    break
            if not later_revert:
                return True
    # Currently adopted (no close evidence yet in some states).
    for r in list(state.get("rules") or []):
        if not isinstance(r, dict):
            continue
        if str(r.get("fingerprint") or "") != fp or not r.get("active"):
            continue
        start = str(r.get("started_cycle") or r.get("adopted_cycle") or "")
        if start and cid >= start and not r.get("trial"):
            return True
        if start and r.get("trial") and cid >= start:
            return True
    return False


def _clean_rule_baseline_rows(
    state: Mapping[str, Any],
    fingerprint: str,
    window: int,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Rows where this rule was off and no other experiment overlapped.

    Returns (rows, None) or (None, reason). Fail-closed if overlap data is unreadable.
    """
    try:
        from hive import host
        st = host.heal_load_state()
        raw = [host.heal_rescore_metric_row(r) for r in list((st or {}).get("metrics") or [])]
    except Exception:
        return None, "not_enough_metrics"
    clean: list[dict[str, Any]] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cycle_id") or "")
        if _rule_was_on(state, fingerprint, cid):
            continue
        try:
            from hive import host as _h
            other = _h.cycle_has_other_experiment(cid)
        except Exception:
            return None, "reservation_unreadable"
        if other is None:
            return None, "reservation_unreadable"
        if other:
            continue
        clean.append(row)
    if len(clean) < int(window):
        return None, "not_enough_metrics"
    return clean[-int(window):], None


def start_rule_trial(proposal: Proposal, *, cycle_id: str, state: dict[str, Any]) -> dict[str, Any]:
    """Equivalent windowed trial for a non-knob action, same fixed metric."""
    if state.get("trial"):
        return {"ok": False, "reason": "swarm_trial_running"}
    held = _reservation_holder("hive_rule")
    if held:
        return {"ok": False, "reason": held}
    fp = str(proposal.fingerprint or "")
    retired = (state.get("retired_rules") or {}).get(fp)
    if retired:
        return {"ok": False, "reason": "rule_retired"}
    cool = (state.get("rule_cooldowns") or {}).get(fp) or {}
    try:
        until = int(cool.get("until_index"))
    except (TypeError, ValueError):
        until = 0
    if until and int(state.get("cycle_index") or 0) < until:
        return {"ok": False, "reason": "rule_cooldown"}
    try:
        from hive import host
        current_knob = host.heal_current_knob
        window_score = host.heal_window_score
        rescore_metric_row = host.heal_rescore_metric_row
        window = int(current_knob("evaluation_window"))
    except Exception:
        window = 6
    rows, why = _clean_rule_baseline_rows(state, fp, window)
    if rows is None:
        return {"ok": False, "reason": why or "not_enough_metrics"}
    if not _rows_have_signal(rows):
        return {"ok": False, "reason": "no_signal_baseline"}
    try:
        from hive import host
        baseline = float(host.heal_window_score(rows))
        env = host.heal_environment_fingerprint()
    except Exception:
        baseline = float(sum(float(r.get("score") or 0) for r in rows))
        env = {}
        try:
            from hive import host as _host
            env = _host.heal_environment_fingerprint()
        except Exception:
            env = {}
    try:
        from hive import host as _h
        if _baseline_is_confounded(rows, heal_state=None, host=_h):
            return {"ok": False, "reason": "confounded_baseline"}
    except Exception:
        current_fp = str((env or {}).get("digest") or "")
        if not current_fp or any(str(r.get("env_fingerprint") or "") != current_fp for r in rows):
            return {"ok": False, "reason": "confounded_baseline"}
    trial = {
        "op": proposal.action.get("op"),
        "action": proposal.action,
        "fingerprint": proposal.fingerprint,
        "role": proposal.role,
        "label": proposal.label,
        "symptom": proposal.symptom,
        "window": window,
        "baseline_score": baseline,
        "baseline_metrics": [
            {k: r.get(k) for k in (
                "cycle_id", "new_oracle_targets", "new_depth",
                "oracle_pass_delta", "oracle_passes", "score",
                "env_fingerprint",
            ) if k in r}
            for r in rows
        ],
        "trial_metrics": [],
        "started_cycle": cycle_id,
        "applied_to_live_oracle": False,
        "authorized": False,
        "source": "swarm",
        "environment_fingerprint": (env or {}).get("digest"),
        "environment": {
            "code": (env or {}).get("code"),
            "tree": (env or {}).get("tree"),
            "knobs": (env or {}).get("knobs"),
        } if env else None,
    }
    # Activate the rule for the trial window (skip/park/ceiling/family/desk).
    rules = list(state.get("rules") or [])
    rules.append({
        "fingerprint": proposal.fingerprint,
        "action": proposal.action,
        "active": True,
        "trial": True,
        "started_cycle": cycle_id,
        "applied_to_live_oracle": False,
    })
    state["rules"] = rules
    state["trial"] = trial
    return {"ok": True, "reason": "trial_started", "trial": trial, "via": "swarm_rule"}


def void_rule_trial_for_confound(
    state: dict[str, Any],
    cycle_id: str,
    *,
    old_fingerprint: str,
    new_fingerprint: str,
    reason: str = "environment_changed",
) -> dict[str, Any]:
    """Void a Hive rule trial whose environment changed mid-window.

    Drops the in-trial rule (neither adopt nor keep). Does not increment
    adopted_count or reverted_count, and writes ``trial_voided_confound``
    rather than adopt/revert, so Bitwork is not taught a positive or
    negative example from a confounded window.
    """
    trial = dict(state.get("trial") or {})
    if not trial:
        return state
    fp = str(trial.get("fingerprint") or "")
    rules = [
        r for r in list(state.get("rules") or [])
        if not (str(r.get("fingerprint") or "") == fp and r.get("trial"))
    ]
    state["rules"] = rules
    ev = append_evidence(state, {
        "event": "trial_voided_confound",
        "cycle_id": cycle_id,
        "fingerprint": fp,
        "action": trial.get("action"),
        "role": trial.get("role"),
        "label": trial.get("label"),
        "symptom": trial.get("symptom"),
        "reason": reason,
        "old_fingerprint": old_fingerprint,
        "new_fingerprint": new_fingerprint,
        "environment": trial.get("environment"),
        "baseline_score": trial.get("baseline_score"),
        "trial_metrics": list(trial.get("trial_metrics") or []),
        "window": trial.get("window"),
        "started_cycle": trial.get("started_cycle"),
        "helped": None,
        "adopted": False,
        "reverted": False,
        "via": "swarm_rule",
    })
    state["last_decision"] = ev
    state["trial"] = None
    return state


def maybe_close_rule_trial(state: dict[str, Any], cycle_id: str) -> dict[str, Any]:
    """Close a non-knob trial once the window is full, using the fixed metric."""
    trial = state.get("trial")
    if not isinstance(trial, dict):
        return state
    try:
        from hive import host
        heal_state = None
        try:
            heal_state = host.heal_load_state()
        except Exception:
            heal_state = None
        changed, old_fp, new_fp = host.heal_trial_fingerprint_mismatch(
            trial, state=heal_state,
        )
        if changed:
            reason = (
                "unrecorded_environment" if old_fp == host.UNRECORDED_FINGERPRINT
                else "environment_changed"
            )
            return void_rule_trial_for_confound(
                state, cycle_id,
                old_fingerprint=old_fp, new_fingerprint=new_fp, reason=reason,
            )
    except Exception:
        pass
    try:
        from hive import host
        current_knob = host.heal_current_knob
        window_score = host.heal_window_score
        rescore_metric_row = host.heal_rescore_metric_row
        collect_metrics = host.heal_collect_metrics
        window = int(trial.get("window") or current_knob("evaluation_window"))
        # Pull the latest metric row (corrected new_depth) from the host.
        try:
            row = collect_metrics(cycle_id)
            row = rescore_metric_row(row)
        except Exception:
            rows = _heal_window_rows(window)
            row = rows[-1] if rows else None
        if row:
            tmetrics = [r for r in list(trial.get("trial_metrics") or [])
                        if str(r.get("cycle_id") or "") != str(cycle_id or "")]
            tmetrics.append(row)
            trial = dict(trial)
            trial["trial_metrics"] = tmetrics
            state["trial"] = trial
        tmetrics = list(trial.get("trial_metrics") or [])
        if len(tmetrics) < window:
            return state
        trial_score = float(window_score([rescore_metric_row(r) for r in tmetrics]))
        baseline_score = float(trial.get("baseline_score") or 0)
    except Exception:
        tmetrics = list(trial.get("trial_metrics") or [])
        window = int(trial.get("window") or 6)
        if len(tmetrics) < window:
            return state
        trial_score = float(sum(float(r.get("score") or 0) for r in tmetrics))
        baseline_score = float(trial.get("baseline_score") or 0)

    helped = trial_score > baseline_score
    fp = str(trial.get("fingerprint") or "")
    decision = "adopt" if helped else "revert"
    # Activate or drop the rule. One live entry per fingerprint.
    if helped:
        kept = None
        others = []
        for r in list(state.get("rules") or []):
            if str(r.get("fingerprint") or "") != fp:
                others.append(r)
                continue
            row = dict(r)
            row["trial"] = False
            row["active"] = True
            row["adopted_cycle"] = cycle_id
            kept = row
        state["rules"] = others + ([kept] if kept else [])
        state["adopted_count"] = int(state.get("adopted_count") or 0) + 1
        # A successful adopt clears a prior cooldown for this fingerprint.
        cools = dict(state.get("rule_cooldowns") or {})
        cools.pop(fp, None)
        state["rule_cooldowns"] = cools
    else:
        state["rules"] = [
            r for r in list(state.get("rules") or [])
            if str(r.get("fingerprint") or "") != fp
        ]
        state["reverted_count"] = int(state.get("reverted_count") or 0) + 1
        cools = dict(state.get("rule_cooldowns") or {})
        prev = dict(cools.get(fp) or {})
        n_reverts = int(prev.get("reverts") or 0) + 1
        idx = int(state.get("cycle_index") or 0)
        cools[fp] = {
            "until_index": idx + RULE_REVERT_COOLDOWN_CYCLES,
            "reverts": n_reverts,
            "last_cycle": cycle_id,
        }
        state["rule_cooldowns"] = cools
        if n_reverts >= RULE_REVERTS_TO_RETIRE:
            retired = dict(state.get("retired_rules") or {})
            retired[fp] = {
                "reverts": n_reverts,
                "retired_cycle": cycle_id,
                "retired_index": idx,
            }
            state["retired_rules"] = retired
    ev = append_evidence(state, {
        "event": decision,
        "cycle_id": cycle_id,
        "fingerprint": fp,
        "action": trial.get("action"),
        "role": trial.get("role"),
        "label": trial.get("label"),
        "symptom": trial.get("symptom"),
        "baseline_score": baseline_score,
        "trial_score": trial_score,
        "window": trial.get("window"),
        "helped": helped,
        "via": "swarm_rule",
    })
    state["last_decision"] = ev
    state["trial"] = None
    return state


def teach_from_event(
    router: Router,
    event: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> dict[str, Any] | None:
    """Append an adopt / revert as a Bitwork teaching example.

    A ``trial_voided_confound`` event is neither a positive nor a
    negative example: the window was not a fair test of the action.
    """
    event_name = str(event.get("event") or "")
    if event_name not in ("adopt", "revert"):
        return None
    action = event.get("action")
    if not isinstance(action, Mapping) and event.get("knob"):
        action = {
            "op": "set_knob",
            "name": event.get("knob"),
            "direction": event.get("direction") or "",
            "value": event.get("to") if event_name == "adopt" else event.get("from"),
        }
    symptom = str(event.get("symptom") or "")
    if not symptom:
        knob = event.get("knob") or (action or {}).get("name")
        symptom = (
            f"self heal {event_name} knob {knob} {event.get('direction') or ''} "
            f"reason {str(event.get('reason') or '').replace('_', ' ')}"
        )
    label = str(event.get("label") or event.get("reason") or event_name)
    record = {
        "id": f"teach:{event_name}:{event.get('id') or event.get('cycle_id')}:{action_fingerprint(action or {})}",
        "cycle_id": str(event.get("cycle_id") or ""),
        "source": "swarm" if event.get("via") == "swarm_rule" else "self_heal",
        "kind": "fix" if event_name == "adopt" else "failure",
        "label": label,
        "symptom": symptom,
        "action": action,
        "outcome": "positive" if event_name == "adopt" else "negative",
        "evidence": {
            "event": event_name,
            "baseline_score": event.get("baseline_score"),
            "trial_score": event.get("trial_score"),
            "helped": event.get("helped"),
        },
    }
    written = FL.append_record(record, path=path)
    if written is None:
        return None
    key = str(written.get("action_key") or action_fingerprint(action or {}))
    router.learn(
        written["symptom"],
        category=label,
        action_key=key,
        positive=(event_name == "adopt"),
        source_id=written["id"],
        proto_key=written["id"],
        cues=label.replace("_", " ").split(),
    )
    return written


def harvest_self_heal_outcomes(
    router: Router,
    state: dict[str, Any],
    *,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Teach Bitwork from self-heal adopt / revert events not yet seen."""
    try:
        from hive import host
        evidence = list(host.heal_load_state().get("evidence") or [])
    except Exception:
        evidence = []
    seen = set(state.get("seen_heal_ids") or [])
    taught: list[dict[str, Any]] = []
    for ev in evidence:
        if not isinstance(ev, Mapping):
            continue
        eid = str(ev.get("id") or "")
        if not eid or eid in seen:
            continue
        # Voided trials are not teaching examples (positive or negative).
        if ev.get("event") not in ("adopt", "revert"):
            continue
        written = teach_from_event(router, ev, path=path)
        seen.add(eid)
        if written is not None:
            taught.append(written)
            # Calibration: the trial's score margin is not a Bitwork
            # margin. Record outcome against the retrieval margin
            # only when we can re-score the symptom; otherwise skip.
            # Tagged source=apply (a live trial, not a shadow).
            symptom = written.get("symptom") or ""
            if symptom:
                hit = router.score_action(symptom, written.get("action_key") or "")
                if hit is not None:
                    record_apply_outcome(
                        router, state,
                        margin=hit.margin,
                        correct=ev.get("event") == "adopt",
                        case_id=f"apply:{eid}",
                        extra={"event": ev.get("event"), "label": ev.get("label") or ev.get("reason")},
                    )
        # A later self-heal resolution can score a pending shadow pick.
        resolve_shadows(router, state, ev)
    state["seen_heal_ids"] = list(seen)[-400:]
    return taught


def _record_first_seen(state: dict[str, Any], findings: list[dict[str, Any]], cycle_id: str, index: int) -> None:
    first = dict(state.get("first_seen") or {})
    for f in findings:
        kind = str(f.get("kind") or "")
        if kind and kind not in first:
            first[kind] = {"cycle_id": cycle_id, "index": index}
    state["first_seen"] = first


def _record_first_adopted(state: dict[str, Any], label: str, cycle_id: str, index: int) -> None:
    if not label:
        return
    adopted = dict(state.get("first_adopted") or {})
    if label not in adopted:
        adopted[label] = {"cycle_id": cycle_id, "index": index}
        state["first_adopted"] = adopted


def time_to_fix(state: dict[str, Any]) -> dict[str, Any]:
    """Cycles from first seeing a failure kind to first adopting a fix for it."""
    first = state.get("first_seen") or {}
    adopted = state.get("first_adopted") or {}
    times: dict[str, int] = {}
    for kind, info in first.items():
        if kind in adopted:
            try:
                times[kind] = int(adopted[kind]["index"]) - int(info["index"])
            except Exception:
                continue
    if not times:
        return {"n": 0, "mean": None, "by_kind": {}}
    mean = int(round(sum(times.values()) / len(times)))
    return {"n": len(times), "mean": mean, "by_kind": times}


def learning_curve_point(
    router: Router,
    state: dict[str, Any],
    *,
    cycle_id: str,
) -> dict[str, Any]:
    records = FL.load_records(path=FL.LIBRARY_LOG)
    cases = FL.held_out_cases(records if records else FL.seed_patterns())
    replay = router.replay_accuracy(cases, hold_out=True)
    adopted = int(state.get("adopted_count") or 0)
    reverted = int(state.get("reverted_count") or 0)
    decided = adopted + reverted
    adopt_rate = int((adopted * 1000) // decided) if decided else 0
    point = {
        "cycle_id": cycle_id,
        "ts": _utc(),
        "library_size": router.library_size(),
        "replay_n": replay["n"],
        "replay_correct": replay["correct"],
        "replay_accuracy_permille": replay["accuracy_permille"],
        "replay_lower_permille": replay["lower_permille"],
        "replay_abstained": replay["abstained"],
        "adopted_count": adopted,
        "reverted_count": reverted,
        "adopt_rate_permille": adopt_rate,
        "abstained_count": int(state.get("abstained_count") or 0),
        "applied_count": int(state.get("applied_count") or 0),
        "time_to_fix": time_to_fix(state),
        "applied_to_live_oracle": False,
    }
    return point


# ---------------------------------------------------------------------------
# Cycle entry, visibility
# ---------------------------------------------------------------------------


CALIBRATION_OUTCOMES_KEEP = 1000
SHADOW_KEEP = 200
REPLAY_ID_KEEP = 4000

HUMAN_FIX_SOURCES = frozenset({
    "human", "human_guide", "human_merged", "merged", "pr",
})


def _empty_calibration() -> dict[str, Any]:
    from hive.bitwork import MARGIN_BUCKETS
    return {
        "buckets": [
            {
                "min_margin": b,
                "n": 0,
                "correct": 0,
                "lower_permille": 0,
                "accuracy_permille": 0,
                "by_source": {
                    "replay": {"n": 0, "correct": 0},
                    "shadow": {"n": 0, "correct": 0},
                    "apply": {"n": 0, "correct": 0},
                },
            }
            for b in MARGIN_BUCKETS
        ],
        "outcomes": [],
    }


def _ensure_calibration(state: dict[str, Any]) -> dict[str, Any]:
    cal = state.get("calibration")
    if not isinstance(cal, dict) or not isinstance(cal.get("buckets"), list):
        cal = _empty_calibration()
        state["calibration"] = cal
    cal.setdefault("outcomes", [])
    cal.setdefault("buckets", _empty_calibration()["buckets"])
    from hive.bitwork import MARGIN_BUCKETS
    have = {int(b.get("min_margin")): b for b in cal["buckets"] if isinstance(b, dict) and "min_margin" in b}
    buckets = []
    for edge in MARGIN_BUCKETS:
        raw = have.get(edge) or {
            "min_margin": edge, "n": 0, "correct": 0,
            "by_source": {
                "replay": {"n": 0, "correct": 0},
                "shadow": {"n": 0, "correct": 0},
                "apply": {"n": 0, "correct": 0},
            },
        }
        raw.setdefault("by_source", {})
        for src in ("replay", "shadow", "apply"):
            raw["by_source"].setdefault(src, {"n": 0, "correct": 0})
        buckets.append(raw)
    cal["buckets"] = buckets
    return cal


def _recompute_bucket_totals(cal: dict[str, Any]) -> None:
    from hive.bitwork import wilson_lower_permille
    for bucket in cal.get("buckets") or []:
        n = 0
        correct = 0
        use_outcome = _outcome_grading_on()
        for src, v in (bucket.get("by_source") or {}).items():
            if not isinstance(v, dict):
                continue
            # Item 110: with HIVE_OUTCOME_GRADING the outcome-graded slice
            # replaces the exact-match shadow slice (kept in state, unread).
            if src == "shadow" and use_outcome:
                continue
            if src == "outcome" and not use_outcome:
                continue
            n += int(v.get("n") or 0)
            correct += int(v.get("correct") or 0)
        bucket["n"] = n
        bucket["correct"] = correct
        bucket["lower_permille"] = wilson_lower_permille(correct, n)
        bucket["accuracy_permille"] = int((correct * 1000) // n) if n else 0


def _outcome_grading_on() -> bool:
    try:
        from hive.outcome_grading import outcome_grading_enabled
        return outcome_grading_enabled()
    except Exception:  # noqa: BLE001
        return False


def grade_outcomes(router: Router, state: dict[str, Any]) -> dict[str, Any] | None:
    """Item 110: grade shadow picks by measured trial outcome (switch on only).

    Appends newly complete units to the outcome ledger (append-only),
    rebuilds the ``outcome`` slice from the whole ledger, and reloads
    the router's bucket totals. The Wilson gate itself is unchanged.
    """
    if not _outcome_grading_on():
        return None
    import hive.outcome_grading as OG
    try:
        from hive import host
        heal_ev = list(host.heal_load_state().get("evidence") or [])
    except Exception:  # noqa: BLE001
        heal_ev = []
    preds = OG.collect_predictions(state)
    trials = OG.collect_trials(heal_ev, list(state.get("evidence") or []))
    res = OG.grade(preds, trials)
    new = OG.append_units(res["units"])
    rows = OG.load_ledger()
    cal = _ensure_calibration(state)
    OG.apply_to_calibration(cal, rows)
    _recompute_bucket_totals(cal)
    apply_calibration_to_router(router, state)
    info = {
        "rule": OG.RULE,
        "predictions": res["n_predictions"],
        "graded": res["n_graded"],
        "correct": res["n_correct"],
        "wrong": res["n_wrong"],
        "abstain": res["n_abstain"],
        "units": len(rows),
        "units_correct": sum(1 for r in rows if r.get("correct")),
        "new_units": len(new),
    }
    state["outcome_grading"] = info
    return info


def _bucket_for(cal: dict[str, Any], margin: int) -> dict[str, Any] | None:
    from hive.bitwork import margin_bucket
    edge = margin_bucket(int(margin))
    for bucket in cal.get("buckets") or []:
        if int(bucket.get("min_margin") or 0) == edge:
            return bucket
    return None


def _add_source_count(cal: dict[str, Any], *, source: str, margin: int, correct: bool, n: int = 1, correct_n: int | None = None) -> None:
    bucket = _bucket_for(cal, margin)
    if bucket is None:
        return
    src = bucket.setdefault("by_source", {}).setdefault(source, {"n": 0, "correct": 0})
    add_n = int(n)
    add_c = int(correct_n) if correct_n is not None else (add_n if correct else 0)
    src["n"] = int(src.get("n") or 0) + add_n
    src["correct"] = int(src.get("correct") or 0) + add_c
    _recompute_bucket_totals(cal)


def _append_outcome(state: dict[str, Any], outcome: Mapping[str, Any]) -> None:
    cal = _ensure_calibration(state)
    rows = list(cal.get("outcomes") or [])
    rows.append(dict(outcome))
    cal["outcomes"] = rows[-CALIBRATION_OUTCOMES_KEEP:]


def apply_calibration_to_router(router: Router, state: dict[str, Any]) -> None:
    """Copy persisted bucket totals onto a freshly trained router."""
    cal = _ensure_calibration(state)
    router.load_buckets(cal.get("buckets") or [])


def calibration_snapshot(router: Router, state: dict[str, Any]) -> dict[str, Any]:
    """Keep provenance in state; totals match the live router."""
    cal = _ensure_calibration(state)
    by_edge = {int(b.get("min_margin")): b for b in cal["buckets"]}
    from hive.bitwork import MARGIN_BUCKETS
    for edge in MARGIN_BUCKETS:
        live = router.buckets[edge]
        raw = by_edge.get(edge)
        if raw is None:
            continue
        # Do not let a stale router shrink append-only shadow/apply
        # counts. Totals are the sum of by_source, which is authoritative.
        _recompute_bucket_totals(cal)
    return cal


def _stable_case_id(text: str, expected: str, index: int) -> str:
    import hashlib
    h = hashlib.sha256(f"{text}\0{expected}".encode("utf-8")).hexdigest()[:16]
    return f"replay:{index}:{h}"


def calibrate_from_replay(
    router: Router,
    state: dict[str, Any],
    cases: Iterable[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Seed (or refresh) the replay slice of each calibration bucket.

    The counts are a deterministic function of the current labeled
    library: leave-one-out top picks, scored correct or incorrect
    against the known action, tagged ``source=replay``. The replay
    slice is replaced each call so it is never double-counted.
    Shadow and apply slices are left alone. The Wilson 95% lower
    bound and the 700 permille accept threshold are not changed.
    Outcomes are not fabricated: a case with no retrieval is skipped.
    """
    cal = _ensure_calibration(state)
    if cases is None:
        records = FL.load_records() or FL.seed_patterns()
        case_list = FL.held_out_cases(records)
    else:
        case_list = list(cases)
    raw = router.leave_one_out_outcomes(case_list)
    # Reset the replay slice only.
    for bucket in cal["buckets"]:
        bucket.setdefault("by_source", {})["replay"] = {"n": 0, "correct": 0}
    cal["outcomes"] = [o for o in (cal.get("outcomes") or []) if o.get("source") != "replay"]
    outcomes: list[dict[str, Any]] = []
    for item in raw:
        margin = int(item["margin"])
        correct = bool(item["correct"])
        case_id = _stable_case_id(str(item.get("text") or ""), str(item.get("expected") or ""), int(item.get("index") or 0))
        _add_source_count(cal, source="replay", margin=margin, correct=correct)
        row = {
            "source": "replay",
            "id": case_id,
            "ts": _utc(),
            "margin": margin,
            "correct": correct,
            "expected": item.get("expected"),
            "predicted": item.get("predicted"),
            "index": item.get("index"),
        }
        outcomes.append(row)
        _append_outcome(state, row)
    apply_calibration_to_router(router, state)
    state["calibration"] = cal
    state["replay_calibrated"] = {
        "n": len(outcomes),
        "correct": sum(1 for o in outcomes if o["correct"]),
        "source": "replay",
        "updated_at": _utc(),
    }
    return {"n": len(outcomes), "correct": state["replay_calibrated"]["correct"], "outcomes": outcomes, "source": "replay"}


def record_apply_outcome(
    router: Router,
    state: dict[str, Any],
    *,
    margin: int,
    correct: bool,
    case_id: str,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Append-only live (apply) calibration from an adopted or reverted trial."""
    cal = _ensure_calibration(state)
    router.record_outcome(margin, correct)
    _add_source_count(cal, source="apply", margin=int(margin), correct=bool(correct))
    row = {
        "source": "apply",
        "id": case_id,
        "ts": _utc(),
        "margin": int(margin),
        "correct": bool(correct),
    }
    if extra:
        row.update(dict(extra))
    _append_outcome(state, row)
    # Router was incremented; keep by_source totals in sync (already
    # done) and do not reload from state (that would double-count).
    state["calibration"] = cal


def record_shadow(
    state: dict[str, Any],
    vote_result: "VoteResult",
    *,
    cycle_id: str,
) -> dict[str, Any] | None:
    """When the Wilson gate abstains, remember the top pick for later scoring."""
    winner = vote_result.winner
    if winner is None:
        return None
    shadow = {
        "id": _event_id(),
        "ts": _utc(),
        "cycle_id": cycle_id,
        "label": winner.label,
        "symptom": winner.symptom,
        "action": winner.action,
        "fingerprint": winner.fingerprint,
        "margin": int(vote_result.margin),
        "source": "shadow",
        "resolved": False,
        "matched": None,
        "correct": None,
        "resolved_by": None,
        "resolved_source": None,
    }
    shadows = list(state.get("shadows") or [])
    shadows.append(shadow)
    state["shadows"] = _compact_shadows(shadows)
    return shadow


def _compact_shadows(shadows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    open_rows = [s for s in shadows if not s.get("resolved")]
    closed = [s for s in shadows if s.get("resolved")][-100:]
    kept = open_rows + closed
    if len(kept) > SHADOW_KEEP:
        # Prefer keeping unresolved, then the newest resolved.
        kept = open_rows[:SHADOW_KEEP] + closed[-(max(SHADOW_KEEP - len(open_rows), 0)):]
    return kept[-SHADOW_KEEP:]


def _norm_label(value: Any) -> str:
    return " ".join(str(value or "").replace("-", "_").replace("_", " ").split()).strip().lower()


def _family_fingerprint(action: Mapping[str, Any] | None, fingerprint: str | None = None) -> str:
    """Compare actions by closed-op family, ignoring a stepped ``value``.

    ``set_knob park_cycles up`` is the same decision whether the
    concrete stepped value was 8 or 10; that number depends on the
    current knob at the moment of validation, not on the intent.
    """
    if isinstance(action, Mapping) and action:
        op = str(action.get("op") or "")
        if op == "set_knob":
            parts = [op]
            name = action.get("name")
            direction = action.get("direction")
            if name:
                parts.append(f"name={name}")
            if direction:
                parts.append(f"direction={direction}")
            return ":".join(parts)
        return action_fingerprint(action)
    if fingerprint:
        parts = [p for p in str(fingerprint).split(":") if not p.startswith("value=")]
        return ":".join(parts)
    return ""


def _event_action_fingerprint(event: Mapping[str, Any]) -> str | None:
    action = event.get("action")
    if isinstance(action, Mapping) and action:
        return action_fingerprint(action)
    knob = event.get("knob") or (action or {}).get("name") if isinstance(action, Mapping) else event.get("knob")
    if knob:
        direction = event.get("direction") or ""
        built: dict[str, Any] = {"op": "set_knob", "name": knob}
        if direction:
            built["direction"] = direction
        return action_fingerprint(built)
    fp = event.get("fingerprint") or event.get("swarm_fingerprint")
    return str(fp) if fp else None


def _event_failure_class(event: Mapping[str, Any]) -> str:
    for key in ("label", "reason", "kind", "finding_kind"):
        v = event.get(key)
        if v:
            return _norm_label(v)
        if key == "finding" and isinstance(event.get("finding"), Mapping):
            k = event["finding"].get("kind")
            if k:
                return _norm_label(k)
    return ""


def resolve_shadows(
    router: Router,
    state: dict[str, Any],
    event: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Score pending shadow picks against a later labeled resolution.

    A self-heal adopt, a self-heal revert, or a human-merged positive
    fix can resolve shadows of the same failure class:

    * adopt / human-merged positive: the resolving action is the
      labeled correct fix; the shadow is correct iff its fingerprint
      matches.
    * revert: the resolving action is labeled incorrect; if the
      shadow picked that same action, it is scored incorrect. If it
      picked something else, we have no label for the shadow and
      leave it unresolved.

    Outcomes are tagged ``source=shadow``. Nothing is fabricated.
    """
    event_name = str(event.get("event") or event.get("outcome") or "")
    source = str(event.get("source") or "")
    is_adopt = event_name in ("adopt", "positive") or (
        event.get("outcome") == "positive" and source in HUMAN_FIX_SOURCES
    )
    is_revert = event_name in ("revert", "negative")
    is_human = source in HUMAN_FIX_SOURCES and event.get("outcome") == "positive"
    if not (is_adopt or is_revert or is_human):
        return []
    failure = _event_failure_class(event)
    if not failure:
        return []
    action_fp = _family_fingerprint(event.get("action") if isinstance(event.get("action"), Mapping) else None,
                                    _event_action_fingerprint(event))
    if not action_fp:
        return []
    resolved: list[dict[str, Any]] = []
    seen_ids = set(state.get("seen_shadow_ids") or [])
    for shadow in list(state.get("shadows") or []):
        if shadow.get("resolved"):
            continue
        if _norm_label(shadow.get("label")) != failure:
            continue
        sid = str(shadow.get("id") or "")
        if sid and sid in seen_ids:
            continue
        shadow_fp = _family_fingerprint(
            shadow.get("action") if isinstance(shadow.get("action"), Mapping) else None,
            str(shadow.get("fingerprint") or "") or None,
        )
        matched = bool(shadow_fp) and shadow_fp == action_fp
        if is_revert and not is_adopt:
            if not matched:
                # No label for a different pick.
                continue
            correct = False
        else:
            correct = matched
        margin = int(shadow.get("margin") or 0)
        if not _outcome_grading_on():  # item 110: match grading no longer feeds the router
            router.record_outcome(margin, correct)
        cal = _ensure_calibration(state)
        _add_source_count(cal, source="shadow", margin=margin, correct=correct)
        shadow["resolved"] = True
        shadow["matched"] = matched
        shadow["correct"] = correct
        shadow["resolved_by"] = event.get("id") or event.get("cycle_id")
        shadow["resolved_source"] = "human" if is_human else ("self_heal" if not event.get("via") else str(event.get("via")))
        shadow["resolved_at"] = _utc()
        _append_outcome(state, {
            "source": "shadow",
            "id": sid or _event_id(),
            "ts": _utc(),
            "margin": margin,
            "correct": correct,
            "matched": matched,
            "shadow_fingerprint": shadow.get("fingerprint"),
            "resolved_fingerprint": action_fp,
            "label": shadow.get("label"),
            "cycle_id": shadow.get("cycle_id"),
        })
        if sid:
            seen_ids.add(sid)
        resolved.append(shadow)
    state["seen_shadow_ids"] = list(seen_ids)[-REPLAY_ID_KEEP:]
    state["shadows"] = _compact_shadows(list(state.get("shadows") or []))
    return resolved


def _remember_cycle(state: dict[str, Any], cycle_id: str) -> dict[str, Any]:
    cycles = list(state.get("cycles") or [])
    if cycle_id and cycle_id not in cycles:
        cycles.append(cycle_id)
        state["cycle_index"] = int(state.get("cycle_index") or 0) + 1
    state["cycles"] = cycles[-200:]
    return state


def _build_router() -> Router:
    FL.ensure_seeded()
    return FL.train_router()


def _current_env_digest() -> str:
    """Current code/tree environment digest, or empty if unavailable."""
    try:
        from hive import host
        env = host.heal_environment_fingerprint()
        return str((env or {}).get("digest") or "")
    except Exception:
        return ""


def _window_is_confounded() -> bool:
    """True unless a full baseline window sits on the current code/tree.

    A short window (fewer rows than evaluation_window, default 6) is
    not a clean window. Fail closed on host errors so a pending apply
    is never resolved without a proven clean baseline.
    """
    try:
        from hive import host
        window = int(host.heal_current_knob("evaluation_window") or 6)
    except Exception:
        window = 6
    window = max(int(window or 6), 1)
    rows = _heal_window_rows(window)
    if len(rows) < window:
        return True
    try:
        from hive import host
        try:
            heal_state = host.heal_load_state()
        except Exception:
            heal_state = None
        return _baseline_is_confounded(rows, heal_state=heal_state, host=host)
    except Exception:
        return True


def _pending_summary(pending: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(pending, Mapping):
        return None
    return {
        "fingerprint": pending.get("fingerprint") or "",
        "action": dict(pending.get("action") or {}) if isinstance(pending.get("action"), Mapping) else pending.get("action"),
        "role": pending.get("role") or "",
        "label": pending.get("label") or "",
        "symptom": pending.get("symptom") or "",
        "card_id": pending.get("card_id") or "",
        "method": pending.get("method") or "",
        "deferred_under": pending.get("deferred_under") or "",
        "first_deferred_cycle": pending.get("first_deferred_cycle") or "",
        "last_deferred_cycle": pending.get("last_deferred_cycle") or "",
        "deferred_count": int(pending.get("deferred_count") or 0),
        "wilson_gate": int(pending.get("wilson_gate") or WILSON_ACCEPT_PERMILLE),
        "linked_trial": dict(pending.get("linked_trial") or {}) or None,
        **({k: pending.get(k) for k in (
            "last_deferred_under", "deferred_under_changes", "deferred_reasons", "same_digest_cap_count",
        ) if k in pending}),
    }


# Item 120: pending-apply deferral cap (treatment only).
# Trace (2026-11-20): the park_cycles->13 pending looked "deferred 8x under unchanged state" only
# because ``deferred_under`` is written once at the first deferral and never updated; in that
# episode the environment digest changed 4 times (PR merges + a trial knob), every one a real
# confound while the 7-row window rolled over. Once the window was clean it was deferred for
# ``no_signal_baseline`` (all-zero rows; park_cycles is not a cap knob, so the exploratory
# exception never applies), then dropped by a clean-window abstain and re-created by the next
# accepted vote. Confound and reservation waits end by themselves (the window rolls over, the
# trial closes, item 114 fair turns). A no-signal wait under an unchanged environment does not:
# nothing can change until the colony itself produces signal. So:
#  * every deferral records the CURRENT digest (``last_deferred_under``), the number of digest
#    changes and a per-reason count (bookkeeping fix; ``deferred_under`` keeps its old meaning);
#  * after PENDING_DEFER_CAP ``no_signal_baseline`` deferrals of one action under one unchanged
#    digest (counted across drop / re-create, in ``pending_defer_ledger``) the action moves to the
#    shadow lane (graded like any shadow, never applied), logged as ``pending_apply_shadowed``;
#    while that digest holds, the same action is not re-pended (``apply_deferred`` + ``capped``).
# Nothing is ever adopted here; the Wilson 700 permille gate and every other gate are unchanged.
# Switch HIVE_PENDING_DEFER_CAP = on (default) | off; always off when COLONY_ARM=control.
PENDING_DEFER_CAP = 3
PENDING_CAP_REASONS = ("no_signal_baseline",)
PENDING_LEDGER_KEEP = 50


def _pending_defer_cap_enabled() -> bool:
    import os
    if (os.environ.get("COLONY_ARM") or "treatment").strip().lower() == "control":
        return False
    return (os.environ.get("HIVE_PENDING_DEFER_CAP") or "on").strip().lower() != "off"


def _note_deferral(pending: dict[str, Any], env_fp: str, reason: str) -> None:
    """Item 120: keep the deferral record current (the digest the deferral really happened under)."""
    last = str(pending.get("last_deferred_under") or pending.get("deferred_under") or "")
    if env_fp and last and env_fp != last:
        pending["deferred_under_changes"] = int(pending.get("deferred_under_changes") or 0) + 1
    if env_fp:
        pending["last_deferred_under"] = env_fp
    if reason:
        counts = dict(pending.get("deferred_reasons") or {})
        counts[reason] = int(counts.get(reason) or 0) + 1
        pending["deferred_reasons"] = counts


def _defer_key(fingerprint: str, env_fp: str) -> str:
    return f"{fingerprint}@{env_fp}"


def _pending_is_capped(state: Mapping[str, Any], fingerprint: str, env_fp: str) -> bool:
    capped = state.get("pending_capped") if isinstance(state.get("pending_capped"), Mapping) else None
    return bool(
        capped and env_fp
        and str(capped.get("fingerprint") or "") == str(fingerprint or "")
        and str(capped.get("env_digest") or "") == env_fp
    )


def _maybe_shadow_capped_pending(
    state: dict[str, Any],
    cycle_id: str,
    reason: str,
    env_fp: str,
) -> dict[str, Any]:
    """Item 120: count a cap-eligible deferral; at the cap move the pending action to the shadow lane."""
    pending = state.get("pending_apply") if isinstance(state.get("pending_apply"), dict) else None
    if not pending or reason not in PENDING_CAP_REASONS or not env_fp:
        return state
    fp = str(pending.get("fingerprint") or "")
    ledger = dict(state.get("pending_defer_ledger") or {})
    key = _defer_key(fp, env_fp)
    ledger[key] = int(ledger.get(key) or 0) + 1
    if len(ledger) > PENDING_LEDGER_KEEP:
        ledger = dict(list(ledger.items())[-PENDING_LEDGER_KEEP:])
    state["pending_defer_ledger"] = ledger
    n = ledger[key]
    pending["same_digest_cap_count"] = n
    if n < PENDING_DEFER_CAP:
        return state
    vote = pending.get("vote") if isinstance(pending.get("vote"), Mapping) else {}
    shadow = {
        "id": _event_id(),
        "ts": _utc(),
        "cycle_id": cycle_id,
        "label": pending.get("label"),
        "symptom": pending.get("symptom"),
        "action": pending.get("action"),
        "fingerprint": fp,
        "margin": int((vote or {}).get("margin") or 0),
        "source": "shadow",
        "via": "pending_defer_cap",
        "resolved": False,
        "matched": None,
        "correct": None,
        "resolved_by": None,
        "resolved_source": None,
    }
    shadows = list(state.get("shadows") or [])
    shadows.append(shadow)
    state["shadows"] = _compact_shadows(shadows)
    append_evidence(state, {
        "event": "pending_apply_shadowed",
        "cycle_id": cycle_id,
        "reason": "defer_cap",
        "cap_reason": reason,
        "cap": PENDING_DEFER_CAP,
        "same_digest_deferrals": n,
        "env_digest": env_fp,
        "shadow_id": shadow["id"],
        "pending_fingerprint": fp,
        "pending_action": pending.get("action"),
        "pending_label": pending.get("label"),
        "pending_deferred_count": int(pending.get("deferred_count") or 0),
        "pending_deferred_under": pending.get("deferred_under") or "",
        "pending_last_deferred_under": pending.get("last_deferred_under") or "",
        "pending_deferred_reasons": dict(pending.get("deferred_reasons") or {}),
        "pending_first_deferred_cycle": pending.get("first_deferred_cycle") or "",
        "wilson_gate": WILSON_ACCEPT_PERMILLE,
        "applied": False,
    })
    state["pending_capped"] = {"fingerprint": fp, "env_digest": env_fp, "cycle_id": cycle_id,
                               "shadow_id": shadow["id"], "deferrals": n}
    state["pending_apply"] = None
    return state


def _remember_pending_apply(
    state: dict[str, Any],
    winner: "Proposal",
    vote_result: "VoteResult",
    cycle_id: str,
    *,
    reason: str = "",
    env_fp: str | None = None,
) -> dict[str, Any]:
    """Keep a gate-passing decision that could not apply because of a confound.

    The first such decision is the one that stays pending. Later
    confounded cycles increment deferred_count; a different winner
    during the wait does not replace it. The Wilson gate is recorded,
    never changed.
    """
    prev = state.get("pending_apply") if isinstance(state.get("pending_apply"), dict) else None
    env_fp = _current_env_digest() if env_fp is None else env_fp
    audit = vote_audit_fields(vote_result)
    note = _pending_defer_cap_enabled()
    if prev and str(prev.get("fingerprint") or "") == str(winner.fingerprint or ""):
        prev["deferred_count"] = int(prev.get("deferred_count") or 0) + 1
        prev["last_deferred_cycle"] = cycle_id
        prev["last_vote"] = audit
        if note:
            _note_deferral(prev, env_fp, reason)
        state["pending_apply"] = prev
        return state
    if prev:
        # Still waiting on a clean window: keep the original decision.
        prev["deferred_count"] = int(prev.get("deferred_count") or 0) + 1
        prev["last_deferred_cycle"] = cycle_id
        if note:
            _note_deferral(prev, env_fp, reason)
        state["pending_apply"] = prev
        return state
    state["pending_apply"] = {
        "fingerprint": winner.fingerprint,
        "action": dict(winner.action or {}),
        "role": winner.role,
        "label": winner.label,
        "symptom": winner.symptom,
        "card_id": getattr(winner, "card_id", "") or "",
        "method": getattr(winner, "method", "") or "",
        "deferred_under": env_fp,
        "first_deferred_cycle": cycle_id,
        "last_deferred_cycle": cycle_id,
        "deferred_count": 1,
        "vote": audit,
        "wilson_gate": WILSON_ACCEPT_PERMILLE,
    }
    if note:
        _note_deferral(state["pending_apply"], env_fp, reason)
    return state


def _drop_pending_apply(
    state: dict[str, Any],
    cycle_id: str,
    *,
    reason: str,
    vote_result: "VoteResult | None" = None,
) -> dict[str, Any]:
    pending = state.get("pending_apply") if isinstance(state.get("pending_apply"), dict) else None
    if not pending:
        return state
    ev: dict[str, Any] = {
        "event": "pending_apply_dropped",
        "cycle_id": cycle_id,
        "reason": reason,
        "pending_fingerprint": pending.get("fingerprint"),
        "pending_action": pending.get("action"),
        "pending_label": pending.get("label"),
        "pending_deferred_count": int(pending.get("deferred_count") or 0),
        "pending_deferred_under": pending.get("deferred_under") or "",
        "pending_first_deferred_cycle": pending.get("first_deferred_cycle") or "",
        "wilson_gate": WILSON_ACCEPT_PERMILLE,
    }
    if vote_result is not None:
        ev.update(vote_audit_fields(vote_result))
    append_evidence(state, ev)
    state["pending_apply"] = None
    return state


def _maybe_drop_pending_on_clean_recheck(
    state: dict[str, Any],
    cycle_id: str,
    vote_result: "VoteResult | None",
) -> dict[str, Any]:
    """On a clean 6-cycle window, drop a pending apply the fresh vote does not still pass.

    If the window is still confounded, the original decision stays
    pending. The Wilson 700‰ gate is whatever ``vote()`` already
    applied; this does not re-score or lower it.
    """
    pending = state.get("pending_apply") if isinstance(state.get("pending_apply"), dict) else None
    if not pending:
        return state
    if pending.get("linked_trial"):
        # A self-heal trial is already testing this exact change.
        return state
    if _window_is_confounded():
        return state
    winner = None if vote_result is None else vote_result.winner
    same = (
        vote_result is not None
        and not vote_result.abstained
        and winner is not None
        and str(winner.fingerprint or "") == str(pending.get("fingerprint") or "")
    )
    if same:
        return state
    reason = "vote_failed_gate" if (
        vote_result is None or vote_result.abstained or winner is None
    ) else "vote_changed"
    return _drop_pending_apply(state, cycle_id, reason=reason, vote_result=vote_result)


_TRIAL_CLOSE_EVENTS = ("adopt", "revert", "trial_inconclusive", "trial_voided_confound")


def _num_equal(a: Any, b: Any) -> bool:
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return a == b


def _trial_matches_pending(trial: Mapping[str, Any] | None, pending: Mapping[str, Any] | None) -> bool:
    """Same knob and same target value (item 57)."""
    if not isinstance(trial, Mapping) or not isinstance(pending, Mapping):
        return False
    action = pending.get("action") if isinstance(pending.get("action"), Mapping) else {}
    if str(action.get("op") or "") != "set_knob":
        return False
    name = str(action.get("name") or "")
    if not name or str(trial.get("knob") or "") != name:
        return False
    if "value" in action:
        return _num_equal(trial.get("to"), action.get("value"))
    # Direction-only action: the value Hive would have applied from the
    # same starting point.
    direction = str(action.get("direction") or "")
    if not direction or str(trial.get("direction") or "") != direction:
        return False
    try:
        from hive import host
        expected = host.heal_stepped_value(name, direction, current=trial.get("from"))
    except Exception:
        return False
    return expected is not None and _num_equal(trial.get("to"), expected)


def _find_close_event(evidence: list[Any], link: Mapping[str, Any]) -> dict[str, Any] | None:
    """The self-heal close event for the linked trial, if it has closed."""
    tid = str(link.get("trial_evidence_id") or "")
    knob = str(link.get("knob") or "")
    started = str(link.get("started_cycle") or "")
    for ev in reversed(list(evidence or [])):
        if not isinstance(ev, Mapping):
            continue
        if str(ev.get("event") or "") not in _TRIAL_CLOSE_EVENTS:
            continue
        if tid and str(ev.get("trial_evidence_id") or "") == tid:
            return dict(ev)
        if (
            knob and started
            and str(ev.get("knob") or "") == knob
            and str(ev.get("started_cycle") or "") == started
        ):
            return dict(ev)
    return None


def sync_pending_with_heal_trial(state: dict[str, Any], cycle_id: str) -> dict[str, Any]:
    """Link ``pending_apply`` to a matching self-heal trial; resolve on close.

    * open trial with the same knob and value → attach it (one event)
    * linked trial adopted or reverted → one outcome credits both: Hive
      drops the pending apply and records whether its vote was right
      (Bitwork itself already learns from that same heal event through
      ``harvest_self_heal_outcomes``; nothing is taught twice)
    * linked trial voided or inconclusive → unlink; the pending apply
      goes back to waiting (item 56)

    Does not apply anything and does not touch the Wilson gate.
    """
    out: dict[str, Any] = {"linked": None, "resolved": None}
    pending = state.get("pending_apply") if isinstance(state.get("pending_apply"), dict) else None
    if not pending:
        return out
    try:
        from hive import host
        heal = host.heal_load_state() or {}
    except Exception:
        heal = {}
    trial = heal.get("trial") if isinstance(heal.get("trial"), Mapping) else None
    link = pending.get("linked_trial") if isinstance(pending.get("linked_trial"), Mapping) else None

    if link:
        if trial and str(trial.get("evidence_id") or "") == str(link.get("trial_evidence_id") or ""):
            out["linked"] = dict(link)
            return out
        close = _find_close_event(list(heal.get("evidence") or []), link)
        if close is None:
            # Trial vanished without a recognisable close: back to waiting.
            pending.pop("linked_trial", None)
            state["pending_apply"] = pending
            append_evidence(state, {
                "event": "pending_unlinked",
                "cycle_id": cycle_id,
                "reason": "trial_close_not_found",
                "pending_fingerprint": pending.get("fingerprint"),
                "trial_evidence_id": link.get("trial_evidence_id"),
                "wilson_gate": WILSON_ACCEPT_PERMILLE,
            })
            return out
        outcome = str(close.get("event") or "")
        vote = pending.get("last_vote") or pending.get("vote") or {}
        if outcome in ("adopt", "revert"):
            resolved = {
                "outcome": outcome,
                "heal_event_id": close.get("id"),
                "trial_evidence_id": link.get("trial_evidence_id"),
                "knob": link.get("knob"),
                "to": link.get("to"),
                "fingerprint": pending.get("fingerprint"),
                "label": pending.get("label"),
                "card_id": pending.get("card_id") or "",
                "deferred_count": int(pending.get("deferred_count") or 0),
                "vote_lower_permille": (vote or {}).get("lower_permille"),
                "vote_margin": (vote or {}).get("margin"),
                "hive_vote_correct": outcome == "adopt",
                "sources": ["self_heal", "hive_vote"],
            }
            append_evidence(state, {
                "event": "pending_resolved_by_trial",
                "cycle_id": cycle_id,
                **resolved,
                "wilson_gate": WILSON_ACCEPT_PERMILLE,
            })
            state["pending_apply"] = None
            out["resolved"] = resolved
            return out
        pending.pop("linked_trial", None)
        state["pending_apply"] = pending
        append_evidence(state, {
            "event": "pending_unlinked",
            "cycle_id": cycle_id,
            "reason": outcome or "closed",
            "pending_fingerprint": pending.get("fingerprint"),
            "heal_event_id": close.get("id"),
            "trial_evidence_id": link.get("trial_evidence_id"),
            "wilson_gate": WILSON_ACCEPT_PERMILLE,
        })
        return out

    if trial and _trial_matches_pending(trial, pending):
        new_link = {
            "trial_evidence_id": trial.get("evidence_id"),
            "knob": trial.get("knob"),
            "from": trial.get("from"),
            "to": trial.get("to"),
            "started_cycle": trial.get("started_cycle"),
            "linked_cycle": cycle_id,
        }
        pending["linked_trial"] = new_link
        state["pending_apply"] = pending
        append_evidence(state, {
            "event": "pending_linked_to_trial",
            "cycle_id": cycle_id,
            "pending_fingerprint": pending.get("fingerprint"),
            "deferred_count": int(pending.get("deferred_count") or 0),
            "trial_evidence_id": new_link["trial_evidence_id"],
            "knob": new_link["knob"],
            "from": new_link["from"],
            "to": new_link["to"],
            "started_cycle": new_link["started_cycle"],
            "wilson_gate": WILSON_ACCEPT_PERMILLE,
        })
        out["linked"] = dict(new_link)
    return out


def run_cycle(cycle_id: str = "") -> dict[str, Any]:
    """One swarm cycle: mine, propose, vote, maybe start or close a trial."""
    try:
        from pathlib import Path as _P
        _t = _P(__file__).resolve().parent.parent / "TRANSLATOR.md"
        if _t.exists():
            _t.read_text(encoding="utf-8")
    except Exception:
        pass
    # Habit (item 115: host prior, off on control / when unbound).
    _priors("cycle_habit", default=None)
    st = load_state()
    st = _remember_cycle(st, cycle_id)
    if not st.get("seeded"):
        FL.ensure_seeded()
        st["seeded"] = True

    # Close a non-knob trial first, so a free slot can be used this cycle.
    if st.get("trial"):
        st = maybe_close_rule_trial(st, cycle_id)

    mined = FL.mine_all(cycle_id=cycle_id)
    router = _build_router()
    # Restore persisted shadow/apply counts, then refresh the replay
    # slice from current labeled leave-one-out results (idempotent).
    apply_calibration_to_router(router, st)
    calibrate_from_replay(router, st)
    taught = harvest_self_heal_outcomes(router, st)
    # Item 57: link Hive's pending apply to a matching self-heal trial,
    # or resolve it from that trial's close.
    link_info = sync_pending_with_heal_trial(st, cycle_id)
    # Human-merged (or other host-provided) positive library records
    # can also resolve a pending shadow of the same failure class.
    for rec in FL.load_records():
        if str(rec.get("source") or "") in HUMAN_FIX_SOURCES and rec.get("outcome") == "positive":
            resolve_shadows(router, st, rec)
    try:  # item 110: outcome grading (HIVE_OUTCOME_GRADING; never on control)
        grade_outcomes(router, st)
    except Exception:  # noqa: BLE001
        pass

    findings = observe(cycle_id)
    _record_first_seen(st, findings, cycle_id, int(st.get("cycle_index") or 0))

    started = None
    vote_result = None
    proposals: list[Proposal] = []
    applied_this_cycle = 0

    if findings and not st.get("trial") and applied_this_cycle < MAX_ACTIONS_PER_CYCLE:
        proposals = swarm_propose(findings, router)
        st["proposals_count"] = int(st.get("proposals_count") or 0) + len(proposals)
        retired_dropped = drop_retired_proposals(st, proposals)
        vote_result = vote(proposals, router)
        if vote_result.abstained or vote_result.winner is None:
            st["abstained_count"] = int(st.get("abstained_count") or 0) + 1
            shadow = record_shadow(st, vote_result, cycle_id=cycle_id)
            append_evidence(st, {
                **vote_audit_fields(vote_result),
                "event": "abstain",
                "cycle_id": cycle_id,
                "reason": vote_result.reason,
                "shadow_id": None if shadow is None else shadow.get("id"),
                "source": "shadow" if shadow is not None else None,
                **({"retired_dropped": retired_dropped} if retired_dropped else {}),
            })
            # Item 56: on a clean window, a fresh vote that fails the
            # (unchanged) Wilson gate drops the pending decision. A
            # still-confounded window keeps it.
            st = _maybe_drop_pending_on_clean_recheck(st, cycle_id, vote_result)
        else:
            winner = vote_result.winner
            linked = st.get("pending_apply") if isinstance(st.get("pending_apply"), dict) else None
            if (
                linked
                and linked.get("linked_trial")
                and str(linked.get("fingerprint") or "") == str(winner.fingerprint or "")
            ):
                # Item 57: the same change is already live in a self-heal
                # trial. Do not apply it a second time.
                started = {"ok": False, "reason": "linked_to_self_heal_trial"}
            elif winner.action.get("op") == "set_knob":
                started = start_knob_trial(winner, cycle_id=cycle_id, state=st)
            else:
                started = start_rule_trial(winner, cycle_id=cycle_id, state=st)
            if started.get("ok"):
                pending = st.get("pending_apply") if isinstance(st.get("pending_apply"), dict) else None
                same = (
                    pending is not None
                    and str(pending.get("fingerprint") or "") == str(winner.fingerprint or "")
                )
                deferred_count = int((pending or {}).get("deferred_count") or 0) if same else 0
                if pending and not same:
                    st = _drop_pending_apply(
                        st, cycle_id, reason="vote_changed", vote_result=vote_result,
                    )
                else:
                    st["pending_apply"] = None
                started = dict(started)
                started["deferred_count"] = deferred_count
                st["applied_count"] = int(st.get("applied_count") or 0) + 1
                applied_this_cycle += 1
                append_evidence(st, {
                    **vote_audit_fields(vote_result),
                    "event": "trial_start",
                    "cycle_id": cycle_id,
                    "via": started.get("via"),
                    "fingerprint": winner.fingerprint,
                    "action": winner.action,
                    "role": winner.role,
                    "label": winner.label,
                    "symptom": winner.symptom,
                    "deferred_count": deferred_count,
                    "pending_resolved": bool(deferred_count),
                })
            else:
                reason = str(started.get("reason") or "")
                deferred_count = 0
                if reason == RETIRE_REASON:
                    retire_action(st, winner, cycle_id, detail=started.get("detail"))
                    pending = st.get("pending_apply") if isinstance(st.get("pending_apply"), dict) else None
                    if pending and str(pending.get("fingerprint") or "") == str(winner.fingerprint or ""):
                        st = _drop_pending_apply(st, cycle_id, reason="action_retired", vote_result=vote_result)
                capped_now = False
                shadowed_now = False
                if reason in ("confounded_baseline", "no_signal_baseline") or (
                    reason in RESERVATION_DEFER_REASONS and _pending_on_reservation()
                ):
                    cap_on = _pending_defer_cap_enabled()
                    env_now = _current_env_digest() if cap_on else ""
                    if cap_on:
                        capped = st.get("pending_capped") if isinstance(st.get("pending_capped"), dict) else None
                        if capped and env_now and str(capped.get("env_digest") or "") != env_now:
                            st["pending_capped"] = None   # environment changed: the action may wait again
                    pend0 = st.get("pending_apply") if isinstance(st.get("pending_apply"), dict) else None
                    if cap_on and not pend0 and _pending_is_capped(st, winner.fingerprint, env_now):
                        # Item 120: already moved to the shadow lane under this exact environment.
                        capped_now = True
                    else:
                        st = _remember_pending_apply(st, winner, vote_result, cycle_id,
                                                     reason=reason, env_fp=env_now if cap_on else None)
                        if cap_on:
                            had = st.get("pending_apply")
                            st = _maybe_shadow_capped_pending(st, cycle_id, reason, env_now)
                            shadowed_now = bool(had) and st.get("pending_apply") is None
                    pending = st.get("pending_apply") if isinstance(st.get("pending_apply"), dict) else None
                    deferred_count = int((pending or {}).get("deferred_count") or 0)
                append_evidence(st, {
                    **vote_audit_fields(vote_result),
                    "event": "apply_deferred",
                    "cycle_id": cycle_id,
                    "reason": reason,
                    "vote_reason": vote_result.reason,
                    "fingerprint": winner.fingerprint,
                    "action": winner.action,
                    "deferred_count": deferred_count,
                    **({"detail": started.get("detail")} if started.get("detail") else {}),
                    **({"retired_dropped": retired_dropped} if retired_dropped else {}),
                    "pending_fingerprint": (st.get("pending_apply") or {}).get("fingerprint")
                    if isinstance(st.get("pending_apply"), dict) else None,
                    **({"capped": True} if capped_now else {}),
                    **({"shadowed_by_cap": True} if shadowed_now else {}),
                })

    # If a rule trial just closed as adopt, record first-adopted.
    last = st.get("last_decision")
    # Only adopt / revert teach Bitwork. A void is neither.
    if (
        isinstance(last, dict)
        and last.get("event") in ("adopt", "revert")
        and last.get("cycle_id") == cycle_id
    ):
        if last.get("event") == "adopt":
            _record_first_adopted(st, str(last.get("label") or ""), cycle_id, int(st.get("cycle_index") or 0))
        # Teach from our own adopt/revert (self-heal harvest covers heal events).
        teach_from_event(router, last)
        if last.get("via") == "swarm_rule":
            hit = router.score_action(str(last.get("symptom") or ""), str(last.get("fingerprint") or ""))
            if hit is not None:
                record_apply_outcome(
                    router, st,
                    margin=hit.margin,
                    correct=last.get("event") == "adopt",
                    case_id=f"apply:swarm:{last.get('id') or last.get('cycle_id')}",
                    extra={"event": last.get("event"), "via": "swarm_rule"},
                )
        resolve_shadows(router, st, last)

    point = learning_curve_point(router, st, cycle_id=cycle_id)
    curve = list(st.get("curve") or [])
    curve.append(point)
    st["curve"] = curve[-CURVE_KEEP:]
    st["library_size"] = point["library_size"]
    st["last_replay"] = {
        "accuracy_permille": point["replay_accuracy_permille"],
        "lower_permille": point["replay_lower_permille"],
        "n": point["replay_n"],
        "correct": point["replay_correct"],
        "abstained": point["replay_abstained"],
    }
    try:
        save_state(st)
    except Exception:
        pass
    try:
        snap_rows = FL.persist_library()
        st["library_persisted"] = True
        # Honest accounting: library_size is the trained prototype
        # count (fixes Bitwork routes on). library_records is the
        # committed snapshot, which also holds mined failures that
        # have no action yet (those are not prototypes).
        st["library_records"] = len(snap_rows)
        st["library_size"] = int(router.library_size())
        save_state(st)
    except Exception:
        pass

    vis = visibility(state=st)
    return {
        "ok": True,
        "cycle_id": cycle_id,
        "findings": [f.get("kind") for f in findings],
        "n_proposals": len(proposals),
        "proposals": [p.as_dict() for p in proposals],
        "vote": None if vote_result is None else vote_result.as_dict(),
        "started": started,
        "mined": len(mined),
        "taught": len(taught),
        "library_size": vis["swarm_library_size"],
        "replay": vis["swarm_replay"],
        "applied_to_live_oracle": False,
        "authorized": False,
        "pending_apply": _pending_summary(st.get("pending_apply")),
        "pending_link": link_info.get("linked"),
        "pending_resolved": link_info.get("resolved"),
    }


def on_cycle(cycle_id: str = "") -> dict[str, Any]:
    """Evolve-cycle entry point. Exceptions are swallowed and returned."""
    try:
        return run_cycle(cycle_id)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"{type(exc).__name__}:{exc}",
            "cycle_id": cycle_id,
            "applied_to_live_oracle": False,
            "authorized": False,
        }


def active_rules(*, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Currently active non-knob rules (skip, park, ceiling, family, desk).

    Deduped at read time: one entry per fingerprint (adopted beats in-trial,
    later cycle wins). Historical duplicate rows are left on disk.
    """
    st = state if state is not None else load_state()
    return _dedupe_rules_by_fingerprint([r for r in list(st.get("rules") or []) if r.get("active")])


def visibility(state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fields for telemetry and the dashboard. Not scored, not the Oracle."""
    try:
        st = state if state is not None else load_state()
        replay = st.get("last_replay") or {}
        trial = st.get("trial")
        trial_out = None
        if isinstance(trial, dict):
            trial_out = {
                "op": trial.get("op"),
                "fingerprint": trial.get("fingerprint"),
                "label": trial.get("label"),
                "window": trial.get("window"),
                "n_trial_metrics": len(trial.get("trial_metrics") or []),
                "baseline_score": trial.get("baseline_score"),
            }
        last = st.get("last_decision")
        last_out = None
        if isinstance(last, dict):
            last_out = {
                "event": last.get("event"),
                "fingerprint": last.get("fingerprint"),
                "label": last.get("label"),
                "baseline_score": last.get("baseline_score"),
                "trial_score": last.get("trial_score"),
                "cycle_id": last.get("cycle_id"),
                "helped": last.get("helped"),
            }
        adopted = int(st.get("adopted_count") or 0)
        reverted = int(st.get("reverted_count") or 0)
        decided = adopted + reverted
        ttf = time_to_fix(st)
        cal = st.get("calibration") if isinstance(st.get("calibration"), dict) else {}
        shadows = [s for s in list(st.get("shadows") or []) if isinstance(s, dict)]
        return {
            "swarm_library_size": int(st.get("library_size") or 0),
            "swarm_library_records": int(st.get("library_records") or 0),
            "swarm_calibration": cal or None,
            "swarm_shadows_open": sum(1 for s in shadows if not s.get("resolved")),
            "swarm_shadows_resolved": sum(1 for s in shadows if s.get("resolved")),
            "swarm_replay_calibrated": st.get("replay_calibrated"),
            "swarm_replay_accuracy_permille": replay.get("accuracy_permille"),
            "swarm_replay_lower_permille": replay.get("lower_permille"),
            "swarm_replay_n": replay.get("n"),
            "swarm_replay": replay or None,
            "swarm_adopted": adopted,
            "swarm_reverted": reverted,
            "swarm_adopt_rate_permille": int((adopted * 1000) // decided) if decided else 0,
            "swarm_abstained": int(st.get("abstained_count") or 0),
            "swarm_applied": int(st.get("applied_count") or 0),
            "swarm_proposals": int(st.get("proposals_count") or 0),
            "swarm_trial": trial_out,
            "swarm_last_decision": last_out,
            "swarm_active_rules": len(active_rules(state=st)),
            "swarm_time_to_fix": ttf,
            "swarm_roles": list(SWARM_ROLES),
            "swarm_max_actions_per_cycle": MAX_ACTIONS_PER_CYCLE,
            "swarm_pending_apply": _pending_summary(st.get("pending_apply")),
            "swarm_outcome_grading": st.get("outcome_grading"),
        }
    except Exception:
        return {
            "swarm_library_size": 0,
            "swarm_library_records": 0,
            "swarm_calibration": None,
            "swarm_shadows_open": 0,
            "swarm_shadows_resolved": 0,
            "swarm_replay_calibrated": None,
            "swarm_replay_accuracy_permille": None,
            "swarm_replay_lower_permille": None,
            "swarm_replay_n": None,
            "swarm_replay": None,
            "swarm_adopted": 0,
            "swarm_reverted": 0,
            "swarm_adopt_rate_permille": 0,
            "swarm_abstained": 0,
            "swarm_applied": 0,
            "swarm_proposals": 0,
            "swarm_trial": None,
            "swarm_last_decision": None,
            "swarm_active_rules": 0,
            "swarm_time_to_fix": {"n": 0, "mean": None, "by_kind": {}},
            "swarm_roles": list(SWARM_ROLES),
            "swarm_max_actions_per_cycle": MAX_ACTIONS_PER_CYCLE,
            "swarm_pending_apply": None,
        }


def format_visibility(vis: dict[str, Any] | None = None) -> str:
    v = vis if vis is not None else visibility()
    acc = v.get("swarm_replay_accuracy_permille")
    acc_s = "n/a" if acc is None else f"{acc} permille"
    lower = v.get("swarm_replay_lower_permille")
    lower_s = "" if lower is None else f", Wilson lower {lower} permille"
    ttf = v.get("swarm_time_to_fix") or {}
    ttf_s = "none yet" if not ttf.get("n") else f"mean {ttf.get('mean')} cycles over {ttf.get('n')} kinds"
    trial = v.get("swarm_trial")
    parts = [
        (
            f"library {v.get('swarm_library_size') or 0}"
            + (
                f" records {v.get('swarm_library_records')}"
                if v.get("swarm_library_records")
                else ""
            )
        ),
        f"replay accuracy {acc_s}{lower_s}",
        f"adopted {v.get('swarm_adopted') or 0}",
        f"reverted {v.get('swarm_reverted') or 0}",
        f"abstained {v.get('swarm_abstained') or 0}",
        f"time-to-fix {ttf_s}",
    ]
    if trial:
        parts.append(
            f"trial {trial.get('op') or trial.get('fingerprint')} "
            f"({trial.get('n_trial_metrics')}/{trial.get('window')})"
        )
    last = v.get("swarm_last_decision")
    if last:
        parts.append(
            f"last {last.get('event')} {last.get('label')} "
            f"(baseline {last.get('baseline_score')}, trial {last.get('trial_score')})"
        )
    pending = v.get("swarm_pending_apply")
    if pending:
        parts.append(
            f"pending {pending.get('fingerprint')} "
            f"(deferred {pending.get('deferred_count') or 0})"
        )
    return "; ".join(parts)
