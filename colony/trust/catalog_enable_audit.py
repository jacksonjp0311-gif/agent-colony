"""Every catalog entry enabled after the shipped baseline must be Oracle-backed.

An entry enabled since ``tests/fixtures/catalog_baseline_enabled.txt`` is legal only if
the Oracle log holds a ``passed: true`` row for that mutation (hard_enable / stem_enable)
AND the lesson log holds a keep for it. Pure functions; the live check is
``scripts/audit_catalog_enables.py``. Read-only: nothing is written, no gate changes.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "tests" / "fixtures" / "catalog_baseline_enabled.txt"
LEMMA = ROOT / "society" / "benchmarks" / "artifacts" / "lemma_impl.py"
STEM = ROOT / "society" / "benchmarks" / "artifacts" / "kinematics_impl.py"
ENABLE_KINDS = {"hard": "hard_enable", "stem": "stem_enable"}


def catalog_flags(src: str, list_name: str) -> dict[str, bool]:
    """name -> enabled, read from source with ast (never executed)."""
    out: dict[str, bool] = {}
    for node in ast.walk(ast.parse(src)):
        tgt = getattr(node, "target", None) if isinstance(node, ast.AnnAssign) else (
            node.targets[0] if isinstance(node, ast.Assign) and node.targets else None)
        if not (isinstance(tgt, ast.Name) and tgt.id == list_name and isinstance(node.value, ast.List)):
            continue
        for elt in node.value.elts:
            if (isinstance(elt, ast.Tuple) and len(elt.elts) >= 3 and isinstance(elt.elts[0], ast.Constant)
                    and isinstance(elt.elts[-1], ast.Constant) and isinstance(elt.elts[-1].value, bool)):
                out[str(elt.elts[0].value)] = elt.elts[-1].value
    return out


def load_baseline(path: Path | None = None) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {"hard": set(), "stem": set()}
    for ln in (path or BASELINE).read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#") and ":" in ln:
            k, n = ln.split(":", 1)
            out.setdefault(k, set()).add(n)
    return out


def current_enabled(lemma_src: str | None = None, stem_src: str | None = None) -> dict[str, set[str]]:
    h = catalog_flags(lemma_src if lemma_src is not None else LEMMA.read_text(encoding="utf-8"), "HARD_TIER_LEMMAS")
    s = catalog_flags(stem_src if stem_src is not None else STEM.read_text(encoding="utf-8"), "STEM_CHECKS")
    return {"hard": {n for n, e in h.items() if e}, "stem": {n for n, e in s.items() if e}}


def new_enables(baseline: Mapping[str, set[str]], now: Mapping[str, set[str]]) -> dict[str, set[str]]:
    return {k: set(now.get(k, set())) - set(baseline.get(k, set())) for k in ("hard", "stem")}


def audit(enables: Mapping[str, Iterable[str]], oracle_rows: Iterable[Mapping[str, Any]],
          lesson_rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """ok only if every new enable has an Oracle pass (right kind) and a keep lesson."""
    passed = {(str(r.get("mutation")), str(r.get("kind"))) for r in oracle_rows if r.get("passed") is True}
    kept = {str(r.get("mutation") or "") for r in lesson_rows
            if str(r.get("decision") or "").lower() == "keep" or str(r.get("type") or "").lower() == "keep"}
    unbacked: list[dict[str, Any]] = []
    for pack, names in enables.items():
        kind = ENABLE_KINDS[pack]
        for n in sorted(names):
            miss = [m for m, ok in (("oracle_pass", (n, kind) in passed), ("keep_lesson", n in kept)) if not ok]
            if miss:
                unbacked.append({"pack": pack, "name": n, "missing": miss})
    return {"ok": not unbacked, "unbacked": unbacked,
            "n_new_enables": sum(len(list(v)) for v in enables.values())}


def _rows(p: Path) -> list[dict[str, Any]]:
    if not p.is_file():
        return []
    out: list[dict[str, Any]] = []
    for x in p.read_text(encoding="utf-8").splitlines():
        if x.strip():
            try:
                out.append(json.loads(x))
            except ValueError:
                continue
    return out


def live_audit(root: Path | None = None) -> dict[str, Any]:
    """Audit the live tree: catalogs vs data/commons/oracle.jsonl and lessons.jsonl (read-only).

    Used by ``scripts/audit_catalog_enables.py`` and by the trust gate check
    ``catalog_enables_oracle_backed``. Any error reading the catalogs fails closed.
    """
    r = root or ROOT
    try:
        enables = new_enables(load_baseline(r / BASELINE.relative_to(ROOT)),
                              current_enabled((r / LEMMA.relative_to(ROOT)).read_text(encoding="utf-8"),
                                              (r / STEM.relative_to(ROOT)).read_text(encoding="utf-8")))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "unbacked": [], "n_new_enables": 0, "error": f"catalog_unreadable: {exc}"}
    res = audit(enables, _rows(r / "data" / "commons" / "oracle.jsonl"),
                _rows(r / "data" / "commons" / "lessons.jsonl"))
    res["new_enables"] = {k: sorted(v) for k, v in enables.items()}
    return res
