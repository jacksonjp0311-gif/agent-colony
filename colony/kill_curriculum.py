"""Bug2Eval-style discriminating curriculum from Oracle kills and self-* reverts.

Each case is a compact before/after pair: the recorded before trial failed
(an Oracle kill or a self-heal / self-build revert), and the after case is
the clean baseline (no such mutation, or the post-revert state) which
passes. Pack items must discriminate: they are not already-green keeps and
not textbook restatements of a passing identity.

The suite is append-only: cases may be added, never removed or rewritten.
Enabled only when self_mod is on (treatment) and COLONY_KILL_CURRICULUM is
not off. Control does not load the live suite.

Tests and the loader are cheap and structural. They do not re-run Oracle
evals or copy production society/ state into trust-gate fixtures. The
committed cases file under evals/kill_curriculum/ is the suite.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = ROOT / "evals" / "kill_curriculum" / "cases.jsonl"

# Compact keys only — never persist hear/sense/collective blobs.
_CASE_KEYS = (
    "id", "source", "ts", "cycle_id", "kind", "mutation", "kills",
    "before", "after",
)

_SOURCES = {"oracle_kill", "self_heal_revert", "self_build_revert"}


def curriculum_enabled() -> bool:
    from colony.arm import self_mod_enabled
    if not self_mod_enabled():
        return False
    v = (os.environ.get("COLONY_KILL_CURRICULUM") or "live").strip().lower()
    return v not in {"0", "off", "false", "no"}


def cases_path() -> Path:
    return CASES_PATH


def _preview(text: str, n: int = 160) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def case_discriminates(case: dict[str, Any]) -> bool:
    """Before fails, after passes; mutation/source present; not a keep/green."""
    if not isinstance(case, dict):
        return False
    if not (case.get("id") and case.get("mutation") and case.get("source") in _SOURCES):
        return False
    before, after = case.get("before") or {}, case.get("after") or {}
    if before.get("expect") != "fail" or after.get("expect") != "pass":
        return False
    if before.get("signal") in {"oracle_keep", "adopt", "already_green"}:
        return False
    if after.get("signal") in {"oracle_kill", "revert"}:
        return False
    return True


def validate_suite(cases: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(cases)
    ids: list[str] = []
    errors: list[str] = []
    counts = {"oracle_kill": 0, "self_heal_revert": 0, "self_build_revert": 0}
    for i, c in enumerate(rows):
        cid = str(c.get("id") or "")
        if not cid:
            errors.append(f"row {i}: missing id")
            continue
        if cid in ids:
            errors.append(f"row {i}: duplicate id {cid}")
        ids.append(cid)
        if not case_discriminates(c):
            errors.append(f"{cid}: does not discriminate")
        src = c.get("source")
        if src in counts:
            counts[src] += 1
        extra = set(c) - set(_CASE_KEYS)
        if extra:
            errors.append(f"{cid}: non-compact keys {sorted(extra)[:6]}")
    # Append-only: ids must be unique and in file order, no holes required
    # beyond the committed prefixes KC-oracle- / KC-heal- / KC-build-.
    return {
        "ok": not errors,
        "n": len(rows),
        "n_unique": len(set(ids)),
        "counts": counts,
        "ids": ids,
        "errors": errors,
    }


def load_cases(path: Path | None = None) -> list[dict[str, Any]]:
    p = path or CASES_PATH
    out: list[dict[str, Any]] = []
    if not p.is_file():
        return out
    with p.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            out.append(json.loads(line))
    return out


def active_cases() -> list[dict[str, Any]]:
    """Live suite on treatment; empty on control or when the switch is off."""
    if not curriculum_enabled():
        return []
    return load_cases()


def recorded_fail_mutations() -> frozenset[str]:
    return frozenset(c["mutation"] for c in active_cases() if c.get("mutation"))


def append_case(case: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Append one discriminating case. Refuses duplicates and non-discriminating rows."""
    p = path or CASES_PATH
    existing = load_cases(p)
    ids = {c.get("id") for c in existing}
    if case.get("id") in ids:
        return {"ok": False, "reason": "id_exists", "n": len(existing)}
    if not case_discriminates(case):
        return {"ok": False, "reason": "does_not_discriminate", "n": len(existing)}
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(case, ensure_ascii=False, separators=(",", ":")) + "\n")
    return {"ok": True, "n": len(existing) + 1, "id": case["id"]}


def compact_oracle_kill(row: dict[str, Any], seq: int) -> dict[str, Any]:
    kills = row.get("kills") or []
    if not isinstance(kills, list):
        kills = [str(kills)]
    return {
        "id": f"KC-oracle-{seq:04d}",
        "source": "oracle_kill",
        "ts": row.get("ts") or "",
        "cycle_id": row.get("cycle_id") or "",
        "kind": row.get("kind") or "",
        "mutation": _preview(str(row.get("mutation") or ""), 200),
        "kills": [str(k) for k in kills][:12],
        "before": {"expect": "fail", "signal": "oracle_kill"},
        "after": {"expect": "pass", "signal": "baseline_without_mutation"},
    }


def compact_heal_revert(row: dict[str, Any], seq: int) -> dict[str, Any]:
    knob = str(row.get("knob") or row.get("id") or "self_heal")
    mutation = f"self_heal:{knob}:{row.get('from')!r}->{row.get('to')!r}"
    return {
        "id": f"KC-heal-{seq:04d}",
        "source": "self_heal_revert",
        "ts": row.get("ts") or "",
        "cycle_id": row.get("cycle_id") or "",
        "kind": "self_heal_revert",
        "mutation": _preview(mutation, 200),
        "kills": [str(row.get("reason") or "revert")],
        "before": {"expect": "fail", "signal": "revert"},
        "after": {"expect": "pass", "signal": "post_revert_baseline"},
    }


def compact_build_revert(key: str, row: dict[str, Any], seq: int) -> dict[str, Any]:
    bid = str(row.get("id") or key)
    return {
        "id": f"KC-build-{seq:04d}",
        "source": "self_build_revert",
        "ts": "",
        "cycle_id": row.get("cycle_id") or "",
        "kind": "self_build_revert",
        "mutation": _preview(f"self_build:{bid}", 200),
        "kills": ["reverted"],
        "before": {"expect": "fail", "signal": "revert"},
        "after": {"expect": "pass", "signal": "post_revert_baseline"},
    }
