"""Self-healing and self-improvement through a bounded, versioned policy.

Each evolve cycle this module:

* reads the colony's own run history (stall state, attempt log, Oracle
  pass totals, prior policy trials) and diagnoses recurring failure
  patterns — loops, dead ends, no-progress PERTURB sessions, immediate
  re-entry, and optional steps that threw
* proposes a change to one colony-owned knob (park length, epsilon,
  cooldowns, family-rotation weight, the step size and evaluation
  window themselves, and similar). The Oracle, the P ≥ 0.70 gate, the
  150 authored-check cap, Athanor math, human authorize, and the
  append-only witness are not knobs and cannot be set
* evaluates a proposal by an A/B trial across a fixed window of cycles,
  using a fixed metric (new Oracle-reaching targets + new verified
  depth past a published range + Oracle-pass change). A conservative
  replay of prior evidence rejects a change that was already tried in
  the same direction and reverted
* adopts the change only when the trial score is strictly higher than
  the baseline; otherwise it reverts. Every adopt and revert is
  appended to an evidence log with the numbers, so a later gain can be
  traced to a self-made change
* records a fingerprint of the code and of every knob except the one
  under trial. The code digest hashes only the files and config that
  affect the colony's measured behavior: ``colony/`` and ``hive/``
  Python and knob/cap JSON, minus docs, tests, dashboard, and
  rendering. A docs-only, test-only, or dashboard-only merge does
  not change the digest and does not void a trial. A change to
  behavior code or to a knob/cap still does. If that fingerprint
  changes during the baseline or the trial window (a behavior-code
  merge, a raised evaluator cap, any other knob), the trial is
  voided: an append-only ``trial_voided_confound`` event is written,
  the knob is restored, there is no adopt and no revert-as-negative,
  and a fresh same-fingerprint baseline starts
* if an optional cycle step throws, records the error and quarantines
  that step for N cycles after a threshold of failures. Protected
  gates (trust gate, Oracle, authorize, Athanor, witness, the P gate)
  cannot be quarantined or silenced

Nothing here generates or applies source-code changes. Failures in
this module never break the evolve cycle, never authorize, and never
write human_guide lessons.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_PATH = Path(__file__).resolve().parent / "self_heal_defaults.json"
STATE_PATH = ROOT / "society" / "systems" / "self_heal.json"
EVENT_LOG = ROOT / "data" / "commons" / "self_heal.jsonl"

# Fixed metric weights. These are not knobs: redefining "improvement"
# would let the loop grade itself on a moving scale.
W_TARGETS = 1.0
W_DEPTH = 1.0
W_PASSES = 3.0

# After a revert, wait this many cycles before retrying the same knob
# in the same direction. Not a knob.
KNOB_RETRY_COOLDOWN = 6

# Item 114: tie-revert thrash fix and fair experiment turns (treatment only).
# A tie (trial window score == baseline window score) is "no evidence either
# way": the strictly-better rule still reverts it, but it no longer counts
# toward high_revert_rate, and a (knob, direction) with TIE_REVERTS_FOR_COOLDOWN
# tie reverts since its last adopt is not retried for TIE_COOLDOWN_WINDOWS
# evaluation windows (21 cycles at window 7) after the latest tie. Three
# windows = one full baseline+trial for another experiment (2 windows) plus
# one clean window, so a different slot can be scored before the same tie is
# re-tested. Not a knob. Switch COLONY_HEAL_FAIR_TURNS = live (default) | off.
TIE_REVERTS_FOR_COOLDOWN = 2
TIE_COOLDOWN_WINDOWS = 3
# After a self-heal trial closes, while Hive holds a deferred Wilson winner
# (pending_apply) or self-build was refused by the reservation, self-heal opens
# nothing for up to FAIR_YIELD_WINDOWS evaluation windows so the other slot
# gets a free reservation and a clean baseline window.
FAIR_YIELD_WINDOWS = 2


def fair_turns_enabled() -> bool:
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return False
    except Exception:  # noqa: BLE001
        return False
    return (os.environ.get("COLONY_HEAL_FAIR_TURNS") or "live").strip().lower() == "live"


def _f(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def is_tie_revert(ev: Mapping[str, Any] | None) -> bool:
    """A revert whose trial window scored exactly the baseline (activity too, when recorded)."""
    if not isinstance(ev, Mapping) or ev.get("event") != "revert":
        return False
    if ev.get("tie") is not None:
        return bool(ev.get("tie"))
    b, t = _f(ev.get("baseline_score")), _f(ev.get("trial_score"))
    if b is None or t is None or b != t:
        return False
    ba, ta = _f(ev.get("baseline_activity_score")), _f(ev.get("activity_score"))
    if ba is not None and ta is not None and ba != ta:
        return False
    return True


def _cycle_index_of(state: Mapping[str, Any], cycle_id: Any) -> int | None:
    cycles = list(state.get("cycles") or [])
    cid = str(cycle_id or "")
    if cid and cid in cycles:
        return int(state.get("cycles_dropped") or 0) + cycles.index(cid)
    return None

# One trial at a time. Not a knob.
MAX_CONCURRENT_TRIALS = 1

# How many recent metric rows and evidence events the snapshot keeps.
# The evidence list is append-only: old events are never rewritten.
# A bounded tail is stored in the snapshot; the jsonl is the full log.
METRICS_KEEP = 48
EVIDENCE_KEEP = 200
FAILURES_KEEP = 24

PROTECTED_STEPS = frozenset({
    "trust_gate",
    "oracle",
    "authorize",
    "athanor",
    "witness",
    "p_gate",
    "standing_trust",
    "authored_cap",
    "human_guide",
    "human_authorize",
})

# Names that can never appear as knobs, in any casing or punctuation.
_INVARIANT_FRAGMENTS = (
    "p_min", "pmin", "standing_trust", "authorize_p",
    "authored_cap", "max_authored", "authored_check",
    "athanor", "dphi", "delta_phi", "h7", "coherence_c",
    "authorize", "human_authorize", "authorization",
    "witness", "rewrite_witness",
    "oracle_threshold", "oracle_p", "live_oracle",
    "w_targets", "w_depth", "w_passes",  # metric weights stay fixed
)

# Diagnosis → candidate (knob, direction) pairs, in preference order.
# Mechanisms, not a list of sequence ids.
DIAGNOSIS_SUGGESTIONS: dict[str, list[tuple[str, str]]] = {
    "repeated_targets": [
        ("unused_menu_cycles", "up"),
        ("perturb_epsilon", "up"),
        ("perturb_cooldown_cycles", "up"),
    ],
    "no_progress_perturb": [
        ("perturb_cooldown_cycles", "up"),
        ("perturb_epsilon", "up"),
        ("unused_menu_cycles", "up"),
    ],
    # Cap raises are attached to the finding when holds sit at a
    # physical cap (see diagnose). An empty list here means "do not
    # trial a cap just because the pool is empty."
    "empty_perturb_pool": [],
    "immediate_reentry": [
        ("perturb_cooldown_cycles", "up"),
    ],
    "dead_end_streak": [
        ("park_cycles", "up"),
        ("block_streak_to_park", "down"),
    ],
    "flat_passes": [
        ("perturb_epsilon", "up"),
        ("unused_menu_cycles", "up"),
        ("perturb_max_cycles", "up"),
    ],
    "high_revert_rate": [
        ("step_size", "down"),
    ],
    "depth_at_physical_cap": [
        ("fast_term_cap", "up"),
        ("gf_term_cap", "up"),
        ("deep_digits", "up"),
        ("deep_seconds", "up"),
    ],
}


@dataclass(frozen=True)
class KnobSpec:
    name: str
    default: int | float
    lo: int | float
    hi: int | float
    kind: str  # "int" or "float"
    group: str
    doc: str


# Authoritative bounds. The JSON file may not widen these.
# Defaults match the stall.py / oeis_conjectures.py constants at the
# time this lane was added.
KNOB_SPECS: dict[str, KnobSpec] = {
    "park_cycles": KnobSpec("park_cycles", 6, 3, 18, "int", "search",
                            "Cycles a repeated proposal stays parked."),
    "block_streak_to_park": KnobSpec("block_streak_to_park", 2, 2, 5, "int", "search",
                                    "Consecutive repeat-blocks before a proposal is parked."),
    "stall_cycles": KnobSpec("stall_cycles", 6, 4, 12, "int", "search",
                             "Flat Oracle-pass cycles before STALL fires."),
    "stall_dead_end_cycles": KnobSpec("stall_dead_end_cycles", 3, 2, 6, "int", "search",
                                      "All-dead-end cycles before STALL fires."),
    "perturb_max_cycles": KnobSpec("perturb_max_cycles", 9, 4, 15, "int", "search",
                                   "PERTURB exits after this many cycles if nothing new is found."),
    "perturb_epsilon": KnobSpec("perturb_epsilon", 0.3, 0.1, 0.7, "float", "search",
                                "Epsilon-greedy exploration rate in PERTURB."),
    "perturb_wide_epsilon": KnobSpec("perturb_wide_epsilon", 0.5, 0.2, 0.9, "float", "search",
                                     "Wider exploration rate after a PERTURB timeout."),
    "perturb_min_targets": KnobSpec("perturb_min_targets", 2, 1, 5, "int", "search",
                                    "Minimum distinct targets a PERTURB turn should draw."),
    "perturb_cooldown_cycles": KnobSpec("perturb_cooldown_cycles", 6, 3, 18, "int", "search",
                                        "Cycles to wait after a no-progress timeout."),
    "perturb_zero_pick_cycles": KnobSpec("perturb_zero_pick_cycles", 1, 1, 3, "int", "search",
                                         "Consecutive 0-pick PERTURB cycles before a no_candidates exit."),
    "unused_menu_cycles": KnobSpec("unused_menu_cycles", 20, 8, 40, "int", "search",
                                   "How far back PERTURB looks to treat a target as already tried."),
    "family_rotation_penalty": KnobSpec("family_rotation_penalty", 0.85, 0.5, 0.95, "float",
                                        "selection",
                                        "Score multiplier for the claim form just attempted."),
    "quarantine_cycles": KnobSpec("quarantine_cycles", 6, 2, 12, "int", "healing",
                                  "Cycles a failing optional step stays quarantined."),
    "quarantine_fail_threshold": KnobSpec("quarantine_fail_threshold", 2, 1, 4, "int", "healing",
                                          "Failures of one step before it is quarantined."),
    "step_size": KnobSpec("step_size", 0.15, 0.05, 0.4, "float", "meta",
                          "Fraction of a knob's range used as one adjustment step."),
    "evaluation_window": KnobSpec("evaluation_window", 6, 3, 12, "int", "meta",
                                  "Cycles of trial vs baseline compared before adopt or revert. "
                                  "Pinned at 7 on the treatment arm; the control arm keeps the "
                                  "code default of 6."),
    # Evaluator caps. Raisable only where computation stays cheap and exact.
    # The Oracle, P-gate, 150 cap, and Athanor are not knobs.
    "gf_term_cap": KnobSpec("gf_term_cap", 1200, 600, 8000, "int", "caps",
                            "Slow series-arithmetic term cap (algebraic / EGF / fallback g.f.)."),
    "deep_term_cap": KnobSpec("deep_term_cap", 20000, 5000, 40000, "int", "caps",
                              "Term cap for non-C-finite deep search (relations, properties)."),
    "fast_term_cap": KnobSpec("fast_term_cap", 8000, 2000, 20000, "int", "caps",
                              "Term cap used when a C-finite exact iterator applies."),
    "deep_digits": KnobSpec("deep_digits", 5000, 3000, 12000, "int", "caps",
                            "Decimal-digit budget for exact integer terms."),
    "deep_seconds": KnobSpec("deep_seconds", 8.0, 4.0, 16.0, "float", "caps",
                             "Time budget in seconds for one evaluator call. Kept inside CI limits."),
    # Phase 2 policy knobs: desk budgets, curriculum, retry, routing.
    # Bounded; cannot touch the Oracle, P-gate, 150 cap, or Athanor.
    "desk_budget": KnobSpec("desk_budget", 2, 1, 6, "int", "policy",
                            "Max method cards the research desk may author in one cycle."),
    "curriculum_pace": KnobSpec("curriculum_pace", 0.5, 0.1, 0.9, "float", "policy",
                                "Share of attention that prefers new work over review (curriculum)."),
    "retry_policy_cycles": KnobSpec("retry_policy_cycles", 3, 1, 12, "int", "policy",
                                    "Retries of a failed attempt before it is parked."),
    "routing_explore_weight": KnobSpec("routing_explore_weight", 0.3, 0.05, 0.8, "float", "policy",
                                       "Bounded routing weight toward less-used desks."),
}


# James, 7 Dec 2026: evaluation_window stays at 7. It remains in KNOB_SPECS so
# current_knob still works, but it is not trialable and cannot be stepped.
PINNED_KNOBS: dict[str, int | float] = {
    "evaluation_window": 7,
}


def is_pinned_knob(name: str) -> bool:
    return str(name or "") in PINNED_KNOBS


def _pinning_active() -> bool:
    """Pinned values apply on the treatment arm only. Control stays frozen."""
    try:
        from colony.arm import self_mod_enabled
        return bool(self_mod_enabled())
    except Exception:
        return False


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _event_id() -> str:
    return uuid.uuid4().hex[:16]


# Cached per-process: colony/ source does not change mid-run.
_CODE_FINGERPRINT_CACHE: str | None = None

# Marker for a trial that started before fingerprints were recorded.
UNRECORDED_FINGERPRINT = "unrecorded"


def _code_roots(roots: list[tuple[str, Path]] | None = None) -> list[tuple[str, Path]]:
    """Source trees that belong in the environment fingerprint.

    ``colony/`` is always included. ``hive/`` is included when present,
    so a Hive behavior-code change mid-trial is a confound the same
    way a colony change is. Library JSONL and other data files are
    not hashed. Docs, tests, dashboard, and rendering are also not
    hashed: they do not affect measured behavior, and a merge that
    only touches them must not reset a 6-cycle baseline.
    """
    if roots is not None:
        return list(roots)
    found: list[tuple[str, Path]] = [("colony", Path(__file__).resolve().parent)]
    hive = ROOT / "hive"
    if hive.is_dir():
        found.append(("hive", hive))
    return found


# Directory names that never affect measured colony behavior.
_FINGERPRINT_EXCLUDE_DIRS = frozenset({
    "__pycache__",
    "tests",
    "docs",
    "assets",
})
# File names (any directory) that are display / rendering only.
_FINGERPRINT_EXCLUDE_FILES = frozenset({
    "dashboard.py",
    "conftest.py",
    # Item 62: scoring/crediting only. A merge that changes only this
    # file does not void an open trial; the trial is re-scored from
    # its recorded per-cycle facts under the new code.
    "self_heal_score.py",
})
_FINGERPRINT_EXCLUDE_SUFFIXES = frozenset({
    ".md", ".html", ".htm", ".css", ".svg", ".txt", ".rst",
    ".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".gif", ".webp",
})
_FINGERPRINT_INCLUDE_SUFFIXES = frozenset({".py", ".json"})


def include_behavior_path(rel: str) -> bool:
    """True if this colony/ or hive/ relative path affects measured behavior.

    Included: Python modules and knob/cap (and other) JSON that the
    evolve loop actually runs, such as ``self_heal_defaults.json``
    and ``hive/data/knob_specs.json``.

    Excluded: docs (``*.md`` and ``docs/``), tests (``tests/``,
    ``test_*.py``, ``conftest.py``), dashboard and rendering
    (``dashboard.py``, ``*render*`` HTML/SVG), bytecode, and library
    JSONL. A merge that only changes excluded files does not change
    the fingerprint and does not void a trial.
    """
    rel = rel.replace("\\", "/").lstrip("./")
    # Paths are stored as colony/foo.py or hive/foo.py, or as foo.py
    # relative to one root. Both forms are accepted.
    parts = [p for p in rel.split("/") if p]
    if any(p in _FINGERPRINT_EXCLUDE_DIRS for p in parts):
        return False
    name = parts[-1] if parts else ""
    if name in _FINGERPRINT_EXCLUDE_FILES:
        return False
    if name.startswith("test_") and name.endswith(".py"):
        return False
    lower = name.lower()
    if "dashboard" in lower:
        return False
    if "render" in lower and (name.endswith(".py") or name.endswith(".html") or name.endswith(".svg")):
        return False
    suffix = Path(name).suffix
    if suffix in _FINGERPRINT_EXCLUDE_SUFFIXES:
        return False
    return suffix in _FINGERPRINT_INCLUDE_SUFFIXES


def behavior_source_files(
    roots: list[tuple[str, Path]] | None = None,
) -> list[tuple[str, Path, str]]:
    """``(label, path, rel)`` for every file the fingerprint hashes."""
    out: list[tuple[str, Path, str]] = []
    for label, root in _code_roots(roots):
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            # include_behavior_path sees label/rel so hive/tests/... is excluded
            if not include_behavior_path(f"{label}/{rel}"):
                continue
            out.append((label, path, rel))
    return out


def file_digest_for(roots: list[tuple[str, Path]] | None = None) -> str:
    """SHA-256 of included behavior files, in path order. No process cache."""
    parts: list[str] = []
    for label, path, rel in behavior_source_files(roots):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        parts.append(f"{label}/{rel}:{hashlib.sha256(data).hexdigest()}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _colony_file_digest() -> str:
    """SHA-256 of behavior-affecting colony/ and hive/ files, in path order.

    Docs, tests, dashboard, and rendering are omitted. Knob and cap
    config is included. The result is cached per process because
    source does not change mid-run.
    """
    global _CODE_FINGERPRINT_CACHE
    if _CODE_FINGERPRINT_CACHE is not None:
        return _CODE_FINGERPRINT_CACHE
    digest = file_digest_for()
    _CODE_FINGERPRINT_CACHE = digest
    return digest


def _git_tree_sha(subtree: str) -> str:
    """Git tree or blob SHA of one path. Empty if git is unavailable."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", f"HEAD:{subtree}"],
            cwd=str(ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return out or ""
    except Exception:
        return ""


def _colony_tree_sha() -> str:
    """Git digest of only the behavior-affecting files under colony/ and hive/.

    A docs-only, test-only, or dashboard-only commit does not change
    this value, so it does not void a trial. A commit that changes
    behavior code or knob/cap config does. Data-only commits that
    do not touch those files also leave this unchanged, so a
    spark-loop data push does not void a trial.

    Built from ``git ls-files -s`` blob SHAs of included paths,
    not from the whole ``HEAD:colony`` tree SHA (which would still
    move on a dashboard-only merge).
    """
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "-s", "--", "colony", "hive"],
            cwd=str(ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return ""
    parts: list[str] = []
    for line in out.splitlines():
        bits = line.split(None, 3)
        if len(bits) < 4:
            continue
        _mode, sha, _stage, path = bits
        if include_behavior_path(path):
            parts.append(f"{path}:{sha}")
    parts.sort()
    if not parts:
        return ""
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def environment_fingerprint(
    *,
    exclude_knob: str | None = None,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fingerprint of running behavior-code and of every knob except ``exclude_knob``.

    The digest is what a trial stores and later compares. The parts are
    kept so a void event can show what changed (code vs a cap or knob).
    ``code`` is the narrowed file digest (docs/tests/dashboard/
    rendering omitted; knob and cap config included). ``tree`` is
    the matching git digest of those same files only.
    """
    if state is not None and isinstance(state.get("knobs"), dict):
        knobs_src = state["knobs"]
    else:
        try:
            knobs_src = (load_state().get("knobs") or default_knobs())
        except Exception:
            knobs_src = default_knobs()
    knobs: dict[str, int | float] = {}
    skip = str(exclude_knob or "")
    for name, spec in KNOB_SPECS.items():
        if name == skip:
            continue
        raw = (knobs_src or {}).get(name, spec.default)
        try:
            knobs[name] = _cast(spec, raw)
        except Exception:
            knobs[name] = spec.default
    parts = {
        "code": _colony_file_digest(),
        "tree": _colony_tree_sha(),
        "knobs": knobs,
    }
    payload = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {
        "digest": digest,
        "code": parts["code"],
        "tree": parts["tree"],
        "knobs": knobs,
    }


def trial_fingerprint_mismatch(
    trial: dict[str, Any] | None,
    *,
    state: dict[str, Any] | None = None,
) -> tuple[bool, str, str]:
    """True when the trial's recorded environment no longer matches.

    A trial that started before fingerprints were recorded (``unrecorded``)
    is a mismatch: we cannot prove the environment was stable, and the
    in-flight perturb_cooldown trial straddles a cap-raising merge.
    """
    if not isinstance(trial, dict) or not trial:
        return False, "", ""
    current = environment_fingerprint(
        exclude_knob=str(trial.get("knob") or "") or None,
        state=state,
    )
    new_fp = str(current.get("digest") or "")
    old_fp = str(trial.get("environment_fingerprint") or "")
    if not old_fp:
        return True, UNRECORDED_FINGERPRINT, new_fp
    return old_fp != new_fp, old_fp, new_fp


def _baseline_exclude_knob(state: dict[str, Any] | None) -> str | None:
    """Knob of an in-flight or just-closed self-heal trial, if any.

    Matches the spirit of ``trial_fingerprint_mismatch``: the trial
    knob itself is not an external confound.
    """
    st = state or {}
    trial = st.get("trial")
    if isinstance(trial, dict) and trial.get("knob"):
        return str(trial["knob"])
    last = st.get("last_self_change") or {}
    if (
        isinstance(last, dict)
        and last.get("event") in ("adopt", "revert", "trial_voided_confound", "trial_inconclusive")
        and last.get("knob")
    ):
        return str(last["knob"])
    return None


def _known_trial_knob_values(state: dict[str, Any] | None, knob: str) -> list[Any]:
    """Current, from, and to values of ``knob`` seen on an in-flight or just-closed trial."""
    st = state or {}
    out: list[Any] = []
    knobs = st.get("knobs") or {}
    if knob in knobs:
        out.append(knobs[knob])
    for src in (st.get("trial"), st.get("last_self_change")):
        if not isinstance(src, dict):
            continue
        if str(src.get("knob") or "") != knob:
            continue
        for key in ("from", "to"):
            if src.get(key) is not None:
                out.append(src[key])
    unique: list[Any] = []
    for v in out:
        if v not in unique:
            unique.append(v)
    return unique


def _row_matches_baseline(
    row: Mapping[str, Any],
    *,
    state: dict[str, Any],
    exclude_knob: str | None,
    current_full: Mapping[str, Any],
    current_excluded: Mapping[str, Any],
) -> bool:
    """True if this metric row is in the same environment, ignoring ``exclude_knob``."""
    row_fp = str(row.get("env_fingerprint") or "")
    if not row_fp:
        return False
    if row_fp == str(current_full.get("digest") or ""):
        return True
    parts = row.get("environment") if isinstance(row.get("environment"), Mapping) else None
    if parts and (parts.get("code") or parts.get("knobs") is not None):
        if parts.get("code") and parts.get("code") != current_excluded.get("code"):
            return False
        if parts.get("tree") and parts.get("tree") != current_excluded.get("tree"):
            return False
        row_knobs = dict(parts.get("knobs") or {})
        cur_knobs = dict(current_excluded.get("knobs") or {})
        if exclude_knob:
            row_knobs.pop(exclude_knob, None)
            cur_knobs.pop(exclude_knob, None)
        return row_knobs == cur_knobs
    if not exclude_knob:
        return False
    # Legacy digest-only rows: reconstruct the full digest with only
    # the excluded knob set to each known trial value. Live code and
    # every other knob are used, so a real code or cap change will
    # not match the stored digest.
    knobs_base = dict(state.get("knobs") or default_knobs())
    for val in _known_trial_knob_values(state, exclude_knob):
        trial_knobs = dict(knobs_base)
        try:
            trial_knobs[exclude_knob] = clamp(exclude_knob, val)
        except Exception:
            trial_knobs[exclude_knob] = val
        probe = dict(state)
        probe["knobs"] = trial_knobs
        try:
            fp = environment_fingerprint(state=probe)
        except Exception:
            continue
        if str(fp.get("digest") or "") == row_fp:
            return True
    return False


def baseline_environment_confounded(
    window_rows: Iterable[dict[str, Any]],
    *,
    state: dict[str, Any] | None = None,
    exclude_knob: str | None = None,
) -> bool:
    """True when the baseline window is not a fair comparison.

    An in-flight or just-closed trial knob is excluded on both sides,
    matching ``trial_fingerprint_mismatch``. A change to code, the git
    tree, or any *other* knob or cap is still a confound. A missing
    current digest or a row with no fingerprint is a confound.
    """
    st = state if state is not None else load_state()
    skip = exclude_knob if exclude_knob is not None else _baseline_exclude_knob(st)
    try:
        current_full = environment_fingerprint(state=st)
        current_excluded = (
            environment_fingerprint(exclude_knob=skip, state=st) if skip else current_full
        )
    except Exception:
        return True
    if not current_full.get("digest"):
        return True
    rows = list(window_rows or [])
    if not rows:
        return True
    for row in rows:
        if not _row_matches_baseline(
            row, state=st, exclude_knob=skip,
            current_full=current_full, current_excluded=current_excluded,
        ):
            return True
    return False


def is_invariant_name(name: str) -> bool:
    """True if this name refers to a fixed rule that is not a knob."""
    key = "".join(ch for ch in str(name or "").lower() if ch.isalnum() or ch == "_")
    key_compact = key.replace("_", "")
    for frag in _INVARIANT_FRAGMENTS:
        f = frag.replace("_", "")
        if frag in key or f in key_compact:
            return True
    return False


def _cast(spec: KnobSpec, value: Any) -> int | float:
    if spec.kind == "int":
        return int(round(float(value)))
    return float(value)


def clamp(name: str, value: Any) -> int | float:
    """Project a value onto the hard bounds. Raises if ``name`` is not a knob."""
    if is_invariant_name(name) or name not in KNOB_SPECS:
        raise ValueError(f"not a tunable knob: {name}")
    spec = KNOB_SPECS[name]
    v = _cast(spec, value)
    if v < spec.lo:
        v = _cast(spec, spec.lo)
    if v > spec.hi:
        v = _cast(spec, spec.hi)
    return v


def in_bounds(name: str, value: Any) -> bool:
    if is_invariant_name(name) or name not in KNOB_SPECS:
        return False
    spec = KNOB_SPECS[name]
    try:
        v = _cast(spec, value)
    except (TypeError, ValueError):
        return False
    return spec.lo <= v <= spec.hi


def load_defaults_file() -> dict[str, Any]:
    """Read the committed defaults file. Code bounds always win."""
    if not DEFAULTS_PATH.exists():
        return {}
    try:
        return json.loads(DEFAULTS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def default_knobs() -> dict[str, int | float]:
    """Code defaults, optionally replaced by a file default that stays in bounds."""
    out = {name: spec.default for name, spec in KNOB_SPECS.items()}
    blob = load_defaults_file()
    file_knobs = blob.get("knobs") if isinstance(blob, dict) else None
    if not isinstance(file_knobs, dict):
        return out
    for name, entry in file_knobs.items():
        if is_invariant_name(name) or name not in KNOB_SPECS:
            continue
        if not isinstance(entry, dict):
            continue
        if "default" in entry:
            try:
                if in_bounds(name, entry["default"]):
                    out[name] = _cast(KNOB_SPECS[name], entry["default"])
            except (TypeError, ValueError):
                pass
    return out


# ---------------------------------------------------------------------------
# State: load, save, evidence append-only
# ---------------------------------------------------------------------------

def _empty_state() -> dict[str, Any]:
    knobs = default_knobs()
    return {
        "version": 1,
        "knobs": knobs,
        "trial": None,
        "metrics": [],
        "quarantine": {},
        "failures": [],
        "evidence": [],
        "adopted_count": 0,
        "reverted_count": 0,
        "inconclusive_count": 0,
        "cycle_index": 0,
        "cycles": [],
        "last_self_change": None,
        "knob_last_trial": {},
        "trial_skip": None,
    }


def load_state() -> dict[str, Any]:
    state = _empty_state()
    if _pinning_active():
        knobs = dict(state.get("knobs") or {})
        knobs.update(PINNED_KNOBS)
        state["knobs"] = knobs
    if not STATE_PATH.exists():
        return state
    try:
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return state
    if not isinstance(raw, dict):
        return state
    # Start from defaults, then take only in-bound knob values.
    knobs = dict(state["knobs"])
    pending_repin: dict[str, int | float] = {}
    pin = _pinning_active()
    for name, value in (raw.get("knobs") or {}).items():
        if pin and name in PINNED_KNOBS:
            if value != PINNED_KNOBS[name]:
                pending_repin[name] = value
            continue
        if name in KNOB_SPECS and not is_invariant_name(name) and in_bounds(name, value):
            knobs[name] = _cast(KNOB_SPECS[name], value)
    if pin:
        for name, val in PINNED_KNOBS.items():
            knobs[name] = val
    knobs = _enforce_epsilon_pair(knobs)
    state["knobs"] = knobs
    if pin and pending_repin:
        state["_pending_repin"] = pending_repin
    for key in (
        "trial", "metrics", "quarantine", "failures", "evidence",
        "adopted_count", "reverted_count", "cycle_index", "cycles",
        "last_self_change", "knob_last_trial",
        "inconclusive_count", "trial_skip", "cycles_dropped",
        "retired_cap_knobs", "compute_bound_targets",
        # Items 70/77/84: these were written but dropped on reload before item 84.
        "zero_prediction_skips", "co_binding_caps",
        "retirement_audits", "retirement_audit_sig",
        "build_turn", "last_propose_cycle",
    ):
        if key in raw:
            state[key] = raw[key]
    # Evidence from disk is the source of truth (append-only).
    if not isinstance(state.get("evidence"), list):
        state["evidence"] = []
    if not isinstance(state.get("metrics"), list):
        state["metrics"] = []
    if not isinstance(state.get("quarantine"), dict):
        state["quarantine"] = {}
    if not isinstance(state.get("cycles"), list):
        state["cycles"] = []
    if not isinstance(state.get("failures"), list):
        state["failures"] = []
    state["adopted_count"] = int(state.get("adopted_count") or 0)
    state["reverted_count"] = int(state.get("reverted_count") or 0)
    state["inconclusive_count"] = int(state.get("inconclusive_count") or 0)
    state["cycle_index"] = int(state.get("cycle_index") or 0)
    if not isinstance(state.get("trial_skip"), dict):
        state["trial_skip"] = None
    return state


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def save_state(state: dict[str, Any]) -> None:
    """Persist state. Existing evidence events are never rewritten."""
    on_disk: list[dict[str, Any]] = []
    if STATE_PATH.exists():
        try:
            old = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("evidence"), list):
                on_disk = [e for e in old["evidence"] if isinstance(e, dict)]
        except Exception:
            on_disk = []
    incoming = [e for e in (state.get("evidence") or []) if isinstance(e, dict)]
    merged: list[dict[str, Any]] = list(on_disk)
    seen = {e.get("id") for e in merged if e.get("id")}
    for e in incoming:
        eid = e.get("id")
        if eid and eid in seen:
            continue
        if not eid:
            e = dict(e)
            e["id"] = _event_id()
        merged.append(e)
        seen.add(e["id"])
    state = dict(state)
    state["evidence"] = merged[-EVIDENCE_KEEP:]
    state["metrics"] = list(state.get("metrics") or [])[-METRICS_KEEP:]
    state["failures"] = list(state.get("failures") or [])[-FAILURES_KEEP:]
    state["cycles"] = list(state.get("cycles") or [])[-CYCLES_KEEP:]
    knobs = dict(state.get("knobs") or default_knobs())
    # Drop anything that is not a legal knob.
    cleaned = {}
    for name, value in knobs.items():
        if name in KNOB_SPECS and not is_invariant_name(name) and in_bounds(name, value):
            cleaned[name] = _cast(KNOB_SPECS[name], value)
    for name, spec in KNOB_SPECS.items():
        cleaned.setdefault(name, spec.default)
    if _pinning_active():
        for name, val in PINNED_KNOBS.items():
            cleaned[name] = val
        state.pop("_pending_repin", None)
    state["knobs"] = _enforce_epsilon_pair(cleaned)
    _atomic_write(STATE_PATH, json.dumps(state, indent=2, sort_keys=False) + "\n")


def append_log(record: dict[str, Any]) -> None:
    """Append one JSON line. Never rewrites the file."""
    EVENT_LOG.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with EVENT_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line)


def append_evidence(state: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    """Append an evidence event to state and the jsonl. Returns the event with id."""
    ev = dict(event)
    ev.setdefault("id", _event_id())
    ev.setdefault("ts", _utc())
    ev.setdefault("applied_to_live_oracle", False)
    ev.setdefault("authorized", False)
    evidence = list(state.get("evidence") or [])
    evidence.append(ev)
    state["evidence"] = evidence
    if ev.get("event") in ("adopt", "revert", "trial_voided_confound", "trial_inconclusive"):
        state["last_self_change"] = ev
    try:
        append_log(ev)
    except Exception:
        pass
    return ev


# ---------------------------------------------------------------------------
# Knobs: read, set, step
# ---------------------------------------------------------------------------

def _enforce_epsilon_pair(knobs: dict[str, int | float]) -> dict[str, int | float]:
    """perturb_wide_epsilon must be >= perturb_epsilon, still inside bounds."""
    out = dict(knobs)
    eps = float(out.get("perturb_epsilon", KNOB_SPECS["perturb_epsilon"].default))
    wide = float(out.get("perturb_wide_epsilon", KNOB_SPECS["perturb_wide_epsilon"].default))
    if wide < eps:
        # Raise wide to match, clamped to its own hi.
        out["perturb_wide_epsilon"] = clamp("perturb_wide_epsilon", eps)
        # If wide is already at hi and still below eps, lower eps instead.
        if float(out["perturb_wide_epsilon"]) < eps:
            out["perturb_epsilon"] = clamp("perturb_epsilon", out["perturb_wide_epsilon"])
    return out


def active_knob(name: str) -> int | float | None:
    """Live adopted (or in-trial) value, or None to mean 'use the caller's default'.

    Returns None for unknown or invariant names, and None when the live
    value equals the code default and no trial is running on this knob —
    so existing tests that monkeypatch module constants keep working
    unless a real policy override is in effect.
    """
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return None
    except Exception:
        pass
    if is_invariant_name(name) or name not in KNOB_SPECS:
        return None
    try:
        state = load_state()
    except Exception:
        return None
    knobs = state.get("knobs") or {}
    if name not in knobs:
        return None
    value = knobs[name]
    if not in_bounds(name, value):
        return None
    value = _cast(KNOB_SPECS[name], value)
    trial = state.get("trial") or None
    in_trial = bool(trial) and str(trial.get("knob") or "") == name
    if (not in_trial) and value == KNOB_SPECS[name].default:
        return None
    return value


def current_knob(name: str) -> int | float:
    """The live value, falling back to the default. Raises on invariant names."""
    if is_invariant_name(name) or name not in KNOB_SPECS:
        raise ValueError(f"not a tunable knob: {name}")
    if _pinning_active() and is_pinned_knob(name):
        return PINNED_KNOBS[name]
    v = active_knob(name)
    if v is None:
        return KNOB_SPECS[name].default
    return v


def set_knob(name: str, value: Any, *, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Set a knob to a clamped value. Rejects invariant names. Does not save."""
    if is_invariant_name(name) or name not in KNOB_SPECS:
        return {"ok": False, "reason": f"not a tunable knob: {name}", "name": name}
    if is_pinned_knob(name) and value != PINNED_KNOBS[name]:
        return {"ok": False, "reason": "pinned", "name": name, "value": value,
                "pinned": PINNED_KNOBS[name]}
    if not in_bounds(name, value):
        # Still clamp only after confirming it's a real knob; report reject
        # when the raw value is outside, so callers can test enforcement.
        return {
            "ok": False,
            "reason": "out_of_bounds",
            "name": name,
            "value": value,
            "lo": KNOB_SPECS[name].lo,
            "hi": KNOB_SPECS[name].hi,
        }
    st = state if state is not None else load_state()
    knobs = dict(st.get("knobs") or default_knobs())
    knobs[name] = _cast(KNOB_SPECS[name], value)
    knobs = _enforce_epsilon_pair(knobs)
    st["knobs"] = knobs
    return {"ok": True, "name": name, "value": knobs[name], "state": st}


def state_knob(state: dict[str, Any] | None, name: str) -> int | float:
    """The knob value held in ``state`` (in memory), not re-read from disk.

    ``current_knob`` reloads the saved state. Within one cycle, a trial
    that just closed in memory is still open on disk, so a proposal
    stepped from the disk value starts from the stale trial value
    (run 43523388103: 6→8 reverted, then "8→10" opened with the knob
    really at 6). Falls back to ``current_knob`` when the state has no
    legal value.
    """
    if is_invariant_name(name) or name not in KNOB_SPECS:
        raise ValueError(f"not a tunable knob: {name}")
    knobs = (state or {}).get("knobs") or {}
    if name in knobs and in_bounds(name, knobs[name]):
        return _cast(KNOB_SPECS[name], knobs[name])
    return current_knob(name)


def stepped_value(
    name: str,
    direction: str,
    *,
    current: int | float | None = None,
    step_size: float | None = None,
) -> int | float | None:
    """One step up or down, clamped. None if the value would not change."""
    if is_invariant_name(name) or name not in KNOB_SPECS or is_pinned_knob(name):
        return None
    spec = KNOB_SPECS[name]
    cur = current if current is not None else current_knob(name)
    cur = _cast(spec, cur)
    if step_size is None:
        try:
            step_size = float(current_knob("step_size"))
        except Exception:
            step_size = float(KNOB_SPECS["step_size"].default)
    step_size = float(clamp("step_size", step_size))
    span = float(spec.hi) - float(spec.lo)
    raw = step_size * span
    if spec.kind == "int":
        delta = max(1, int(round(raw)))
        nxt = int(cur) + (delta if direction == "up" else -delta)
        nxt = int(clamp(name, nxt))
    else:
        delta = raw
        nxt = float(cur) + (delta if direction == "up" else -delta)
        nxt = float(clamp(name, round(nxt, 4)))
    if nxt == cur:
        return None
    return nxt


# ---------------------------------------------------------------------------
# Metric
# ---------------------------------------------------------------------------

def score_metrics(
    new_oracle_targets: int = 0,
    new_depth: int = 0,
    oracle_pass_delta: int = 0,
) -> float:
    """Fixed formula. Weights are not knobs."""
    return (
        W_TARGETS * int(new_oracle_targets)
        + W_DEPTH * int(new_depth)
        + W_PASSES * int(oracle_pass_delta)
    )


def _pass_total_for(hist: list[dict[str, Any]], cycle_id: str) -> tuple[int | None, int | None]:
    """(this cycle's pass_total, previous cycle's pass_total)."""
    this: int | None = None
    prev: int | None = None
    for row in hist:
        cid = str(row.get("cycle_id") or "")
        total = int(row.get("pass_total") or 0)
        if cid == cycle_id:
            this = total
            break
        prev = total
    return this, prev


def _row_verified_for_metric(row: dict[str, Any], tested_hi: int = 0) -> int:
    """Verified depth of one attempt-log row, for the new_depth metric."""
    try:
        from colony.oeis_conjectures import attempt_row_verified_depth
        return int(attempt_row_verified_depth(row, tested_hi) or 0)
    except Exception:
        if not isinstance(row, dict):
            return 0
        try:
            if "verified_depth" in row:
                return int(row.get("verified_depth") or 0)
        except (TypeError, ValueError):
            return 0
        return 0


def targets_with_new_depth(attempt_log: dict[str, Any] | None, cycle_id: str) -> list[str]:
    """Target ids whose verified depth strictly increased this cycle.

    A ``beyond=true`` same-depth hold (``extended`` 0, ``tested_hi`` unchanged)
    is not included. A first-time search past the published range, with no
    earlier past-b-file hold, is. ``extended > 0`` on a row is a direct
    signal. Order is first-seen in the log.
    """
    cid = str(cycle_id or "")
    if not cid or not isinstance(attempt_log, dict):
        return []
    attempts = list(attempt_log.get("attempts") or [])
    # Running explicit verified max, and whether a prior past-b-file hold exists.
    prior_v: dict[str, int] = {}
    prior_past: set[str] = set()
    counted: dict[str, bool] = {}
    for a in attempts:
        if not isinstance(a, dict):
            continue
        eid = str(a.get("id") or "")
        if not eid:
            continue
        this_cycle = str(a.get("cycle_id") or "") == cid
        try:
            bfile = int(a.get("bfile_hi") or 0)
        except (TypeError, ValueError):
            bfile = 0
        try:
            extended = int(a.get("extended") or 0)
        except (TypeError, ValueError):
            extended = 0
        v = _row_verified_for_metric(a, 0)
        # Post-PR #4 rows have verified_depth or planned; use that v.
        # Legacy rows: do not trust requested depth as verified.
        has_explicit = ("verified_depth" in a) or ("planned" in a)
        if this_cycle:
            advanced = False
            if extended > 0:
                advanced = True
            elif has_explicit:
                prev = prior_v.get(eid, 0)
                if v > prev and v > bfile:
                    if prev > 0:
                        advanced = True
                    elif eid not in prior_past:
                        # First recorded past-b-file hold, no earlier beyond hold.
                        advanced = True
                    # else: a prior beyond-b-file hold exists and this explicit
                    # verified is the first one we see — conservative 0 unless
                    # extended > 0 (already handled) or v > prev (prev is 0,
                    # so only the "not in prior_past" branch counts).
            if advanced and eid not in counted:
                counted[eid] = True
        if has_explicit and v > 0:
            prior_v[eid] = max(prior_v.get(eid, 0), v)
            if v > bfile:
                prior_past.add(eid)
        elif a.get("beyond") and a.get("status") in ("holds_on_range", "holds"):
            prior_past.add(eid)
        elif (not this_cycle) and a.get("beyond"):
            prior_past.add(eid)
    return list(counted)


def count_new_depth(attempt_log: dict[str, Any] | None, cycle_id: str) -> int:
    """Number of targets whose verified depth strictly increased this cycle."""
    return len(targets_with_new_depth(attempt_log, cycle_id))


def rescore_metric_row(
    row: dict[str, Any],
    *,
    attempt_log: dict[str, Any] | None = None,
    stall_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Recompute ``new_depth`` and ``score`` from the attempt log. Other
    fields stay as recorded. Does not rewrite the metrics history.
    """
    out = dict(row)
    cid = str(row.get("cycle_id") or "")
    try:
        if attempt_log is None:
            from colony.oeis_conjectures import load_attempt_log
            log = load_attempt_log()
        else:
            log = attempt_log
        new_depth = count_new_depth(log, cid)
    except Exception:
        new_depth = int(row.get("new_depth") or 0)
    out["new_depth"] = int(new_depth)
    out["score"] = score_metrics(
        int(out.get("new_oracle_targets") or 0),
        int(out["new_depth"]),
        int(out.get("oracle_pass_delta") or 0),
    )
    return out


def reconcile_inflated_trial(
    state: dict[str, Any],
    *,
    attempt_log: dict[str, Any] | None = None,
    cycle_id: str = "",
) -> dict[str, Any]:
    """Honestly correct an in-flight trial whose baseline used the old
    ``beyond=true`` count. Append-only: evidence is appended, metric
    history is not rewritten. The live trial's baseline_score is updated.
    """
    trial = state.get("trial")
    if not isinstance(trial, dict) or trial.get("baseline_corrected"):
        return state
    baseline_rows = list(trial.get("baseline_metrics") or [])
    if not baseline_rows:
        return state
    try:
        if attempt_log is None:
            from colony.oeis_conjectures import load_attempt_log
            log = load_attempt_log()
        else:
            log = attempt_log
    except Exception:
        log = attempt_log or {"attempts": []}
    corrected = [rescore_metric_row(r, attempt_log=log) for r in baseline_rows]
    old_score = float(trial.get("baseline_score") or 0)
    new_score = window_score(corrected)
    old_depths = [int(r.get("new_depth") or 0) for r in baseline_rows]
    new_depths = [int(r.get("new_depth") or 0) for r in corrected]
    if old_score == new_score and old_depths == new_depths:
        return state
    trial = dict(trial)
    trial["baseline_score_original"] = old_score
    trial["baseline_score"] = new_score
    trial["baseline_metrics"] = corrected
    trial["baseline_corrected"] = True
    trial["baseline_correction_reason"] = (
        "new_depth counted same-depth beyond=true holds; "
        "recomputed from tested_hi advances"
    )
    state["trial"] = trial
    ev = append_evidence(state, {
        "event": "trial_baseline_corrected",
        "cycle_id": cycle_id or trial.get("started_cycle"),
        "knob": trial.get("knob"),
        "from": trial.get("from"),
        "to": trial.get("to"),
        "reason": trial.get("baseline_correction_reason"),
        "old_baseline_score": old_score,
        "baseline_score": new_score,
        "old_new_depth": old_depths,
        "new_depth": new_depths,
        "window": trial.get("window"),
        "started_cycle": trial.get("started_cycle"),
    })
    trial["baseline_correction_evidence_id"] = ev.get("id")
    state["trial"] = trial
    return state


def collect_metrics(
    cycle_id: str,
    *,
    stall_state: dict[str, Any] | None = None,
    attempt_log: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Measure this cycle: new Oracle-reaching targets, new depth, pass delta."""
    cid = str(cycle_id or "")
    this_targets: set[str] = set()
    prior_targets: set[str] = set()
    pass_total = 0
    prev_passes = 0
    try:
        if stall_state is None:
            from colony.stall import load_state as load_stall, ORACLE_TURN_OUTCOMES
            st = load_stall()
        else:
            st = stall_state
            from colony.stall import ORACLE_TURN_OUTCOMES
        for row in st.get("targets_tried") or []:
            # Depth-only extensions are counted by new_depth, not as Oracle targets.
            if str(row.get("kind") or "oracle") != "oracle":
                continue
            ids = [str(t) for t in (row.get("targets") or []) if t]
            if str(row.get("cycle_id") or "") == cid:
                this_targets.update(ids)
            elif cid:
                prior_targets.update(ids)
        for t in st.get("turns") or []:
            name = t.get("name")
            if not name or str(t.get("outcome") or "") not in ORACLE_TURN_OUTCOMES:
                continue
            if str(t.get("cycle_id") or "") == cid:
                this_targets.add(str(name))
            elif cid:
                prior_targets.add(str(name))
        hist = list(st.get("pass_history") or [])
        this_p, prev_p = _pass_total_for(hist, cid)
        if this_p is None and hist:
            this_p = int(hist[-1].get("pass_total") or 0)
            prev_p = int(hist[-2].get("pass_total") or 0) if len(hist) > 1 else this_p
        pass_total = int(this_p or 0)
        prev_passes = int(prev_p if prev_p is not None else pass_total)
    except Exception:
        pass

    new_depth = 0
    try:
        if attempt_log is None:
            from colony.oeis_conjectures import load_attempt_log
            log = load_attempt_log()
        else:
            log = attempt_log
        new_depth = count_new_depth(log, cid)
    except Exception:
        pass

    new_oracle_targets = len(this_targets - prior_targets)
    oracle_pass_delta = int(pass_total) - int(prev_passes)
    score = score_metrics(new_oracle_targets, new_depth, oracle_pass_delta)
    return {
        "cycle_id": cid,
        "new_oracle_targets": new_oracle_targets,
        "new_depth": new_depth,
        "oracle_passes": pass_total,
        "oracle_pass_delta": oracle_pass_delta,
        "score": score,
        "ts": _utc(),
    }


def window_score(rows: Iterable[dict[str, Any]]) -> float:
    return float(sum(float(r.get("score") or 0) for r in rows))


SIGNAL_FIELDS = ("score", "new_oracle_targets", "new_depth", "oracle_pass_delta")


def row_has_signal(row: dict[str, Any] | None) -> bool:
    """True if a metric row moved anything the fixed metric measures."""
    if not isinstance(row, dict):
        return False
    for key in SIGNAL_FIELDS:
        try:
            if float(row.get(key) or 0) != 0.0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def window_has_signal(rows: Iterable[dict[str, Any]] | None) -> bool:
    """False for an empty window or one where every row is all-zero (item 58)."""
    return any(row_has_signal(r) for r in list(rows or []))



def _metric_surplus(fresh: dict[str, Any], original: dict[str, Any]) -> dict[str, Any]:
    """Progress in ``fresh`` that was not already in the recorded row."""
    def _int(row: dict[str, Any], key: str) -> int:
        try:
            return int(row.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    targets = max(0, _int(fresh, "new_oracle_targets") - _int(original, "new_oracle_targets"))
    depth = max(0, _int(fresh, "new_depth") - _int(original, "new_depth"))
    delta = max(0, _int(fresh, "oracle_pass_delta") - _int(original, "oracle_pass_delta"))
    return {
        "cycle_id": str(fresh.get("cycle_id") or original.get("cycle_id") or ""),
        "new_oracle_targets": targets,
        "new_depth": depth,
        "oracle_passes": fresh.get("oracle_passes", original.get("oracle_passes")),
        "oracle_pass_delta": delta,
        "score": score_metrics(targets, depth, delta),
        "source": "apply_cycle_surplus",
        "ts": _utc(),
    }


def trial_comparison_score(trial: dict[str, Any] | None) -> float:
    """Six trial-cycle scores plus any post-apply work in the start cycle.

    ``society.run_cycle`` records self-heal metrics during growth, then
    runs OEIS conjecture work under the knobs just applied. Depth
    progress in that later stage of the start cycle is caused by the
    trial and would otherwise be invisible (the baseline row is already
    written). It is added here; it is not a 7th window cycle and is
    not folded into the baseline. The 6-cycle window and the
    strictly-better rule are unchanged.
    """
    if not isinstance(trial, dict):
        return 0.0
    extra = trial.get("apply_cycle_metrics")
    extra_score = float(extra.get("score") or 0) if isinstance(extra, dict) else 0.0
    return window_score(trial.get("trial_metrics") or []) + extra_score


def _trial_signal_rows(trial: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(trial, dict):
        return []
    rows = list(trial.get("trial_metrics") or [])
    extra = trial.get("apply_cycle_metrics")
    if isinstance(extra, dict):
        rows = rows + [extra]
    return rows


# ---------------------------------------------------------------------------
# Diagnosis
# ---------------------------------------------------------------------------

def _distinct_recent_targets(stall_state: dict[str, Any], n_cycles: int = 3) -> tuple[set[str], list[str]]:
    cycles = list(stall_state.get("cycles") or [])
    last = set(cycles[-n_cycles:]) if cycles else set()
    targets: set[str] = set()
    cycle_ids: list[str] = []
    for row in stall_state.get("targets_tried") or []:
        cid = str(row.get("cycle_id") or "")
        if last and cid not in last:
            continue
        if cid and cid not in cycle_ids:
            cycle_ids.append(cid)
        for t in row.get("targets") or []:
            if t:
                targets.add(str(t))
    return targets, cycle_ids


def _is_empty_perturb_pool(
    stall_state: Mapping[str, Any],
    cycle_id: str = "",
    pert: Mapping[str, Any] | None = None,
) -> bool:
    """True while an empty-pool no_candidates condition is live.

    Non-sticky: fires on the exit cycle itself, and afterwards only
    while item 33 still blocks re-entry (same pass total, no eligible
    target). Once a target becomes eligible or passes move, this is
    false even if the last exit_reason is still on disk.
    """
    pert = pert if pert is not None else (stall_state.get("perturb") or {})
    if pert.get("active"):
        return False
    exit_reason = str(pert.get("exit_reason") or "")
    empty_exits = ("no_candidates", "no_eligible", "no_eligible_target", "no eligible target")
    if exit_reason not in empty_exits:
        return False
    # A session that worked targets before running dry is not "empty" on
    # its exit cycle, but once item 33 blocks re-entry (same pass total,
    # no eligible target) the pool is empty all the same. Before this,
    # such a pool never invited supply and the colony idled (Nov 13–14).
    if not list(pert.get("session_targets") or []):
        if not pert.get("session_progress") and str(pert.get("exit_cycle") or "") == str(cycle_id or ""):
            return True
    try:
        from colony.stall import _block_reentry_after_no_candidates
        return bool(_block_reentry_after_no_candidates(dict(stall_state), cycle_id))
    except Exception:
        return False



# PERTURB exits that should invite a new mutation when Oracle passes
# did not rise in the session. no_candidates already has empty_perturb_pool.
ENDED_NO_ORACLE_EXITS = (
    "timeout", "timed_out", "max_cycles",
    "dead_end", "dead_end_turns", "dead_end_streak",
)

# Findings that invite maybe_supply (still 1/cycle, still inside 150).
SUPPLY_FINDINGS = ("empty_perturb_pool", "perturb_ended_no_oracle")


def _session_pass_delta(stall_state: Mapping[str, Any], pert: Mapping[str, Any]) -> int:
    """Oracle pass-total change from session entry to the latest recorded row."""
    hist = list(stall_state.get("pass_history") or [])
    totals: list[tuple[str, int]] = []
    for row in hist:
        if not isinstance(row, Mapping):
            continue
        cid = str(row.get("cycle_id") or "")
        try:
            totals.append((cid, int(row.get("pass_total") or 0)))
        except (TypeError, ValueError):
            continue
    if not totals:
        return 0
    entered = str(pert.get("entered_at") or "")
    start = totals[0][1]
    for cid, total in totals:
        if cid == entered:
            start = total
            break
        # Rows before entry still update the baseline so a late
        # entered_at that we cannot match uses the last pre-entry total.
        start = total
    end = totals[-1][1]
    return int(end) - int(start)


def _session_ended_without_oracle_progress(
    stall_state: Mapping[str, Any],
    cycle_id: str = "",
    pert: Mapping[str, Any] | None = None,
) -> bool:
    """True on the exit cycle of a timeout/dead-end with flat Oracle passes.

    Non-sticky: only the exit cycle itself. A session that already
    raised the pass total is not a supply cue. Depth-only progress
    does not count as Oracle-target progress.
    """
    pert = pert if pert is not None else (stall_state.get("perturb") or {})
    if pert.get("active"):
        return False
    exit_reason = str(pert.get("exit_reason") or "")
    if exit_reason not in ENDED_NO_ORACLE_EXITS:
        return False
    if str(pert.get("exit_cycle") or "") != str(cycle_id or ""):
        return False
    return _session_pass_delta(stall_state, pert) <= 0


def _empty_pool_cap_suggestions() -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Holds sitting at a physical cap, and the knob raises that would free them.

    No sequence ids are hardcoded: the attempt log is the source. A hold
    whose recorded cap has already been raised is omitted (it should
    already be eligible via can_progress_past).
    """
    cap_holds: list[dict[str, Any]] = []
    suggest: list[tuple[str, str]] = []
    try:
        from colony.oeis_conjectures import (
            load_attempt_log, cap_of_row, cap_has_been_raised,
            CAP_TERM, CAP_DIGIT, CAP_TIME, CAP_REF,
        )
        log = load_attempt_log()
        seen_ids: set[str] = set()
        reasons: list[str] = []
        for a in reversed(log.get("attempts") or []):
            if not isinstance(a, dict):
                continue
            if a.get("status") != "holds_on_range":
                continue
            eid = str(a.get("id") or "")
            if eid and eid in seen_ids:
                continue
            reason, val = cap_of_row(a, None)
            if not reason:
                continue
            try:
                if cap_has_been_raised(a, None):
                    continue
            except Exception:
                pass
            if eid:
                seen_ids.add(eid)
            cap_holds.append({
                "id": a.get("id"),
                "anum": a.get("anum"),
                "cap_reason": reason,
                "cap_value": val,
                "verified_depth": a.get("verified_depth") or a.get("depth"),
                "cycle_id": a.get("cycle_id"),
            })
            reasons.append(reason)
            if len(cap_holds) >= 8:
                break
        from colony.oeis_conjectures import knobs_for_cap_reason
        for reason, row in zip(reasons, cap_holds):
            for cap_knob in knobs_for_cap_reason(reason, row=row):
                suggest.append((cap_knob, "up"))
        if CAP_REF in reasons and not suggest:
            suggest.extend([("fast_term_cap", "up"), ("deep_term_cap", "up")])
    except Exception:
        return [], []
    # Dedup suggest, keep order.
    seen_s: set[tuple[str, str]] = set()
    out_s: list[tuple[str, str]] = []
    for p in suggest:
        if p not in seen_s:
            seen_s.add(p)
            out_s.append(p)
    return cap_holds, out_s


def unused_rotation_families() -> list[str]:
    """Closed-set families not recently used, in a stable order.

    The set is hive.ops.KNOWN_FAMILIES. Recently used names come from
    the attempt log and frontier reports when those are available. No
    sequence ids are hardcoded; if every family has been used, the
    full sorted set is returned so a proposer still has a legal pick.
    """
    try:
        from hive.ops import KNOWN_FAMILIES
        known = set(KNOWN_FAMILIES)
    except Exception:
        known = {"collatz", "divisor", "goldbach", "pattern", "subset",
                 "oeis", "erdos", "legendre", "algebraic"}
    used: set[str] = set()
    try:
        from colony.oeis_conjectures import load_attempt_log
        log = load_attempt_log()
        for form in log.get("last_forms") or []:
            f = str(form or "").strip().lower()
            if f in known:
                used.add(f)
        for a in log.get("attempts") or []:
            if not isinstance(a, dict):
                continue
            for key in ("family", "form", "kind"):
                f = str(a.get(key) or "").strip().lower()
                if f in known:
                    used.add(f)
    except Exception:
        pass
    unused = sorted(known - used)
    return unused if unused else sorted(known)


def authored_check_counts() -> dict[str, Any]:
    """How many authored checks exist, against the frozen 150 cap."""
    try:
        from colony.authoring import authored_count, MAX_AUTHORED_TOTAL
        n = int(authored_count())
        cap = int(MAX_AUTHORED_TOTAL)
        return {"n": n, "cap": cap, "room": n < cap}
    except Exception:
        return {"n": 0, "cap": 150, "room": True}


def maybe_supply_oracle_targets(
    cycle_id: str = "",
    *,
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Invite one new Oracle-reaching check when supply is needed.

    Fires on ``empty_perturb_pool`` and on a timeout/dead-end PERTURB
    exit whose session did not raise Oracle passes (depth-only
    progress is not enough). Stays inside ``MAX_AUTHORED_TOTAL`` (150)
    and ``MAX_AUTHORED_PER_CYCLE``. Does not author when the finding
    is absent or the cap is full. Prefers ``target_generator.author_targets``
    (mutated held claims, still Oracle-reaching even when the lemma
    score is saturated) and falls back to ``author_checks``. Neither
    path names sequences by hand. Disabled on the control arm through
    the generator and authoring hooks.
    """
    found = list(findings or [])
    if not any(str(f.get("kind") or "") in SUPPLY_FINDINGS for f in found):
        return {"invited": False, "authored": [], "reason": "no_finding"}
    try:
        from colony.authoring import author_checks, authored_count, MAX_AUTHORED_TOTAL, MAX_AUTHORED_PER_CYCLE
    except Exception as exc:  # noqa: BLE001
        return {"invited": False, "authored": [], "reason": f"authoring_unavailable:{type(exc).__name__}"}
    n = int(authored_count())
    cap = int(MAX_AUTHORED_TOTAL)
    if n >= cap:
        return {"invited": False, "authored": [], "reason": "at_authored_cap", "n": n, "cap": cap}
    # Phase 1 generator first: new Oracle-reaching mutations, independent
    # of lemma-score saturation (author_checks returns [] when the hard
    # component is already pinned). The 150 cap still binds.
    try:
        from colony.target_generator import author_targets
        generated = author_targets(
            max_new=min(1, int(MAX_AUTHORED_PER_CYCLE)),
            cycle_id=cycle_id,
            write=True,
        )
    except Exception as exc:  # noqa: BLE001
        generated = []
        gen_reason = f"generate_error:{type(exc).__name__}"
    else:
        gen_reason = ""
    try:
        from colony.target_generator import last_supply
        gen_supply = last_supply()
    except Exception:  # noqa: BLE001
        gen_supply = {}
    if generated:
        return {
            "invited": True,
            "authored": list(generated),
            "reason": "generated",
            "n": n,
            "cap": cap,
            "generator_supply": gen_supply,
        }
    try:
        rows = author_checks(max_new=min(1, int(MAX_AUTHORED_PER_CYCLE)), cycle_id=cycle_id, write=True)
    except Exception as exc:  # noqa: BLE001
        return {"invited": True, "authored": [], "reason": f"author_error:{type(exc).__name__}", "n": n, "cap": cap,
                "generate_reason": gen_reason, "generator_supply": gen_supply}
    return {
        "invited": True,
        "authored": list(rows or []),
        "reason": "authored" if rows else (gen_reason or "no_candidate"),
        "n": n,
        "cap": cap,
        "generator_supply": gen_supply,
    }


def diagnose(
    cycle_id: str = "",
    *,
    stall_state: dict[str, Any] | None = None,
    heal_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return findings with evidence. No hardcoded sequence ids."""
    findings: list[dict[str, Any]] = []
    try:
        st = stall_state if stall_state is not None else __import__(
            "colony.stall", fromlist=["load_state"]
        ).load_state()
    except Exception:
        st = {}
    hs = heal_state if heal_state is not None else load_state()

    targets, target_cycles = _distinct_recent_targets(st, 3)
    tried_rows = [r for r in (st.get("targets_tried") or []) if r.get("targets")]
    if tried_rows and target_cycles and len(targets) <= 1 and len(target_cycles) >= 2:
        findings.append({
            "kind": "repeated_targets",
            "evidence": {
                "distinct_targets_last_3": len(targets),
                "cycles_with_tries": target_cycles[-3:],
                "targets": sorted(targets)[:8],
            },
        })

    pert = st.get("perturb") or {}
    exit_reason = str(pert.get("exit_reason") or "")
    no_progress_exits = ("timeout", "timed_out", "max_cycles", "no_candidates", "no_eligible", "no_eligible_target")
    empty_exits = ("no_candidates", "no_eligible", "no_eligible_target", "no eligible target")
    session_targets = list(pert.get("session_targets") or [])
    if (not pert.get("active")) and _is_empty_perturb_pool(st, cycle_id, pert):
        cap_holds, cap_suggest = _empty_pool_cap_suggestions()
        unused = unused_rotation_families()
        room = authored_check_counts()
        findings.append({
            "kind": "empty_perturb_pool",
            "evidence": {
                "exit_reason": exit_reason,
                "exit_cycle": pert.get("exit_cycle"),
                "session_targets": session_targets[:8],
                "timeout_count": pert.get("timeout_count"),
                "no_candidates_pass_total": pert.get("no_candidates_pass_total"),
                "cap_holds": cap_holds,
                "suggest": cap_suggest,
                "unused_families": unused,
                "authoring_room": room.get("room"),
                "authored_count": room.get("n"),
                "authored_cap": room.get("cap"),
            },
            "suggest": cap_suggest,
        })
    elif (
        (not pert.get("active"))
        and exit_reason in no_progress_exits
        and not pert.get("session_progress")
        and not (exit_reason in empty_exits and not session_targets)
    ):
        # Spent-picks or timeout sessions: not an empty pool.
        # Empty no_candidates sessions that are no longer blocking are
        # not restated as no_progress_perturb (that finding is what
        # used to keep proposing the already-held skip).
        findings.append({
            "kind": "no_progress_perturb",
            "evidence": {
                "exit_reason": exit_reason,
                "exit_cycle": pert.get("exit_cycle"),
                "session_targets": session_targets[:8],
                "timeout_count": pert.get("timeout_count"),
            },
        })
    if _session_ended_without_oracle_progress(st, cycle_id, pert):
        room = authored_check_counts()
        findings.append({
            "kind": "perturb_ended_no_oracle",
            "evidence": {
                "exit_reason": exit_reason,
                "exit_cycle": pert.get("exit_cycle"),
                "entered_at": pert.get("entered_at"),
                "session_targets": session_targets[:8],
                "session_progress": pert.get("session_progress"),
                "oracle_pass_delta": _session_pass_delta(st, pert),
                "timeout_count": pert.get("timeout_count"),
                "authoring_room": room.get("room"),
                "authored_count": room.get("n"),
                "authored_cap": room.get("cap"),
            },
        })

    # Immediate re-entry: a no-progress timeout, then PERTURB is already
    # active again with no cooldown remaining.
    try:
        from colony.stall import perturb_cooldown_remaining, in_perturb_cooldown
        cooldown = perturb_cooldown_remaining(cycle_id, st)
    except Exception:
        cooldown = int(pert.get("cooldown_until") or -1)
        cooldown = 0 if cooldown < 0 else cooldown
        in_perturb_cooldown = lambda *a, **k: False  # noqa: E731
    if (
        pert.get("active")
        and not in_perturb_cooldown(cycle_id, st)
        and int(pert.get("timeout_count") or 0) >= 1
        and str(pert.get("entered_at") or "") != str(pert.get("last_timeout_cycle") or "")
        and str(pert.get("reason") or "")
    ):
        # Only flag when the last exit was a no-progress timeout and we
        # entered again quickly. If a cooldown is running, this is fine.
        last_exit = str(pert.get("exit_reason") or "")
        if last_exit in ("timeout", "timed_out", "max_cycles", "no_candidates", "no_eligible", "no_eligible_target", "") and cooldown == 0:
            # Entered this cycle or last, after a timeout. Look at cycles.
            cycles = list(st.get("cycles") or [])
            entered = str(pert.get("entered_at") or "")
            timed = str(pert.get("last_timeout_cycle") or "")
            if entered and timed and entered in cycles and timed in cycles:
                if cycles.index(entered) - cycles.index(timed) <= 2:
                    findings.append({
                        "kind": "immediate_reentry",
                        "evidence": {
                            "entered_at": entered,
                            "last_timeout_cycle": timed,
                            "cooldown_remaining": cooldown,
                        },
                    })

    turns = list(st.get("turns") or [])
    cycles = list(st.get("cycles") or [])
    try:
        from colony.stall import DEAD_END_OUTCOMES
    except Exception:
        DEAD_END_OUTCOMES = frozenset({"block", "skip", "identical_kill"})
    dead_n = int(current_knob("stall_dead_end_cycles"))
    observed = [c for c in cycles if any(t.get("cycle_id") == c for t in turns)]
    if len(observed) >= dead_n:
        tail = observed[-dead_n:]
        all_dead = True
        for cid in tail:
            outcomes = [str(t.get("outcome") or "") for t in turns if t.get("cycle_id") == cid]
            if not outcomes or any(o not in DEAD_END_OUTCOMES for o in outcomes):
                all_dead = False
                break
        if all_dead:
            findings.append({
                "kind": "dead_end_streak",
                "evidence": {"cycles": tail, "window": dead_n},
            })

    stall_cycles = int(st.get("stall_cycles") or 0)
    stall_n = int(current_knob("stall_cycles"))
    if stall_cycles >= stall_n:
        findings.append({
            "kind": "flat_passes",
            "evidence": {"stall_cycles": stall_cycles, "threshold": stall_n},
        })

    evidence = list(hs.get("evidence") or [])
    closes = [e for e in evidence if e.get("event") in ("adopt", "revert")]
    if fair_turns_enabled():
        # Item 114: a tie is no evidence that the step is wrong; it does not feed the finding.
        # Nor does a revert of a trial this finding itself opened (it fed itself: 24 trials
        # Nov 18-19 cycled step_size / evaluation_window on its own reverts).
        closes = [e for e in closes if not is_tie_revert(e)
                  and not (e.get("event") == "revert" and str(e.get("finding_reason") or e.get("trial_reason")
                                                             or e.get("reason") or "") == "high_revert_rate")]
    recent = closes[-6:]
    reverts = [e for e in recent if e.get("event") == "revert"]
    if len(recent) >= 3 and len(reverts) >= 2 and len(reverts) >= (len(recent) + 1) // 2:
        findings.append({
            "kind": "high_revert_rate",
            "evidence": {
                "recent_trials": len(recent),
                "reverts": len(reverts),
            },
        })

    # Physical evaluator cap: a recent same-depth hold at a term/digit/time
    # /ref ceiling. Suggest raising the binding cap (self-heal knobs).
    try:
        from colony.oeis_conjectures import load_attempt_log, cap_of_row, CAP_TERM, CAP_DIGIT, CAP_TIME, CAP_REF
        log = load_attempt_log()
        cap_rows = []
        for a in reversed(log.get("attempts") or []):
            if not isinstance(a, dict):
                continue
            if a.get("status") != "holds_on_range":
                continue
            reason, val = cap_of_row(a, None)
            if not reason:
                continue
            try:
                ext = int(a.get("extended") or 0)
            except (TypeError, ValueError):
                ext = 0
            if ext > 0:
                continue
            cap_rows.append({
                "id": a.get("id"),
                "anum": a.get("anum"),
                "cap_reason": reason,
                "cap_value": val,
                "verified_depth": a.get("verified_depth") or a.get("depth"),
                "cycle_id": a.get("cycle_id"),
            })
            if len(cap_rows) >= 3:
                break
        if cap_rows:
            reasons = [r["cap_reason"] for r in cap_rows]
            suggest: list[tuple[str, str]] = []
            from colony.oeis_conjectures import knobs_for_cap_reason
            for reason, row in zip(reasons, cap_rows):
                for cap_knob in knobs_for_cap_reason(reason, row=row):
                    suggest.append((cap_knob, "up"))
            findings.append({
                "kind": "depth_at_physical_cap",
                "evidence": {
                    "recent": cap_rows[:3],
                    "suggest": suggest,
                },
                "suggest": suggest,
            })
    except Exception:
        pass

    return findings


# ---------------------------------------------------------------------------
# Replay (conservative) and trial lifecycle
# ---------------------------------------------------------------------------

def replay_proposal(
    knob: str,
    old: Any,
    new: Any,
    *,
    direction: str,
    evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Reject only when prior evidence already shows this change failed.

    Faithful resimulation of epsilon-greedy draws is not possible from
    the logs alone, so this does not invent a simulated score. The
    online A/B trial is the real evaluation.
    """
    if is_invariant_name(knob) or knob not in KNOB_SPECS:
        return {"accepted": False, "reasons": ["not a tunable knob"], "simulated": False}
    if not in_bounds(knob, new):
        return {"accepted": False, "reasons": ["out_of_bounds"], "simulated": False}
    ev = evidence if evidence is not None else (load_state().get("evidence") or [])
    reasons: list[str] = []
    for e in ev:
        if e.get("event") != "revert":
            continue
        if str(e.get("knob") or "") != knob:
            continue
        # Same direction and same target, or same from→to.
        same_pair = (e.get("from") == old and e.get("to") == new)
        same_dir = str(e.get("direction") or "") == direction
        if same_pair:
            reasons.append("already_reverted_same_change")
            break
        if same_dir:
            reasons.append("recent_revert_same_direction")
            # Keep looking for an exact pair; one same-direction revert
            # in the whole history is enough to skip this direction
            # until the cooldown on knob_last_trial expires — handled
            # by propose_trial. Here we only hard-reject exact repeats.
            continue
    if "already_reverted_same_change" in reasons:
        return {
            "accepted": False,
            "reasons": ["already_reverted_same_change"],
            "simulated": True,
            "note": "this exact from→to was already trialled and reverted",
        }
    return {
        "accepted": True,
        "reasons": [],
        "simulated": False,
        "note": "online trial will decide",
    }


def tie_cooldown_cycles(state: Mapping[str, Any]) -> int:
    try:
        w = int(state_knob(dict(state), "evaluation_window"))
    except Exception:  # noqa: BLE001
        w = 6
    return TIE_COOLDOWN_WINDOWS * max(1, w)


def tie_cooldown(state: Mapping[str, Any], knob: str, direction: str) -> dict[str, Any] | None:
    """Active tie cooldown for (knob, direction), or None.

    Counts tie reverts of this (knob, direction) since its last adopt, among
    events still in the remembered cycle list (older ones have long expired).
    With TIE_REVERTS_FOR_COOLDOWN or more, the cooldown runs from the latest.
    """
    ties: list[int] = []
    for e in (state.get("evidence") or []):
        if not isinstance(e, Mapping) or e.get("event") not in ("revert", "adopt"):
            continue
        if str(e.get("knob") or "") != knob or str(e.get("direction") or "") != direction:
            continue
        if e.get("event") == "adopt":
            ties = []
            continue
        if not is_tie_revert(e):
            continue
        idx = e.get("closed_index")
        idx = int(idx) if isinstance(idx, int) else _cycle_index_of(state, e.get("cycle_id"))
        if idx is not None:
            ties.append(idx)
    if len(ties) < TIE_REVERTS_FOR_COOLDOWN:
        return None
    last = max(ties)
    n = tie_cooldown_cycles(state)
    since = int(state.get("cycle_index") or 0) - last
    if since >= n:
        return None
    return {"knob": knob, "direction": direction, "tie_reverts": len(ties), "since": since,
            "cooldown": n, "until_index": last + n}


def _others_waiting(state: Mapping[str, Any]) -> list[str]:
    """Item 114: other experiment slots that were held off by self-heal and still want a turn."""
    out: list[str] = []
    try:
        import hive.swarm as _sw
        hs = json.loads(Path(_sw.STATE_PATH).read_text(encoding="utf-8"))
        if isinstance(hs, dict) and isinstance(hs.get("pending_apply"), dict) and hs["pending_apply"] \
                and not hs.get("trial"):
            out.append("hive_pending_apply")
    except Exception:  # noqa: BLE001
        pass
    try:
        from colony import self_build as _sb
        bs = _sb.load_state()
        skip = bs.get("last_skip") if isinstance(bs.get("last_skip"), dict) else {}
        started = str(state.get("fair_last_trial_started") or "")
        sc = str(skip.get("cycle_id") or "")
        if (not bs.get("trial") and "self_heal" in str(skip.get("reason") or "")
                and started and sc >= started and str(bs.get("last_propose_cycle") or "") < sc):
            out.append("self_build_refused")
    except Exception:  # noqa: BLE001
        pass
    return out


def fair_turn_yield(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """Item 114: self-heal yields the reservation after closing a trial while another slot waits.

    Bounded: at most FAIR_YIELD_WINDOWS evaluation windows after the close,
    then self-heal may propose again (rotation, not starvation either way).
    """
    if not fair_turns_enabled():
        return None
    closed = state.get("fair_last_close_index")
    if closed is None:
        return None
    try:
        window = int(state_knob(dict(state), "evaluation_window"))
    except Exception:  # noqa: BLE001
        window = 6
    since = int(state.get("cycle_index") or 0) - int(closed)
    limit = FAIR_YIELD_WINDOWS * max(1, window)
    if since >= limit:
        return None
    waiting = _others_waiting(state)
    if not waiting:
        return None
    return {"reason": "fair_turn_yield", "waiting": waiting, "since_close": since, "limit": limit}


def _cap_raise_blocked(state: dict[str, Any], knob: str) -> str | None:
    """Same cap cannot rise again until the last adopt's depth has an Oracle pass.

    No gate is loosened. Fail-open if the Oracle log cannot be read.
    """
    if knob not in CAP_KNOBS:
        return None
    rec = (state.get("cap_adopt") or {}).get(knob)
    if not isinstance(rec, dict):
        return None
    try:
        from colony.oracle import counts
        now = int(counts().get("passes") or 0)
    except Exception:
        return None
    if now <= int(rec.get("oracle_passes") or 0):
        return "cap_awaiting_oracle"
    return None


def _knob_on_cooldown(state: dict[str, Any], knob: str, direction: str) -> bool:
    if fair_turns_enabled() and tie_cooldown(state, knob, direction) is not None:
        return True
    last = (state.get("knob_last_trial") or {}).get(knob) or {}
    if not last:
        return False
    if str(last.get("direction") or "") != direction:
        return False
    last_idx = int(last.get("cycle_index") or -10**9)
    # A revert restarts the cooldown, so a knob is not re-tried in the
    # same direction the moment its trial closes.
    closed = last.get("closed_index")
    if closed is not None:
        last_idx = max(last_idx, int(closed))
    return (int(state.get("cycle_index") or 0) - last_idx) < KNOB_RETRY_COOLDOWN


def _record_trial_skip(
    state: dict[str, Any],
    cycle_id: str,
    reason: str,
    findings: list[dict[str, Any]],
    window_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Remember why no trial opened. One evidence event per skip episode."""
    prev = state.get("trial_skip") if isinstance(state.get("trial_skip"), dict) else None
    kinds = sorted({str(f.get("kind") or "") for f in findings if f.get("kind")})
    if prev and prev.get("reason") == reason:
        prev = dict(prev)
        if prev.get("last_cycle") != cycle_id:
            prev["count"] = int(prev.get("count") or 0) + 1
        prev["last_cycle"] = cycle_id
        prev["findings"] = kinds
        state["trial_skip"] = prev
        return prev
    rec = {
        "reason": reason,
        "first_cycle": cycle_id,
        "last_cycle": cycle_id,
        "count": 1,
        "findings": kinds,
        "window": len(window_rows),
        "window_cycles": [str(r.get("cycle_id") or "") for r in window_rows],
    }
    ev = append_evidence(state, {
        "event": "trial_skipped",
        "cycle_id": cycle_id,
        "reason": reason,
        "findings": kinds,
        "window": len(window_rows),
        "window_cycles": rec["window_cycles"],
    })
    rec["evidence_id"] = ev.get("id")
    state["trial_skip"] = rec
    return rec


# Cap knobs whose effect on eligibility can be predicted read-only.
CAP_KNOBS = ("gf_term_cap", "deep_term_cap", "fast_term_cap", "deep_digits", "deep_seconds")


def eligible_target_ids(stall_state: dict[str, Any] | None = None) -> set[str]:
    """Ids of real targets that can still progress (same pool PERTURB uses)."""
    try:
        import colony.stall as _stall
        st = stall_state if stall_state is not None else _stall.load_state()
        excluded = {str(x) for x in ((st.get("perturb") or {}).get("exclude_targets") or []) if x}
        return {
            str(c.get("id")) for c in _stall.oracle_reachable_alternatives(st)
            if c.get("can_progress") and c.get("id") and str(c.get("id")) not in excluded
        }
    except Exception:
        return set()



def _predicted_target_fits_knob(
    tid: str,
    knob: str,
    *,
    attempt_log: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
) -> bool:
    """True when this target has no binding cap, or its cap_reason matches knob.

    Item 74: the binding cap is recomputed under the CURRENT knob values,
    ignoring attempt rows recorded under other knob values, and a target
    retired as compute_bound is not predicted at all (self-mod arm only).
    """
    try:
        from colony.arm import self_mod_enabled
        item74 = bool(self_mod_enabled())
    except Exception:
        item74 = True
    if item74:
        try:
            from colony.self_heal_coupled import compute_bound, prediction_fits
            st = state if state is not None else load_state()
            if compute_bound(st, str(tid)):
                return False
            fits = prediction_fits(str(tid), knob, dict(st.get("knobs") or {}), attempt_log=attempt_log)
            if fits is not None:
                return bool(fits)
        except Exception:
            pass
    try:
        from colony.oeis_conjectures import (
            load_attempt_log, cap_of_row, knobs_for_cap_reason, _last_attempt_row,
        )
        log = attempt_log if attempt_log is not None else load_attempt_log()
        row = _last_attempt_row(str(tid), log)
        if not isinstance(row, dict):
            return True
        reason, _val = cap_of_row(row, None)
        if not reason:
            return True
        return knob in knobs_for_cap_reason(reason, row=row)
    except Exception:
        return True


def predicted_new_targets(
    knob: str,
    value: Any,
    *,
    stall_state: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
) -> list[str]:
    """Targets that would become eligible only if ``knob`` were ``value``.

    Read-only counterfactual for cap knobs (term/digit/time caps). Other
    knobs have no honest predictor and return []. Nothing is written.
    """
    if knob not in CAP_KNOBS or knob not in KNOB_SPECS:
        return []
    try:
        from colony.oeis_conjectures import cap_override
    except Exception:
        return []
    before = eligible_target_ids(stall_state)
    try:
        with cap_override(knob, value):
            after = eligible_target_ids(stall_state)
    except Exception:
        return []
    # Item 63: only credit targets whose recorded cap_reason is bound
    # by this knob family. A term-cap raise must not list a hold that
    # actually sat at a digit or time ceiling (and vice versa).
    return [tid for tid in sorted(after - before) if _predicted_target_fits_knob(tid, knob, state=state)]


def cap_frontier_values(knob: str, *, attempt_log: dict[str, Any] | None = None) -> list[int]:
    """Item 67: recorded term caps that bound a target's last attempt, for this knob.

    Read-only. Each value is the cap a target's latest hold actually hit
    (its live frontier), for targets whose cap_reason binds ``knob``
    (item 63). Only term-cap knobs have values in knob units.
    """
    try:
        from colony.oeis_conjectures import (
            TERM_CAP_KNOBS, load_attempt_log, cap_of_row, knobs_for_cap_reason, _last_attempt_row,
        )
    except Exception:
        return []
    if knob not in TERM_CAP_KNOBS:
        return []
    try:
        log = attempt_log if attempt_log is not None else load_attempt_log()
    except Exception:
        return []
    seen: set[str] = set()
    out: set[int] = set()
    for row in list(log.get("attempts") or []):
        tid = str((row or {}).get("id") or "")
        if not tid or tid in seen:
            continue
        seen.add(tid)
        last = _last_attempt_row(tid, log)
        if not isinstance(last, dict):
            continue
        try:
            reason, val = cap_of_row(last, None)
            if not reason or val is None or knob not in knobs_for_cap_reason(reason, row=last):
                continue
            out.add(int(val))
        except Exception:
            continue
    return sorted(out)


FRONTIER_MAX_PROBES = 8


def frontier_cap_value(
    knob: str,
    direction: str,
    *,
    current: int | float | None = None,
    step_size: float | None = None,
    attempt_log: dict[str, Any] | None = None,
) -> int | float | None:
    """Item 67: a cap-knob step taken from the live frontier, within bounds.

    The plain step from the current value is kept when the read-only
    predictor says it binds a target. Otherwise, for a term-cap raise,
    step from each recorded bound cap above the current value (smallest
    first) and return the first value that binds a target. Falls back
    to the plain step. Bounds come from KNOB_SPECS via stepped_value
    (clamped). The control arm keeps the plain step.
    """
    plain = stepped_value(knob, direction, current=current, step_size=step_size)
    if direction != "up" or knob not in CAP_KNOBS:
        return plain
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return plain
    except Exception:
        pass
    cur = current if current is not None else current_knob(knob)
    if plain is not None and predicted_new_targets(knob, plain):
        return plain
    probes = 0
    for base in cap_frontier_values(knob, attempt_log=attempt_log):
        if float(base) < float(cur):
            continue
        nxt = stepped_value(knob, "up", current=base, step_size=step_size)
        if nxt is None or (plain is not None and float(nxt) <= float(plain)):
            continue
        probes += 1
        if predicted_new_targets(knob, nxt):
            return nxt
        if probes >= FRONTIER_MAX_PROBES:
            break
    return plain


def cap_retire_key(knob: str) -> str:
    """Item 67: digest of the state a cap action was checked against.

    Current knob value plus the bound targets' recorded frontier caps.
    When either moves, a retired action becomes eligible again.
    """
    import hashlib
    try:
        cur = current_knob(knob)
    except Exception:
        cur = None
    payload = json.dumps({"knob": knob, "current": cur, "frontier": cap_frontier_values(knob)}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def cap_knobs_exhausted(state: dict[str, Any] | None = None) -> bool:
    """Item 67: no cap knob can bind any target at any allowed frontier step."""
    st = state if state is not None else load_state()
    step = float(state_knob(st, "step_size"))
    for knob in CAP_KNOBS:
        if knob not in KNOB_SPECS:
            continue
        try:
            nv = frontier_cap_value(knob, "up", current=state_knob(st, knob), step_size=step)
            if nv is not None and predicted_new_targets(knob, nv):
                return False
        except Exception:
            return False
    return True


# Knob groups a caps-exhausted fall-through never touches (window and
# step governance stay as they are).
FALLTHROUGH_EXCLUDED_GROUPS = ("meta", "caps")


def _fallthrough_already_failed(state: dict[str, Any], knob: str, value: Any) -> bool:
    """A caps-exhausted fall-through on this knob and value already ended without credit."""
    for e in reversed(list(state.get("evidence") or [])):
        if not isinstance(e, dict) or e.get("event") not in ("trial_inconclusive", "revert"):
            continue
        if not e.get("fallthrough") or str(e.get("knob") or "") != knob:
            continue
        try:
            if float(e.get("from")) == float(value):
                return True
        except (TypeError, ValueError):
            continue
    return False


def _exploration_already_failed(state: dict[str, Any], knob: str, value: Any, predicted: list[str]) -> bool:
    """Same knob, value and predicted targets already ended without credit."""
    for e in reversed(list(state.get("evidence") or [])):
        if not isinstance(e, dict) or e.get("event") not in ("trial_inconclusive", "revert"):
            continue
        if not e.get("exploratory") or str(e.get("knob") or "") != knob:
            continue
        try:
            same_to = float(e.get("from")) == float(value)  # close events leave the trial value
        except (TypeError, ValueError):
            same_to = False
        if same_to and sorted(e.get("predicted_targets") or []) == sorted(predicted):
            return True
    return False


def attributable_progress(trial: dict[str, Any], *, attempt_log: dict[str, Any] | None = None,
                          stall_state: dict[str, Any] | None = None) -> list[str]:
    """Predicted targets that actually progressed during the trial cycles.

    Only work the change itself made possible counts, so supply or
    other concurrent work cannot be credited to an exploratory knob.
    """
    predicted = {str(x) for x in (trial.get("predicted_targets") or []) if x}
    if not predicted:
        return []
    cycles = [str(r.get("cycle_id") or "") for r in (trial.get("trial_metrics") or []) if r.get("cycle_id")]
    if isinstance(trial.get("apply_cycle_metrics"), dict):
        start = str(
            trial.get("started_cycle")
            or (trial.get("apply_cycle_metrics") or {}).get("cycle_id")
            or ""
        )
        if start and start not in cycles:
            cycles.append(start)
    hit: set[str] = set()
    try:
        if attempt_log is None:
            from colony.oeis_conjectures import load_attempt_log
            attempt_log = load_attempt_log()
        for cid in cycles:
            hit.update(str(t) for t in targets_with_new_depth(attempt_log, cid))
    except Exception:
        pass
    try:
        if stall_state is None:
            from colony.stall import load_state as _ls
            stall_state = _ls()
        from colony.stall import ORACLE_TURN_OUTCOMES
        for t in stall_state.get("turns") or []:
            if str(t.get("cycle_id") or "") in cycles and str(t.get("outcome") or "") in ORACLE_TURN_OUTCOMES:
                hit.add(str(t.get("name") or ""))
    except Exception:
        pass
    return sorted(hit & predicted)


def learned_move_rates(state: Mapping[str, Any] | dict[str, Any]) -> dict[tuple[str, str], float]:
    """Item 87: Laplace keep rate (adopts+1)/(adopts+reverts+2) per (knob, direction) from evidence.

    Inconclusive and voided trials carry no evidence either way. Self-mod arm only (control: {}).
    """
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return {}
    except Exception:  # noqa: BLE001
        return {}
    counts: dict[tuple[str, str], list[int]] = {}
    for e in state.get("evidence") or []:
        if not isinstance(e, dict) or e.get("event") not in ("adopt", "revert"):
            continue
        key = (str(e.get("knob") or ""), str(e.get("direction") or ""))
        c = counts.setdefault(key, [0, 0])
        c[0 if e["event"] == "adopt" else 1] += 1
    return {k: (a + 1.0) / (a + r + 2.0) for k, (a, r) in counts.items()}


def propose_trial(
    findings: list[dict[str, Any]],
    *,
    state: dict[str, Any] | None = None,
    cycle_id: str = "",
) -> dict[str, Any] | None:
    """Pick at most one legal knob change from the findings."""
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return None
    except Exception:
        pass
    st = state if state is not None else load_state()
    if st.get("trial"):
        return None
    window = int(state_knob(st, "evaluation_window"))
    metrics = list(st.get("metrics") or [])
    if len(metrics) < window:
        return None
    # A baseline that spans a code or non-trial cap change is not a fair
    # comparison. An in-flight or just-closed trial knob is excluded,
    # matching trial_fingerprint_mismatch, so a self-heal trial does not
    # starve the next one of a baseline.
    window_rows = metrics[-window:]
    if baseline_environment_confounded(window_rows, state=st):
        return None
    # Item 58: a window with no signal cannot show "strictly better" in
    # either direction, so a trial would only burn cycles and log a
    # false negative. Record the skip and wait for a cycle with signal.
    # An exploratory trial is the one exception: a cap change that a
    # read-only counterfactual shows makes new real targets eligible.
    # It is credited only for progress on those targets (attribution),
    # adopt still needs strictly better, and zero-vs-zero is inconclusive.
    no_signal = bool(findings) and not window_has_signal([rescore_metric_row(r) for r in window_rows])
    explore_checked: list[dict[str, Any]] = []
    tried: set[tuple[str, str]] = set()
    # Candidates in finding order, then those whose change is predicted
    # (read-only) to make new real targets eligible are tried first: a
    # change with a mechanism for new work is the one that can win.
    ordered: list[tuple[dict[str, Any], str, str]] = []
    for finding in findings:
        kind = str(finding.get("kind") or "")
        suggested = list(finding.get("suggest") or [])
        pairs = suggested + [p for p in DIAGNOSIS_SUGGESTIONS.get(kind, []) if p not in suggested]
        for knob, direction in pairs:
            ordered.append((finding, knob, direction))
    predicted_cache: dict[tuple[str, str], list[str]] = {}

    def _pred(knob: str, direction: str) -> list[str]:
        key = (knob, direction)
        if key not in predicted_cache:
            predicted_cache[key] = []
            if knob in CAP_KNOBS and not _knob_on_cooldown(st, knob, direction):
                try:
                    nv = frontier_cap_value(knob, direction, current=state_knob(st, knob),
                                            step_size=float(state_knob(st, "step_size")))
                    if nv is not None:
                        predicted_cache[key] = predicted_new_targets(knob, nv, state=st)
                except Exception:
                    predicted_cache[key] = []
        return predicted_cache[key]

    # Item 72: a knob already climbed >=2 adopts in a row on the same
    # targets with Oracle passes flat goes behind every other candidate.
    from colony.self_heal_ladder import ladder_state as _ladder_state

    def _ladder(knob: str, direction: str) -> int:
        preds = _pred(knob, direction)
        return 1 if preds and _ladder_state(st, knob, preds)["active"] else 0

    # Item 70 (a): broader predicted sets first; after an adopt scored on a single
    # target, a candidate that again names only that target goes behind the rest.
    last_single = _last_adopt_single_target(st)

    def _narrow(knob: str, direction: str) -> int:
        preds = _pred(knob, direction)
        return 1 if preds and last_single and set(preds) <= last_single else 0

    # Item 89: within a tier, a (knob, direction) that already reverted sorts after one that has not.
    try:
        from colony.failure_modes import heal_repeat_failures, live as _fm_live, load as _fm_load
        _fm_rows = _fm_load() if _fm_live() else []
    except Exception:  # noqa: BLE001
        _fm_rows = []

    def _fails(knob: str, direction: str) -> int:
        if not _fm_rows:
            return 0
        return heal_repeat_failures(knob, direction, _fm_rows)

    # Item 87: then by the (knob, direction) keep rate learned from past adopts / reverts.
    _learned = learned_move_rates(st)

    def _rate(knob: str, direction: str) -> float:
        return _learned.get((knob, direction), 0.5)

    ordered.sort(key=lambda c: (_ladder(c[1], c[2]), 0 if _pred(c[1], c[2]) else 1,
                                _narrow(c[1], c[2]), _fails(c[1], c[2]), -_rate(c[1], c[2]),
                                -len(_pred(c[1], c[2]))))
    exhausted_cache: list[bool] = []
    # The fall-through applies only when a cap raise was the diagnosed
    # remedy (a cap finding is present) and no cap can bind a target.
    has_cap_candidate = any(k in CAP_KNOBS for _f, k, _d in ordered)

    # Item 74: a target that flipped between two binding caps gets one
    # coupled trial raising both knobs (or is retired as compute_bound).
    if has_cap_candidate:
        # Item 77: co-binding caps. When every single cap raise gains a
        # negligible amount for a recent target, one coupled trial over the
        # caps that bind together (term cap + deep_digits [+ deep_seconds]).
        coupled = _cobind_candidate(st, ordered, _pred, cycle_id)
        if coupled is None:
            coupled = _coupled_candidate(st, ordered, _pred, cycle_id)
            # Item 78: the item-74/76 coupled form also passes the cobind check.
            gate = _cobind_gate(st, coupled) if coupled is not None else None
            if gate is not None:
                explore_checked.append({"knob": coupled["knob"], "to": coupled["to"],
                                        "coupled": (coupled.get("coupled") or {}).get("knob"),
                                        "predicted": list(coupled.get("predicted_targets") or [])[:8], **gate})
                coupled = None
        if coupled is not None:
            baseline_rows = [rescore_metric_row(r) for r in metrics[-window:]]
            cap_finding = next((f for f, k, _d in ordered if k in CAP_KNOBS), {})
            return {
                **coupled,
                "baseline_signal": not no_signal,
                "reason": str(cap_finding.get("kind") or "depth_at_physical_cap"),
                "finding": cap_finding,
                "replay": {"accepted": True, "reasons": [], "simulated": False,
                           "note": "coupled trial; online trial will decide"},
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
            }

    def _caps_exhausted() -> bool:
        if not exhausted_cache:
            try:
                exhausted_cache.append(bool(cap_knobs_exhausted(st)))
            except Exception:
                exhausted_cache.append(False)
        return exhausted_cache[0]

    for finding, knob, direction in ordered:
        kind = str(finding.get("kind") or "")
        if (knob, direction) in tried:
            continue
        tried.add((knob, direction))
        if _knob_on_cooldown(st, knob, direction):
            continue
        if direction == "up" and _cap_raise_blocked(st, knob):
            continue
        cur = state_knob(st, knob)
        if knob in CAP_KNOBS:
            # Item 67: step from the live frontier so a used-up value
            # turns into one that can bind a target (bounds unchanged).
            nxt = frontier_cap_value(knob, direction, current=cur, step_size=float(state_knob(st, "step_size")))
        else:
            nxt = stepped_value(knob, direction, current=cur, step_size=float(state_knob(st, "step_size")))
        if nxt is None:
            continue
        # Keep the epsilon pair legal if this is one of those two.
        if knob == "perturb_epsilon" and float(nxt) > float(state_knob(st, "perturb_wide_epsilon")):
            # Step wide first, or skip if wide cannot rise.
            wide_nxt = stepped_value("perturb_wide_epsilon", "up")
            if wide_nxt is None or float(wide_nxt) < float(nxt):
                if float(KNOB_SPECS["perturb_wide_epsilon"].hi) < float(nxt):
                    continue
        replay = replay_proposal(knob, cur, nxt, direction=direction, evidence=list(st.get("evidence") or []))
        if not replay.get("accepted"):
            continue
        explore: dict[str, Any] = {}
        if not no_signal and _pred(knob, direction):
            explore = {"predicted_targets": list(_pred(knob, direction))}  # info only
        # Item 65: a baseline whose only motion is the periodic
        # new_oracle_targets alternation cannot show that a knob
        # without a predicted target helped. Those knobs wait for a
        # window with new_depth or a pass delta. Predicted-target
        # cap trials may still open; item 64 scores them on depth.
        if not no_signal and not _pred(knob, direction):
            from colony.self_heal_score import window_has_bearing_signal
            if not window_has_bearing_signal(window_rows):
                # Item 67: when every cap knob is used up (no bound
                # target at any allowed frontier step), a non-cap knob
                # family may run instead of stopping here. Adopt is
                # still strictly better; a tie is inconclusive.
                spec = KNOB_SPECS.get(knob)
                if (
                    spec is None
                    or knob in CAP_KNOBS
                    or spec.group in FALLTHROUGH_EXCLUDED_GROUPS
                    or not has_cap_candidate
                    or not _caps_exhausted()
                    or _fallthrough_already_failed(st, knob, nxt)
                ):
                    continue
                explore = {"fallthrough": "caps_exhausted"}
        if no_signal:
            predicted = predicted_new_targets(knob, nxt, state=st)
            narrowed = None
            if predicted and _exploration_already_failed(st, knob, nxt, predicted):
                # Item 73b: the same exploration already ended without
                # credit. If it failed because its target hit another cap
                # (the step overshot), retry at the midpoint step.
                from colony.self_heal_ladder import narrower_after_overshoot
                narrowed = narrower_after_overshoot(
                    st, knob, cur, nxt, predicted,
                    predict=lambda k, v: predicted_new_targets(k, v, state=st))
                if narrowed is not None:
                    failed_to = nxt
                    nxt, predicted, why = narrowed
                    replay = replay_proposal(knob, cur, nxt, direction=direction,
                                             evidence=list(st.get("evidence") or []))
                    if not replay.get("accepted"):
                        continue
            explore_checked.append({"knob": knob, "to": nxt, "predicted": predicted[:8]})
            if not predicted or (narrowed is None and _exploration_already_failed(st, knob, nxt, predicted)):
                continue
            explore = {
                "exploratory": True,
                "baseline_signal": False,
                "predicted_targets": predicted,
            }
            if narrowed is not None:
                explore["narrowed_after_overshoot"] = {"failed_to": failed_to, "cap_reason": why}
        # Item 76 (b): a term-cap raise whose predicted target already
        # timed out at a smaller depth would only re-hit the time cap.
        # Prefer one coupled trial (term cap + deep_seconds), as in the
        # adopted coupled trial #9. Same slot, window and strictly-better.
        if direction == "up":
            preds = list(explore.get("predicted_targets") or _pred(knob, direction) or [])
            try:
                from colony.self_heal_coupled import time_risk_coupled
                risk = time_risk_coupled(st, knob, cur, nxt, preds) if preds else None
            except Exception:
                risk = None
            if risk is not None:
                if _knob_on_cooldown(st, str(risk["coupled"]["knob"]), "up"):
                    if no_signal and explore_checked:
                        explore_checked[-1]["deferred"] = "time_risk_coupled_knob_on_cooldown"
                    continue
                term_to = risk.pop("term_to", nxt)
                if term_to != nxt:
                    # Narrowed so the raise fits the second knob's ceiling;
                    # the narrowed value must still predict the target.
                    preds2 = predicted_new_targets(knob, term_to, state=st)
                    target = str(risk["coupled_time_risk"]["target"])
                    if target not in preds2:
                        continue
                    r2 = replay_proposal(knob, cur, term_to, direction=direction,
                                         evidence=list(st.get("evidence") or []))
                    if not r2.get("accepted"):
                        continue
                    nxt, preds, replay = term_to, preds2, r2
                explore = {**explore, **risk, "exploratory": True, "predicted_targets": preds}
        # Item 78 (1): every cap trial (single, time-risk coupled, overshoot
        # midpoint, ladder) passes the cobind check: if other caps bind with
        # it so its predicted gain is negligible, it does not open. The
        # coupled form, when one exists, was already proposed above.
        if knob in CAP_KNOBS:
            preds = list(explore.get("predicted_targets") or _pred(knob, direction) or [])
            gate = _cobind_gate(st, {"knob": knob, "to": nxt, "coupled": explore.get("coupled"),
                                     "coupled_more": explore.get("coupled_more"),
                                     "predicted_targets": preds})
            if gate is not None:
                if explore_checked and explore_checked[-1].get("knob") == knob \
                        and explore_checked[-1].get("to") == nxt:
                    explore_checked[-1].update(gate)
                else:
                    explore_checked.append({"knob": knob, "to": nxt, "predicted": preds[:8], **gate})
                continue
        baseline_rows = [rescore_metric_row(r) for r in metrics[-window:]]
        return {
            **explore,
            "knob": knob,
            "from": cur,
            "to": nxt,
            "direction": direction,
            "reason": kind,
            "finding": finding,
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
        }
    if no_signal:
        rec = _record_trial_skip(st, cycle_id, "no_signal_baseline", findings, window_rows)
        rec["explore_checked"] = explore_checked[:8]
        st["trial_skip"] = rec
        # Item 77: 6+ consecutive skips where every candidate predicts no
        # target log one append-only co_binding_caps finding.
        try:
            from colony.self_heal_cobind import note_zero_prediction_skip
            note_zero_prediction_skip(st, cycle_id, explore_checked)
        except Exception:
            pass
    elif findings:
        from colony.self_heal_score import window_has_bearing_signal
        if not window_has_bearing_signal(window_rows):
            _record_trial_skip(st, cycle_id, "no_bearing_signal", findings, window_rows)
    return None


def _last_adopt_single_target(st: dict[str, Any]) -> set[str]:
    """Item 70 (a): the one predicted target of the latest adopt, if it named exactly one."""
    for e in reversed(st.get("evidence") or []):
        if e.get("event") == "adopt":
            preds = list(e.get("predicted_targets") or [])
            return set(preds) if len(preds) == 1 else set()
    return set()


def _cobind_candidate(st: dict[str, Any], ordered, pred, cycle_id: str = "") -> dict[str, Any] | None:
    """Item 77: recent cap-trial targets plus current predictions, simulated jointly.

    Item 78: a target that time binds at the deep_seconds ceiling is retired
    as compute_bound first, so no trial is spent on it.
    """
    try:
        from colony.self_heal_cobind import cobind_proposal, recent_targets, retire_time_bound
    except Exception:
        return None
    targets = list(recent_targets(st))
    try:
        retire_time_bound(st, targets, cycle_id=cycle_id)
    except Exception:
        pass
    for _f, knob, direction in ordered:
        if knob in CAP_KNOBS:
            targets += [t for t in pred(knob, direction) if t not in targets]
    try:
        retire_time_bound(st, targets, cycle_id=cycle_id)
        return cobind_proposal(st, targets)
    except Exception:
        return None


def _cobind_gate(st: dict[str, Any], trial: dict[str, Any] | None) -> dict[str, Any] | None:
    """Item 78 (1): None if a cap trial may open, else the co-binding skip record."""
    if not trial or not trial.get("predicted_targets"):
        return None
    try:
        from colony.self_heal_cobind import negligible_step, trial_values
        return negligible_step(st, trial_values(trial), list(trial.get("predicted_targets") or []))
    except Exception:
        return None


def _coupled_parts(trial: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Items 74/77: the extra knobs of a coupled trial (second, then any more)."""
    t = trial or {}
    parts = [t.get("coupled")] + list(t.get("coupled_more") or [])
    return [c for c in parts if isinstance(c, dict) and c.get("knob")]


def _coupled_candidate(st: dict[str, Any], ordered, pred, cycle_id: str) -> dict[str, Any] | None:
    """Item 74: targets of recent failed cap trials and current predictions."""
    try:
        from colony.self_heal_coupled import FLIP_LOOKBACK_EVENTS, coupled_proposal
    except Exception:
        return None
    targets: list[str] = []
    for e in reversed(list(st.get("evidence") or [])[-FLIP_LOOKBACK_EVENTS:]):
        if isinstance(e, dict) and e.get("event") in ("trial_inconclusive", "revert") \
                and str(e.get("knob") or "") in CAP_KNOBS:
            targets += [str(t) for t in (e.get("predicted_targets") or []) if t]
    for _f, knob, direction in ordered:
        if knob in CAP_KNOBS:
            targets += list(pred(knob, direction))
    seen: list[str] = []
    for t in targets:
        if t not in seen:
            seen.append(t)
    try:
        prop = coupled_proposal(st, seen, cycle_id=cycle_id)
    except Exception:
        return None
    if prop is None:
        return None
    # Item 76 (b): the primary (term-cap) knob's cooldown came from the very
    # trial that timed out; the coupled follow-up that adds the missing
    # time budget is the remedy for that failure, so it is not held by it.
    # The second knob's cooldown still applies.
    follow_up_time = (prop.get("coupled") or {}).get("cap_reason") == "time_cap"
    if (_knob_on_cooldown(st, prop["knob"], "up") and not follow_up_time) \
            or _knob_on_cooldown(st, prop["coupled"]["knob"], "up"):
        return None
    return prop


def _restore_coupled(state: dict[str, Any], trial: dict[str, Any]) -> None:
    """Items 74/77: put every extra knob of a coupled trial back to its pre-trial value."""
    for c in _coupled_parts(trial):
        if c.get("from") is not None:
            _apply_knob(state, str(c["knob"]), c["from"])


def _coupled_closed(state: dict[str, Any], trial: dict[str, Any], cycle_id: str) -> None:
    """Item 74: a coupled trial that was not adopted restores both knobs and retires its target."""
    if not trial.get("coupled"):
        return
    _restore_coupled(state, trial)
    for c in _coupled_parts(trial):
        _mark_knob_closed(state, str(c.get("knob") or ""), cycle_id)
    try:
        from colony.self_heal_coupled import after_close
        after_close(state, trial, "not_adopted", cycle_id=cycle_id)
    except Exception:
        pass


def _apply_knob(state: dict[str, Any], name: str, value: Any) -> None:
    knobs = dict(state.get("knobs") or default_knobs())
    knobs[name] = clamp(name, value)
    state["knobs"] = _enforce_epsilon_pair(knobs)


def start_trial(trial: dict[str, Any], *, state: dict[str, Any] | None = None, cycle_id: str = "") -> dict[str, Any]:
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return state if state is not None else load_state()
    except Exception:
        pass
    st = state if state is not None else load_state()
    if st.get("trial"):
        return st
    if is_pinned_knob(str(trial.get("knob") or "")):
        st["trial_skip"] = {"cycle_id": cycle_id, "reason": "pinned", "knob": trial.get("knob"),
                            "source": trial.get("source") or "self_heal"}
        return st
    # Item 104: one exclusive experiment reservation (self-build / self-heal / Hive rule).
    # Hive hands knob winners straight here, so the check lives here too; unreadable fails closed.
    try:
        from colony.experiment_reservation import check as _reserve_check
        _res = _reserve_check("self_heal", states={"self_heal": st})
    except Exception as exc:  # noqa: BLE001
        _res = {"ok": False, "reason": "reservation_unreadable", "detail": type(exc).__name__}
    if not _res.get("ok"):
        st["trial_skip"] = {"cycle_id": cycle_id, "reason": _res.get("reason"), "knob": trial.get("knob"),
                            "source": trial.get("source") or "self_heal"}
        return st
    # Snapshot official depths before later stages run under the new cap.
    predicted = [str(x) for x in (trial.get("predicted_targets") or []) if x]
    if predicted and not isinstance(trial.get("pre_trial_depths"), dict):
        try:
            from colony.self_heal_score import snapshot_pre_trial_depths
            trial["pre_trial_depths"] = snapshot_pre_trial_depths(predicted)
        except Exception:
            trial["pre_trial_depths"] = {tid: 0 for tid in predicted}
    if predicted:
        # Item 72: what "marginal value" is measured against at close.
        try:
            from colony.self_heal_ladder import snapshot_marginal_baseline
            snapshot_marginal_baseline(trial)
        except Exception:
            pass
    _apply_knob(st, trial["knob"], trial["to"])
    for coupled in _coupled_parts(trial):
        # Items 74/77: all knobs move together for one trial (bounds via clamp).
        _apply_knob(st, str(coupled["knob"]), coupled["to"])
    st["trial"] = trial
    st["trial_skip"] = None
    st["zero_prediction_skips"] = {"count": 0}
    last = dict(st.get("knob_last_trial") or {})
    last[trial["knob"]] = {
        "direction": trial.get("direction"),
        "cycle_index": int(st.get("cycle_index") or 0),
        "cycle_id": cycle_id,
    }
    for coupled in _coupled_parts(trial):
        last[str(coupled["knob"])] = {
            "direction": coupled.get("direction") or "up",
            "cycle_index": int(st.get("cycle_index") or 0),
            "cycle_id": cycle_id,
        }
    st["knob_last_trial"] = last
    fp = environment_fingerprint(exclude_knob=str(trial.get("knob") or "") or None, state=st)
    trial["environment_fingerprint"] = fp["digest"]
    trial["environment"] = {"code": fp["code"], "tree": fp["tree"], "knobs": fp["knobs"]}
    ev = append_evidence(st, {
        "event": "trial_start",
        "cycle_id": cycle_id,
        "knob": trial["knob"],
        "from": trial["from"],
        "to": trial["to"],
        "direction": trial.get("direction"),
        "reason": trial.get("reason"),
        "baseline_score": trial.get("baseline_score"),
        "window": trial.get("window"),
        "replay": trial.get("replay"),
        "exploratory": bool(trial.get("exploratory")),
        "predicted_targets": list(trial.get("predicted_targets") or []),
        "pre_trial_depths": dict(trial.get("pre_trial_depths") or {}),
        **({"fallthrough": trial.get("fallthrough")} if trial.get("fallthrough") else {}),
        **({"narrowed_after_overshoot": trial.get("narrowed_after_overshoot")}
           if trial.get("narrowed_after_overshoot") else {}),
        **({"coupled": trial.get("coupled"), "coupled_flip": trial.get("coupled_flip")}
           if trial.get("coupled") else {}),
        **({"coupled_more": trial.get("coupled_more")} if trial.get("coupled_more") else {}),
        **({"cobind": trial.get("cobind")} if trial.get("cobind") else {}),
        "environment_fingerprint": fp["digest"],
        "environment": trial["environment"],
    })
    trial["evidence_id"] = ev["id"]
    st["trial"] = trial
    save_state(st)
    return st


def pre_trial_value(state: dict[str, Any], trial: dict[str, Any]) -> tuple[Any, bool]:
    """Value the knob held just before this trial started, and whether
    the trial's recorded ``from`` was stale.

    A trial opened in the same cycle another trial on the same knob
    closed could record the old trial value as ``from`` (stale disk
    read). The close event just before ``trial_start``, in that same
    cycle, says what the knob was actually restored or adopted to.
    Otherwise ``from`` is used as recorded.
    """
    recorded = trial.get("from")
    knob = str(trial.get("knob") or "")
    start_id = str(trial.get("evidence_id") or "")
    started = str(trial.get("started_cycle") or "")
    evidence = [e for e in list(state.get("evidence") or []) if isinstance(e, dict)]
    idx = None
    if start_id:
        for i, e in enumerate(evidence):
            if str(e.get("id") or "") == start_id:
                idx = i
                break
    if idx is None:
        return recorded, False
    for e in reversed(evidence[:idx]):
        if str(e.get("knob") or "") != knob:
            continue
        name = str(e.get("event") or "")
        if name not in ("adopt", "revert", "trial_voided_confound", "trial_inconclusive"):
            continue
        if str(e.get("cycle_id") or "") != started:
            break
        actual = e.get("to")
        if actual is None or actual == recorded:
            break
        try:
            return _cast(KNOB_SPECS[knob], actual), True
        except Exception:
            return actual, True
    return recorded, False


def void_trial_for_confound(
    state: dict[str, Any],
    cycle_id: str,
    *,
    old_fingerprint: str,
    new_fingerprint: str,
    reason: str = "environment_changed",
) -> dict[str, Any]:
    """Void an in-flight trial whose environment changed mid-window.

    Restores the knob to its pre-trial value. Does not adopt, does not
    increment ``reverted_count``, and does not write a ``revert`` event,
    so a later clean trial of the same change is not treated as a repeat
    failure. Evidence is append-only; trial and baseline rows are not
    rewritten. A fresh baseline of same-fingerprint cycles must accumulate
    before a new trial can start.

    On the control arm (self-mod frozen) this is a no-op: the trial,
    knobs, and evidence are left untouched.
    """
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return state
    except Exception:
        pass
    trial = dict(state.get("trial") or {})
    if not trial:
        return state
    knob = str(trial.get("knob") or "")
    restore, stale = pre_trial_value(state, trial)
    if knob:
        _apply_knob(state, knob, restore)
    _restore_coupled(state, trial)
    ev = append_evidence(state, {
        "event": "trial_voided_confound",
        **({"coupled": trial.get("coupled")} if trial.get("coupled") else {}),
        **({"coupled_more": trial.get("coupled_more")} if trial.get("coupled_more") else {}),
        "cycle_id": cycle_id,
        "knob": knob,
        "from": trial.get("to"),
        "to": restore,
        "direction": trial.get("direction"),
        "reason": reason,
        "old_fingerprint": old_fingerprint,
        "new_fingerprint": new_fingerprint,
        "environment": trial.get("environment"),
        "baseline_score": trial.get("baseline_score"),
        "trial_metrics": list(trial.get("trial_metrics") or []),
        "window": trial.get("window"),
        "started_cycle": trial.get("started_cycle"),
        "trial_evidence_id": trial.get("evidence_id"),
        "recorded_from": trial.get("from") if stale else None,
        "stale_from_corrected": bool(stale),
        "helped": None,
        "adopted": False,
        "reverted": False,
    })
    state["last_self_change"] = ev
    state["trial"] = None
    return state


def _close_trial(
    state: dict[str, Any],
    cycle_id: str,
    decision: str,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    trial = dict(state.get("trial") or {})
    if not trial:
        return state
    trial_rows = list(trial.get("trial_metrics") or [])
    try:
        from colony.self_heal_score import refresh_trial_scores
        refresh_trial_scores(trial)
    except Exception:
        pass
    predicted = [str(x) for x in (trial.get("predicted_targets") or []) if x]
    activity_score = trial_comparison_score(trial)
    baseline_activity = float(trial.get("baseline_activity_score") or trial.get("baseline_score") or 0)
    knob = str(trial.get("knob") or "")
    if predicted:
        trial_score = float(trial.get("predicted_depth_gain") or 0)
        baseline_score = 0.0  # pre-trial depth is the reference
        helped = trial_score > baseline_score or (
            trial_score == baseline_score and activity_score > baseline_activity
        )
        # A prior raise of this cap that produced no Oracle passes
        # means the next one must beat an Oracle baseline, not depth alone.
        prior = (state.get("cap_adopt") or {}).get(knob) if knob else None
        if isinstance(prior, dict) and prior.get("no_new_passes"):
            pass_delta = 0
            for row in trial.get("trial_metrics") or []:
                if isinstance(row, dict):
                    pass_delta += int(row.get("oracle_pass_delta") or 0)
            if pass_delta <= 0:
                helped = False
                reason = reason or "oracle_baseline"
    else:
        trial_score = activity_score
        baseline_score = float(trial.get("baseline_score") or 0)
        helped = trial_score > baseline_score
    link = {
        "started_cycle": trial.get("started_cycle"),
        "trial_evidence_id": trial.get("evidence_id"),
        "swarm_fingerprint": trial.get("swarm_fingerprint"),
    }
    if trial.get("exploratory"):
        link["exploratory"] = True
        link["predicted_targets"] = list(trial.get("predicted_targets") or [])
        link["attributed_targets"] = attributable_progress(trial)
    if trial.get("fallthrough"):
        link["fallthrough"] = trial.get("fallthrough")
    if trial.get("ladder"):
        link["ladder"] = trial.get("ladder")
    if trial.get("narrowed_after_overshoot"):
        link["narrowed_after_overshoot"] = trial.get("narrowed_after_overshoot")
    if trial.get("coupled"):
        link["coupled"] = trial.get("coupled")
        link["coupled_flip"] = trial.get("coupled_flip")
        if trial.get("coupled_more"):
            link["coupled_more"] = trial.get("coupled_more")
        if trial.get("cobind"):
            link["cobind"] = trial.get("cobind")
    if isinstance(trial.get("apply_cycle_metrics"), dict):
        link["apply_cycle_metrics"] = trial.get("apply_cycle_metrics")
    if predicted:
        link["predicted_targets"] = predicted
        link["pre_trial_depths"] = dict(trial.get("pre_trial_depths") or {})
        link["current_depths"] = dict(trial.get("current_depths") or {})
        link["predicted_depth_gain"] = trial.get("predicted_depth_gain")
        link["activity_score"] = activity_score
        link["baseline_activity_score"] = baseline_activity
    if decision == "adopt" and helped and knob:
        # Value is already the trial value. Strictly-better rule unchanged.
        if knob in CAP_KNOBS:
            try:
                from colony.oracle import counts
                passes = int(counts().get("passes") or 0)
            except Exception:
                passes = 0
            trial_pass_delta = 0
            for row in trial.get("trial_metrics") or []:
                if isinstance(row, dict):
                    trial_pass_delta += int(row.get("oracle_pass_delta") or 0)
            state.setdefault("cap_adopt", {})[knob] = {
                "oracle_passes": passes,
                "to": trial.get("to"),
                "cycle_id": cycle_id,
                "no_new_passes": trial_pass_delta <= 0,
            }
        state["adopted_count"] = int(state.get("adopted_count") or 0) + 1
        try:
            from colony.external_priors import enabled as _ext_on  # item 115: external hook, switchable
            if not _ext_on():
                raise RuntimeError("COLONY_EXTERNAL_PRIORS off")
            from colony.tools.crystallize import crystallize
            fp = f"{knob}:{trial.get('direction')}:{trial.get('to')}"
            crystallize({"fingerprint": fp}, source="colony", category="kept")
            from colony.tools.symbiotic_exchange import append_receipt
            append_receipt("colony", "keep", fp, "kept", extra={"to": trial.get("to")})
        except Exception:
            pass
        ev = append_evidence(state, {
            "event": "adopt",
            "cycle_id": cycle_id,
            "knob": knob,
            "from": trial.get("from"),
            "to": trial.get("to"),
            "direction": trial.get("direction"),
            "reason": trial.get("reason"),
            "baseline_score": baseline_score,
            "trial_score": trial_score,
            "window": trial.get("window"),
            "baseline_metrics": trial.get("baseline_metrics"),
            "trial_metrics": trial_rows,
            "helped": True,
            **link,
        })
        state["last_self_change"] = ev
        state["trial"] = None
        return state
    restore, stale = pre_trial_value(state, trial)
    stale_fields = {
        "recorded_from": trial.get("from") if stale else None,
        "stale_from_corrected": bool(stale),
    }
    if decision == "inconclusive":
        # Item 58: no signal in either window. The knob still returns to
        # its prior value (safe default), but this is not a revert: no
        # reverted_count, and not a negative example for anyone.
        if knob:
            _apply_knob(state, knob, restore)
        state["inconclusive_count"] = int(state.get("inconclusive_count") or 0) + 1
        ev = append_evidence(state, {
            "event": "trial_inconclusive",
            "cycle_id": cycle_id,
            "knob": knob,
            "from": trial.get("to"),
            "to": restore,
            "direction": trial.get("direction"),
            "reason": reason or "no_signal",
            "finding_reason": trial.get("reason"),
            "baseline_score": baseline_score,
            "trial_score": trial_score,
            "window": trial.get("window"),
            "n_trial_metrics": len(trial_rows),
            "baseline_metrics": trial.get("baseline_metrics"),
            "trial_metrics": trial_rows,
            "helped": None,
            "adopted": False,
            "reverted": False,
            **link,
            **stale_fields,
        })
        _mark_knob_closed(state, knob, cycle_id)
        _coupled_closed(state, trial, cycle_id)
        state["last_self_change"] = ev
        state["trial"] = None
        return state
    # Revert (explicit, or adopt that did not help).
    if knob:
        _apply_knob(state, knob, restore)
    state["reverted_count"] = int(state.get("reverted_count") or 0) + 1
    ev = append_evidence(state, {
        "event": "revert",
        "cycle_id": cycle_id,
        "knob": knob,
        "from": trial.get("to"),  # leaving the trial value
        "to": restore,  # restoring the previous value
        "direction": trial.get("direction"),
        "reason": trial.get("reason") if decision == "revert" else "did_not_improve",
        "baseline_score": baseline_score,
        "trial_score": trial_score,
        "window": trial.get("window"),
        "baseline_metrics": trial.get("baseline_metrics"),
        "trial_metrics": trial_rows,
        "helped": False,
        "decision_requested": decision,
        "trial_reason": trial.get("reason"),
        "tie": bool(trial_score == baseline_score and (not predicted or activity_score == baseline_activity)),
        "closed_index": int(state.get("cycle_index") or 0),
        **link,
        **stale_fields,
    })
    _mark_knob_closed(state, knob, cycle_id)
    _coupled_closed(state, trial, cycle_id)
    state["last_self_change"] = ev
    state["trial"] = None
    return state


def _mark_knob_closed(state: dict[str, Any], knob: str, cycle_id: str) -> None:
    """Restart the retry cooldown from the close (revert or inconclusive)."""
    if not knob:
        return
    last = dict(state.get("knob_last_trial") or {})
    rec = dict(last.get(knob) or {})
    if rec:
        rec["closed_index"] = int(state.get("cycle_index") or 0)
        rec["closed_cycle"] = cycle_id
        last[knob] = rec
        state["knob_last_trial"] = last


def trial_is_no_signal(trial: dict[str, Any] | None) -> bool:
    """Both the baseline window and the trial rows so far carry no signal."""
    if not isinstance(trial, dict):
        return False
    return (
        not window_has_signal(trial.get("baseline_metrics"))
        and not window_has_signal(_trial_signal_rows(trial))
    )


def reconcile_no_signal_trial(state: dict[str, Any], *, cycle_id: str = "") -> dict[str, Any]:
    """Close an open trial that the item-58 guard would not have opened.

    A trial whose baseline window had no signal, and whose trial rows so
    far also have none, can only end in a zero-vs-zero revert. Close it
    now as ``inconclusive`` (knob back to its true prior value) through
    the same close path. A trial that has started to show signal is left
    to finish its window. Control arm: no-op.
    """
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return state
    except Exception:
        pass
    trial = state.get("trial")
    if not isinstance(trial, dict):
        return state
    if trial.get("exploratory"):
        return state  # opened knowingly on a no-signal baseline; runs its full window
    if not trial_is_no_signal(trial):
        return state
    return _close_trial(state, cycle_id, "inconclusive", reason="no_signal_baseline")


def maybe_close_trial(state: dict[str, Any], cycle_id: str) -> dict[str, Any]:
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return state
    except Exception:
        pass
    trial = state.get("trial") or None
    if not trial:
        return state
    changed, old_fp, new_fp = trial_fingerprint_mismatch(trial, state=state)
    if changed:
        reason = (
            "unrecorded_environment" if old_fp == UNRECORDED_FINGERPRINT
            else "environment_changed"
        )
        return void_trial_for_confound(
            state, cycle_id,
            old_fingerprint=old_fp, new_fingerprint=new_fp, reason=reason,
        )
    window = int(trial.get("window") or current_knob("evaluation_window"))
    rows = list(trial.get("trial_metrics") or [])
    if len(rows) < window:
        # Item 62: keep computed depth/activity fields current even
        # while the window is still filling, so a scoring-only merge
        # is reflected without voiding.
        try:
            from colony.self_heal_score import refresh_trial_scores
            refresh_trial_scores(trial)
            state["trial"] = trial
        except Exception:
            pass
        return state
    from colony.self_heal_score import decide_trial_close
    decision, reason = decide_trial_close(trial)
    # Item 72: tighten-only diminishing-returns check on a cap ladder.
    try:
        from colony.self_heal_ladder import apply_diminishing_returns
        decision, reason = apply_diminishing_returns(state, trial, decision, reason)
    except Exception:
        pass
    state["trial"] = trial
    return _close_trial(state, cycle_id, decision, reason=reason)


# ---------------------------------------------------------------------------
# Quarantine / self-healing
# ---------------------------------------------------------------------------

def is_protected_step(name: str) -> bool:
    key = str(name or "").strip().lower()
    if key in PROTECTED_STEPS:
        return True
    # Prefix match: "oracle_check" or "trust_gate_pre" stay protected.
    for p in PROTECTED_STEPS:
        if key == p or key.startswith(p + "_") or key.startswith(p + "-"):
            return True
    if is_invariant_name(key):
        return True
    return False


def is_quarantined(name: str, cycle_id: str = "", *, state: dict[str, Any] | None = None) -> bool:
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return False
    except Exception:
        pass
    if is_protected_step(name):
        return False
    st = state if state is not None else load_state()
    rec = (st.get("quarantine") or {}).get(str(name))
    if not rec:
        return False
    until = int(rec.get("until_index") or -1)
    idx = int(st.get("cycle_index") or 0)
    return idx < until


def quarantined_steps(*, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    st = state if state is not None else load_state()
    idx = int(st.get("cycle_index") or 0)
    out = []
    for name, rec in (st.get("quarantine") or {}).items():
        if is_protected_step(name):
            continue
        until = int(rec.get("until_index") or -1)
        if idx < until:
            out.append({
                "step": name,
                "until_index": until,
                "remaining": max(0, until - idx),
                "reason": rec.get("reason"),
                "error": rec.get("error"),
                "first_seen": rec.get("first_seen"),
            })
    return out


def expire_quarantines(state: dict[str, Any]) -> dict[str, Any]:
    idx = int(state.get("cycle_index") or 0)
    q = dict(state.get("quarantine") or {})
    kept = {}
    for name, rec in q.items():
        if is_protected_step(name):
            continue  # drop any that slipped in
        until = int(rec.get("until_index") or -1)
        if idx < until:
            kept[name] = rec
    state["quarantine"] = kept
    return state


def note_failure(
    name: str,
    exc: BaseException | str,
    cycle_id: str = "",
    *,
    state: dict[str, Any] | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Record a thrown optional step. May quarantine it. Never touches a gate."""
    st = state if state is not None else load_state()
    result: dict[str, Any] = {
        "step": name,
        "quarantined": False,
        "protected": is_protected_step(name),
        "recorded": False,
    }
    if is_protected_step(name):
        result["reason"] = "protected_step"
        return result
    err = f"{type(exc).__name__}:{exc}" if isinstance(exc, BaseException) else str(exc)
    fail = {
        "step": name,
        "cycle_id": cycle_id,
        "cycle_index": int(st.get("cycle_index") or 0),
        "error": err[:400],
        "ts": _utc(),
    }
    failures = list(st.get("failures") or [])
    failures.append(fail)
    st["failures"] = failures[-FAILURES_KEEP:]
    result["recorded"] = True
    threshold = int(current_knob("quarantine_fail_threshold"))
    window = int(current_knob("evaluation_window"))
    idx = int(st.get("cycle_index") or 0)
    recent = [
        f for f in failures
        if f.get("step") == name and (idx - int(f.get("cycle_index") or 0)) <= window
    ]
    if len(recent) >= threshold and not is_quarantined(name, cycle_id, state=st):
        q_cycles = int(current_knob("quarantine_cycles"))
        rec = {
            "until_index": idx + q_cycles,
            "reason": f"{len(recent)} failures in {window} cycles",
            "error": err[:400],
            "first_seen": recent[0].get("cycle_id") or cycle_id,
            "count": len(recent),
        }
        q = dict(st.get("quarantine") or {})
        q[name] = rec
        st["quarantine"] = q
        result["quarantined"] = True
        result["until_index"] = rec["until_index"]
        append_evidence(st, {
            "event": "quarantine",
            "cycle_id": cycle_id,
            "step": name,
            "error": err[:400],
            "until_index": rec["until_index"],
            "reason": rec["reason"],
        })
    if save and state is None:
        try:
            save_state(st)
        except Exception:
            pass
    result["state"] = st
    return result


def run_step(
    name: str,
    fn: Callable[[], Any],
    *,
    cycle_id: str = "",
) -> dict[str, Any]:
    """Run an optional step. Skip if quarantined. Record throws. Never wraps a gate.

    If ``name`` is protected, ``fn`` is called with no quarantine and
    exceptions propagate — this helper must not silence a gate.
    """
    if is_protected_step(name):
        return {"ok": True, "skipped": False, "protected": True, "result": fn()}
    if is_quarantined(name, cycle_id):
        return {
            "ok": False,
            "skipped": True,
            "quarantined": True,
            "step": name,
            "protected": False,
        }
    try:
        result = fn()
        return {"ok": True, "skipped": False, "quarantined": False, "result": result, "step": name}
    except Exception as exc:  # noqa: BLE001
        note = note_failure(name, exc, cycle_id)
        return {
            "ok": False,
            "skipped": False,
            "quarantined": bool(note.get("quarantined")),
            "error": f"{type(exc).__name__}:{exc}",
            "step": name,
            "protected": False,
        }


@contextmanager
def step(name: str, cycle_id: str = "") -> Iterator[str]:
    """Context manager: yields 'run', 'skip', or re-raises for protected steps.

    On an optional-step exception, records it and suppresses it (the
    same fail-soft behaviour the cycle already uses). Protected steps
    are not swallowed.
    """
    if is_protected_step(name):
        yield "run"
        return
    if is_quarantined(name, cycle_id):
        yield "skip"
        return
    try:
        yield "run"
    except Exception as exc:  # noqa: BLE001
        note_failure(name, exc, cycle_id)


# ---------------------------------------------------------------------------
# Cycle hook
# ---------------------------------------------------------------------------

CYCLES_KEEP = 80


def _remember_cycle(state: dict[str, Any], cycle_id: str) -> dict[str, Any]:
    """Advance ``cycle_index`` monotonically.

    Item 67: ``cycles`` keeps only the last CYCLES_KEEP ids, so the
    position in that list stopped growing at 80 and knob cooldowns
    (which compare cycle_index) never expired. The ids dropped from the
    front are counted in ``cycles_dropped`` so the index keeps rising.
    """
    cid = str(cycle_id or "")
    cycles = list(state.get("cycles") or [])
    dropped = int(state.get("cycles_dropped") or 0)
    if cid and cid not in cycles:
        cycles.append(cid)
        if len(cycles) > CYCLES_KEEP:
            n = len(cycles) - CYCLES_KEEP
            dropped += n
            cycles = cycles[n:]
        state["cycle_index"] = dropped + len(cycles) - 1
    elif cid and cid in cycles:
        state["cycle_index"] = dropped + cycles.index(cid)
    else:
        state["cycle_index"] = int(state.get("cycle_index") or 0)
    state["cycles"] = cycles
    state["cycles_dropped"] = dropped
    return state


def trial_targets_to_retry(
    state: dict[str, Any] | None = None,
    cycle_id: str = "",
    *,
    attempt_log: dict[str, Any] | None = None,
) -> list[str]:
    """Item 76 (c): predicted targets of the open trial not yet attempted in its window.

    The window is the trial's cycles after its start cycle (the start cycle
    runs its normal picks under the new knobs). A predicted target that the
    normal picks skipped in every window cycle so far is returned, so the
    trial cannot close no_signal only because its target was never tried.
    Empty on the control arm, with no trial, or in the start cycle.
    """
    try:
        from colony.arm import self_mod_enabled
        if not self_mod_enabled():
            return []
    except Exception:
        pass
    st = state if state is not None else load_state()
    trial = st.get("trial")
    if not isinstance(trial, dict):
        return []
    predicted = [str(x) for x in (trial.get("predicted_targets") or []) if x]
    started = str(trial.get("started_cycle") or "")
    cid = str(cycle_id or "")
    if not predicted or not cid or cid == started:
        return []
    window = {str(r.get("cycle_id") or "") for r in (trial.get("trial_metrics") or []) if isinstance(r, dict)}
    window.add(cid)
    window.discard(started)
    window.discard("")
    if attempt_log is None:
        try:
            from colony.oeis_conjectures import load_attempt_log
            attempt_log = load_attempt_log()
        except Exception:
            attempt_log = {"attempts": []}
    attempted = {
        str(r.get("id") or "") for r in (attempt_log.get("attempts") or [])
        if isinstance(r, dict) and str(r.get("cycle_id") or "") in window
    }
    try:
        from colony.self_heal_coupled import compute_bound
    except Exception:
        compute_bound = lambda _s, _t: False  # noqa: E731
    return [t for t in predicted if t not in attempted and not compute_bound(st, t)]


def retry_trial_targets(cycle_id: str = "", *, state: dict[str, Any] | None = None,
                        runner: Any = None) -> dict[str, Any]:
    """Item 76 (c): attempt each still-untried predicted target once this cycle.

    Runs one OEIS pass restricted to those targets (search past the verified
    range; the item-76 keep rule means a timeout keeps the verified prefix).
    Never the Oracle, never authorize. Records an append-only
    ``trial_target_retry`` evidence event. No-op on the control arm.
    """
    st = state if state is not None else load_state()
    ids = trial_targets_to_retry(st, cycle_id)
    out: dict[str, Any] = {"retried": [], "cycle_id": cycle_id,
                           "applied_to_live_oracle": False, "authorized": False}
    if not ids:
        return out
    if runner is None:
        from colony import oeis_conjectures as _oc
        if _oc.mode() == "off":
            out["skipped"] = "oeis_conjectures_off"
            return out

        def runner(cid: str, tids: list[str]) -> Any:
            return _oc.run_cycle(cid, fetch=False, beyond_bfile=True, only_ids=tids,
                                 purpose="trial_predicted_retry")
    rep = None
    try:
        rep = runner(cycle_id, ids)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}:{exc}"[:200]
    chosen = [str(c.get("id") or "") for c in ((rep or {}).get("chosen") or []) if isinstance(c, dict)]
    out["retried"] = chosen if rep else []
    trial = st.get("trial") or {}
    append_evidence(st, {
        "event": "trial_target_retry",
        "cycle_id": cycle_id,
        "knob": trial.get("knob"),
        "trial_started_cycle": trial.get("started_cycle"),
        "targets": ids,
        "attempted": out["retried"],
        "reason": "predicted_target_not_attempted_in_trial_window",
    })
    try:
        save_state(st)
    except Exception:
        pass
    return out


def finalize_cycle_metrics(
    cycle_id: str = "",
    *,
    state: dict[str, Any] | None = None,
    attempt_log: dict[str, Any] | None = None,
    stall_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rescore this cycle after later stages (OEIS conjectures, new data).

    ``society.run_cycle`` records self-heal metrics during growth, then
    runs ``oeis_conjectures`` under the knobs just applied. Depth
    progress in that later stage was invisible to the already-written
    metric row, so a cap trial could not be credited for the work it
    caused in its start cycle. The 6-cycle window and strictly-better
    rule are unchanged: this only accounts for work that already
    happened. Post-apply surplus on the start cycle is stored as
    ``apply_cycle_metrics`` on the trial and is never folded into the
    baseline. Other cycles replace their metric row in place.
    """
    cid = str(cycle_id or "")
    st = state if state is not None else load_state()
    if not cid:
        return st
    try:
        fresh = collect_metrics(cid, stall_state=stall_state, attempt_log=attempt_log)
    except Exception:
        return st
    hist = list(st.get("metrics") or [])
    recorded = next((r for r in reversed(hist) if str(r.get("cycle_id") or "") == cid), None)
    trial = st.get("trial") if isinstance(st.get("trial"), dict) else None
    started_this = bool(trial and str(trial.get("started_cycle") or "") == cid)

    if started_this and recorded is not None:
        surplus = _metric_surplus(fresh, recorded)
        if row_has_signal(surplus):
            trial = dict(trial)
            trial["apply_cycle_metrics"] = surplus
            st["trial"] = trial
            try:
                save_state(st)
            except Exception:
                pass
        return st

    if recorded is None:
        return st
    fresh = dict(fresh)
    if recorded.get("env_fingerprint"):
        fresh["env_fingerprint"] = recorded["env_fingerprint"]
    if recorded.get("environment"):
        fresh["environment"] = recorded["environment"]
    hist = [r for r in hist if str(r.get("cycle_id") or "") != cid]
    hist.append(fresh)
    st["metrics"] = hist[-METRICS_KEEP:]
    if trial:
        tmetrics = list(trial.get("trial_metrics") or [])
        if any(str(r.get("cycle_id") or "") == cid for r in tmetrics):
            tmetrics = [r for r in tmetrics if str(r.get("cycle_id") or "") != cid]
            tmetrics.append(fresh)
            trial = dict(trial)
            trial["trial_metrics"] = tmetrics
            st["trial"] = trial
    try:
        save_state(st)
    except Exception:
        pass
    return st



def apply_pending_repin(state: dict[str, Any], cycle_id: str = "") -> dict[str, Any]:
    """Force pinned knobs to their fixed values and record one append-only event.

    Existing evidence is never rewritten. A trial open on a pinned knob is voided
    (no adopt, no credit). Treatment-only callers should invoke this; the control
    arm leaves its file alone.
    """
    pending = dict(state.pop("_pending_repin", None) or {})
    trial = state.get("trial") if isinstance(state.get("trial"), dict) else None
    if trial and is_pinned_knob(str(trial.get("knob") or "")):
        knob = str(trial.get("knob"))
        pending.setdefault(knob, trial.get("to", trial.get("from")))
        state = void_trial_for_confound(
            state, cycle_id,
            old_fingerprint=str(trial.get("environment_fingerprint") or ""),
            new_fingerprint="knob_pinned",
            reason="knob_pinned",
        )
    if not pending:
        return state
    for name, old in pending.items():
        append_evidence(state, {
            "event": "knob_repinned",
            "cycle_id": cycle_id,
            "knob": name,
            "from": old,
            "to": PINNED_KNOBS[name],
            "reason": "james_pin",
        })
        knobs = dict(state.get("knobs") or {})
        knobs[name] = PINNED_KNOBS[name]
        state["knobs"] = knobs
    try:
        save_state(state)
    except Exception:
        pass
    return state


def on_cycle(
    cycle_id: str = "",
    *,
    metrics: dict[str, Any] | None = None,
    stall_state: dict[str, Any] | None = None,
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evolve-cycle entry point. Exceptions are swallowed and returned."""
    try:
        return run_cycle(cycle_id, metrics=metrics, stall_state=stall_state, findings=findings)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"{type(exc).__name__}:{exc}",
            "cycle_id": cycle_id,
            "applied_to_live_oracle": False,
            "authorized": False,
        }


def run_cycle(
    cycle_id: str = "",
    *,
    metrics: dict[str, Any] | None = None,
    stall_state: dict[str, Any] | None = None,
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Diagnose, record metrics, close or start a trial, expire quarantines."""
    st = load_state()
    try:
        from colony.arm import self_mod_enabled
        if self_mod_enabled():
            st = apply_pending_repin(st, cycle_id)
    except Exception:
        pass
    st = _remember_cycle(st, cycle_id)
    st = expire_quarantines(st)
    try:
        st = reconcile_inflated_trial(st, cycle_id=cycle_id)
    except Exception:
        pass

    row = metrics if metrics is not None else collect_metrics(cycle_id, stall_state=stall_state)
    row = dict(row)
    if not row.get("env_fingerprint") or not row.get("environment"):
        try:
            env = environment_fingerprint(state=st)
            row.setdefault("env_fingerprint", env["digest"])
            row.setdefault("environment", {
                "code": env["code"], "tree": env["tree"], "knobs": env["knobs"],
            })
        except Exception:
            pass
    hist = list(st.get("metrics") or [])
    # Replace a row already recorded for this cycle; otherwise append.
    hist = [r for r in hist if str(r.get("cycle_id") or "") != str(cycle_id or "")]
    hist.append(row)
    st["metrics"] = hist[-METRICS_KEEP:]

    trial = st.get("trial")
    self_mod = True
    try:
        from colony.arm import self_mod_enabled
        self_mod = bool(self_mod_enabled())
    except Exception:
        self_mod = True
    # Control arm: record metrics, but do not void, close, or start a trial.
    _ev_ids_before = {str(e.get("id")) for e in (st.get("evidence") or []) if isinstance(e, dict)}
    if trial and self_mod:
        changed, old_fp, new_fp = trial_fingerprint_mismatch(trial, state=st)
        if changed:
            # Do not add this cycle to the voided trial's metrics, and do
            # not adopt. The row stays in the metrics history (fresh baseline).
            reason = (
                "unrecorded_environment" if old_fp == UNRECORDED_FINGERPRINT
                else "environment_changed"
            )
            st = void_trial_for_confound(
                st, cycle_id,
                old_fingerprint=old_fp, new_fingerprint=new_fp, reason=reason,
            )
        else:
            tmetrics = list(trial.get("trial_metrics") or [])
            tmetrics = [r for r in tmetrics if str(r.get("cycle_id") or "") != str(cycle_id or "")]
            tmetrics.append(row)
            trial = dict(trial)
            trial["trial_metrics"] = tmetrics
            st["trial"] = trial
            # Item 58: an open trial with no signal in its baseline and none
            # in its trial rows (this cycle included) closes inconclusive.
            try:
                st = reconcile_no_signal_trial(st, cycle_id=cycle_id)
            except Exception:
                pass
            st = maybe_close_trial(st, cycle_id)

    started = False
    proposal = None
    found = findings
    supply: dict[str, Any] = {}
    # Diagnose and supply run every cycle, trial or not. Before, supply
    # paused while a trial ran, so a baseline fed by supply was compared
    # with a trial window that was not: unfair to every trial. Supply is
    # the same in both windows now; exploratory trials stay attributed.
    if found is None:
        try:
            found = diagnose(cycle_id, stall_state=stall_state, heal_state=st)
        except Exception:
            found = []
    # Item 73a: cap knobs at their physical ceiling are retired and stop
    # counting as findings (self-mod arm only; no-op on control).
    try:
        from colony.self_heal_ladder import retire_ceiling_cap_knobs, filter_retired_findings
        retire_ceiling_cap_knobs(st, cycle_id)
        from colony.self_heal_coupled import refresh_compute_bound
        refresh_compute_bound(st, cycle_id)
        found = filter_retired_findings(found, st)
    except Exception:
        pass
    # Item 79: one research method card (from the knowledge library) joins
    # the candidates as a finding with a suggested legal knob. It is
    # ordered and gated like any other finding; treatment arm only.
    try:
        from colony.learning_loop import self_heal_findings
        found = self_heal_findings(found, cycle_id)
    except Exception:
        pass
    try:
        supply = maybe_supply_oracle_targets(cycle_id, findings=found)
    except Exception as exc:  # noqa: BLE001
        supply = {"invited": False, "authored": [], "reason": f"error:{type(exc).__name__}"}
    if trial and self_mod:
        try:  # item 89: exact failure mode of a reverted / inconclusive / voided trial
            from colony.failure_modes import log_heal_events
            log_heal_events([e for e in (st.get("evidence") or [])
                             if isinstance(e, dict) and str(e.get("id")) not in _ev_ids_before])
        except Exception:  # noqa: BLE001
            pass
    self_build_open = False
    build_turn = False
    _reserve_reason: str | None = None
    if trial and not st.get("trial") and self_mod:
        # Item 84: a self-heal trial ended this cycle; self-build proposes before the next one.
        st["build_turn"] = {"cycle_id": cycle_id}
        if fair_turns_enabled():  # item 114: start of the fair-turn yield window
            st["fair_last_close_index"] = int(st.get("cycle_index") or 0)
            st["fair_last_trial_started"] = str((trial or {}).get("started_cycle") or "")
    if not st.get("trial"):
        # Item 80: wait while a self-build blueprint trial is open so neither
        # trial is credited with the other's gain (self-mod arm only).
        try:
            from colony.self_build import blocks_self_heal, build_turn_pending
            self_build_open = bool(blocks_self_heal())
            build_turn = (not self_build_open) and bool(build_turn_pending(st))
            if not build_turn and st.get("build_turn"):
                st["build_turn"] = None
        except Exception:
            self_build_open = False
            try:  # item 104: with the reservation on, an unreadable self-build fails closed
                from colony.experiment_reservation import enabled as _reserve_on
                if _reserve_on():
                    self_build_open, _reserve_reason = True, "reservation_unreadable"
            except Exception:  # noqa: BLE001
                pass
        if not self_build_open and not build_turn:
            try:  # item 104: also wait for a Hive rule trial (and fail closed on unreadable state)
                from colony.experiment_reservation import check as _reserve_check
                _r = _reserve_check("self_heal", states={"self_heal": st})
                if not _r.get("ok") and _r.get("reason") != "reservation_off":
                    self_build_open, _reserve_reason = True, str(_r.get("reason"))
            except Exception:  # noqa: BLE001
                pass
    if self_build_open or build_turn:
        st["trial_skip"] = {"cycle_id": cycle_id,
                            "reason": (_reserve_reason or "self_build_trial_open")
                            if self_build_open else "self_build_turn"}
        try:
            save_state(st)
        except Exception:
            pass
    elif not st.get("trial") and (_yield := fair_turn_yield(st)) is not None:
        st["trial_skip"] = {"cycle_id": cycle_id, **_yield}
        try:
            save_state(st)
        except Exception:
            pass
    elif not st.get("trial"):
        st["last_propose_cycle"] = cycle_id
        proposal = propose_trial(found, state=st, cycle_id=cycle_id)
        if proposal is not None:
            st = start_trial(proposal, state=st, cycle_id=cycle_id)
            started = True
        else:
            # Item 73c: say whether the empty-pool refill from the target
            # generator ran or was held by the 150 cap (cap unchanged).
            if isinstance(st.get("trial_skip"), dict) and supply:
                st["trial_skip"]["supply"] = {
                    k: supply.get(k) for k in ("invited", "reason", "n", "cap") if k in supply
                }
                st["trial_skip"]["supply"]["authored"] = len(supply.get("authored") or [])
            # Item 70 (b): no proposal -> spend the stall on a read-only retirement audit.
            try:
                from colony.retire_audit import stall_audit
                stall_audit(st, cycle_id)
            except Exception:
                pass
            try:
                save_state(st)
            except Exception:
                pass
    else:
        try:
            save_state(st)
        except Exception:
            pass

    vis = visibility(state=st)
    return {
        "ok": True,
        "cycle_id": cycle_id,
        "metrics": row,
        "findings": found if found is not None else [],
        "trial_started": started,
        "trial": st.get("trial"),
        "proposal": proposal,
        "supply": supply,
        "trial_skip": st.get("trial_skip"),
        "self_changes_inconclusive": vis.get("self_changes_inconclusive", 0),
        "self_changes_adopted": vis["self_changes_adopted"],
        "self_changes_reverted": vis["self_changes_reverted"],
        "last_self_change": vis["last_self_change"],
        "quarantined_steps": vis["quarantined_steps"],
        "applied_to_live_oracle": False,
        "authorized": False,
    }


def visibility(state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fields for telemetry and the dashboard. Not scored, not the Oracle."""
    try:
        st = state if state is not None else load_state()
        last = st.get("last_self_change")
        last_out = None
        if isinstance(last, dict):
            last_out = {
                "event": last.get("event"),
                "knob": last.get("knob"),
                "from": last.get("from"),
                "to": last.get("to"),
                "baseline_score": last.get("baseline_score"),
                "trial_score": last.get("trial_score"),
                "reason": last.get("reason"),
                "cycle_id": last.get("cycle_id"),
                "helped": last.get("helped"),
                "ts": last.get("ts"),
                "old_fingerprint": last.get("old_fingerprint"),
                "new_fingerprint": last.get("new_fingerprint"),
                "adopted": last.get("adopted"),
                "reverted": last.get("reverted"),
            }
        trial = st.get("trial")
        trial_out = None
        if isinstance(trial, dict):
            trial_out = {
                "knob": trial.get("knob"),
                "from": trial.get("from"),
                "to": trial.get("to"),
                "reason": trial.get("reason"),
                "window": trial.get("window"),
                "n_trial_metrics": len(trial.get("trial_metrics") or []),
                "baseline_score": trial.get("baseline_score"),
            }
            apply = trial.get("apply_cycle_metrics")
            if isinstance(apply, dict):
                trial_out["apply_cycle_metrics"] = apply
                trial_out["apply_cycle_score"] = apply.get("score")
            if trial.get("predicted_targets"):
                trial_out["predicted_targets"] = list(trial.get("predicted_targets") or [])
                trial_out["predicted_depth_gain"] = trial.get("predicted_depth_gain")
                trial_out["pre_trial_depths"] = dict(trial.get("pre_trial_depths") or {})
        return {
            "self_changes_adopted": int(st.get("adopted_count") or 0),
            "self_changes_reverted": int(st.get("reverted_count") or 0),
            "self_changes_inconclusive": int(st.get("inconclusive_count") or 0),
            "last_self_change": last_out,
            "quarantined_steps": quarantined_steps(state=st),
            "self_heal_trial": trial_out,
            "trial_skip": st.get("trial_skip") if isinstance(st.get("trial_skip"), dict) else None,
        }
    except Exception:
        return {
            "self_changes_adopted": 0,
            "self_changes_reverted": 0,
            "last_self_change": None,
            "quarantined_steps": [],
            "self_heal_trial": None,
        }


def format_visibility(vis: dict[str, Any] | None = None) -> str:
    v = vis if vis is not None else visibility()
    adopted = int(v.get("self_changes_adopted") or 0)
    reverted = int(v.get("self_changes_reverted") or 0)
    last = v.get("last_self_change")
    q = v.get("quarantined_steps") or []
    trial = v.get("self_heal_trial")
    parts = [
        f"self_changes_adopted {adopted}",
        f"self_changes_reverted {reverted}",
    ]
    inconclusive = int(v.get("self_changes_inconclusive") or 0)
    if inconclusive:
        parts.append(f"self_changes_inconclusive {inconclusive}")
    if last:
        ev = last.get("event")
        knob = last.get("knob")
        evidence = (
            f"{ev} {knob} {last.get('from')}→{last.get('to')} "
            f"(baseline {last.get('baseline_score')}, trial {last.get('trial_score')}"
            f"{', ' + str(last.get('reason')) if last.get('reason') else ''})"
        )
        parts.append(f"last_self_change {evidence}")
    else:
        parts.append("last_self_change none")
    if trial:
        parts.append(
            f"trial {trial.get('knob')} {trial.get('from')}→{trial.get('to')} "
            f"({trial.get('n_trial_metrics')}/{trial.get('window')})"
        )
    skip = v.get("trial_skip")
    if skip and not trial:
        parts.append(
            f"trial skipped: {skip.get('reason')} "
            f"({skip.get('count')} cycles since {skip.get('first_cycle')})"
        )
    if q:
        names = ", ".join(
            f"{s.get('step')} ({s.get('remaining')} left)" for s in q[:6]
        )
        parts.append(f"quarantined steps: {names}")
    else:
        parts.append("quarantined steps: none")
    return "; ".join(parts)


def experiment_holder(requester: str) -> str | None:
    """Item 104 host hook for Hive: None if ``requester`` may open an experiment, else why not."""
    from colony.experiment_reservation import experiment_holder as _eh
    return _eh(requester)


def cycle_has_other_experiment(cycle_id: str, *, exclude_id: str | None = None) -> bool | None:
    """True if another reserved experiment covers this cycle.

    None means the reservation log could not be read (fail closed).
    Un-timestamped cycle ids (unit-test names) report False: no overlap is known.
    """
    try:
        from colony.experiment_reservation import cycle_ts, trial_intervals
    except Exception:
        return None
    ts = cycle_ts(cycle_id)
    if not ts:
        return False
    try:
        intervals = trial_intervals()
    except Exception:
        return None
    for iv in intervals:
        if exclude_id and iv.get("id") == exclude_id:
            continue
        start = iv.get("start")
        if not start:
            continue
        end = iv.get("end") or "9999"
        if str(start) <= ts < str(end):
            return True
    return False

