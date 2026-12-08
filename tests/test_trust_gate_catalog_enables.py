"""Trust gate check 7: every pack identity enabled since the baseline is Oracle-backed."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import colony.trust.catalog_enable_audit as CEA
import colony.trust.gate as G


def _tree(tmp: Path, *, oracle: list[dict], lessons: list[dict]) -> Path:
    (tmp / "tests" / "fixtures").mkdir(parents=True)
    (tmp / "tests" / "fixtures" / "catalog_baseline_enabled.txt").write_text("hard:cassini\n")
    art = tmp / "society" / "benchmarks" / "artifacts"
    art.mkdir(parents=True)
    (art / "lemma_impl.py").write_text(
        "HARD_TIER_LEMMAS = [\n ('cassini', f, True),\n ('menon_identity', g, True),\n"
        " ('touchard_congruence', h, False),\n]\n")
    (art / "kinematics_impl.py").write_text("STEM_CHECKS = [\n ('stem_malus_law', 'x', True),\n]\n")
    c = tmp / "data" / "commons"
    c.mkdir(parents=True)
    (c / "oracle.jsonl").write_text("".join(json.dumps(r) + "\n" for r in oracle))
    (c / "lessons.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lessons))
    return tmp


def test_live_audit_backed(tmp_path):
    root = _tree(tmp_path, oracle=[
        {"mutation": "menon_identity", "kind": "hard_enable", "passed": True},
        {"mutation": "stem_malus_law", "kind": "stem_enable", "passed": True},
    ], lessons=[{"mutation": "menon_identity", "decision": "keep"},
                {"mutation": "stem_malus_law", "decision": "keep"}])
    r = CEA.live_audit(root)
    assert r["ok"] is True and r["n_new_enables"] == 2
    assert r["new_enables"] == {"hard": ["menon_identity"], "stem": ["stem_malus_law"]}


def test_live_audit_unbacked_missing_pass_or_keep(tmp_path):
    root = _tree(tmp_path, oracle=[
        {"mutation": "menon_identity", "kind": "hard_enable", "passed": False},
        {"mutation": "stem_malus_law", "kind": "stem_enable", "passed": True},
    ], lessons=[{"mutation": "menon_identity", "decision": "keep"}])
    r = CEA.live_audit(root)
    assert r["ok"] is False
    miss = {u["name"]: u["missing"] for u in r["unbacked"]}
    assert miss == {"menon_identity": ["oracle_pass"], "stem_malus_law": ["keep_lesson"]}


def test_live_audit_fails_closed_on_missing_catalog(tmp_path):
    r = CEA.live_audit(tmp_path)
    assert r["ok"] is False and "catalog_unreadable" in r["error"]


class _P:
    returncode = 0
    stdout = ""


def _gate(monkeypatch, audit_result):
    monkeypatch.setattr(G.subprocess, "run", lambda *a, **k: _P())
    monkeypatch.setattr(G, "manifest_check", lambda: {"ok": True, "files": 1, "mismatch": []})
    monkeypatch.setattr(CEA, "live_audit", lambda root=None: audit_result)
    return G.run_gate(skip_tests=True)


def test_gate_fails_on_unbacked_enable(monkeypatch):
    rep = _gate(monkeypatch, {"ok": False, "n_new_enables": 1,
                              "unbacked": [{"pack": "hard", "name": "x", "missing": ["oracle_pass"]}]})
    chk = next(c for c in rep["checks"] if c["check"] == "catalog_enables_oracle_backed")
    assert chk["ok"] is False and chk["unbacked"][0]["name"] == "x"
    assert "catalog_enables_oracle_backed" in rep["failed"] and rep["ok"] is False


def test_gate_check_passes_when_backed(monkeypatch):
    rep = _gate(monkeypatch, {"ok": True, "n_new_enables": 14, "unbacked": []})
    chk = next(c for c in rep["checks"] if c["check"] == "catalog_enables_oracle_backed")
    assert chk["ok"] is True and chk["n_new_enables"] == 14
    assert "catalog_enables_oracle_backed" not in rep["failed"]

