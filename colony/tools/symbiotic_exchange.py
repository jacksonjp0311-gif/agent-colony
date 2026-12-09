"""Symbiotic exchange — pure-Python receipts between systems.

Each system appends measured failures/residuals. The other tails the file
and treats foreign fingerprints as additional prior. Fail-open.
No new dependencies. No authority transfer.
"""
from __future__ import annotations
from typing import Any, Dict, List
from pathlib import Path
import json
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent.parent.parent
EXCHANGE = ROOT / "data" / "commons" / "exchange.jsonl"
# Item 116: one writer per file. The evolve job is the only writer of exchange.jsonl;
# the Colony watch job sets COLONY_EXCHANGE_FILE to its own file
# (data/commons/exchange_watch.jsonl), which evolve folds in append-only.
WATCH_EXCHANGE = ROOT / "data" / "commons" / "exchange_watch.jsonl"
# Dedicated append-only prior channel for external MCP / NEXUS GATE callers (one writer per file).
NEXUS_EXCHANGE = ROOT / "data" / "commons" / "exchange_nexus.jsonl"


def write_path() -> Path:
    import os
    rel = (os.environ.get("COLONY_EXCHANGE_FILE") or "").strip()
    return (ROOT / rel) if rel else EXCHANGE

def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()

def _event_id(source: str, kind: str, fingerprint: str, outcome: str, ts: str, extra: dict | None) -> str:
    import hashlib
    raw = "|".join([source, kind, fingerprint, outcome, ts, json.dumps(extra or {}, sort_keys=True)])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _revision() -> str:
    try:
        import subprocess
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True).strip()
    except Exception:
        return ""


def append_receipt(source: str, kind: str, fingerprint: str, outcome: str, extra: Dict[str, Any] | None = None) -> None:
    """Append one receipt with an immutable event id.

    Dedup on event_id. Two trials with the same fingerprint stay distinct
    because ts and extra differ. Fail-open.
    """
    try:
        dest = write_path()
        dest.parent.mkdir(parents=True, exist_ok=True)
        ts = _utc()
        rec = {
            "ts": ts,
            "source": source,
            "lineage": source,
            "kind": kind,
            "fingerprint": str(fingerprint),
            "outcome": outcome,
            "event_id": _event_id(source, kind, str(fingerprint), outcome, ts, extra),
            "revision": _revision(),
            "scope": "local",
        }
        if extra:
            rec["extra"] = extra
            if extra.get("experiment_id"):
                rec["experiment_id"] = extra["experiment_id"]
        if dest.exists():
            for line in dest.read_text(encoding="utf-8").splitlines()[-200:]:
                try:
                    old = json.loads(line)
                    if old.get("event_id") and old.get("event_id") == rec["event_id"]:
                        return
                except Exception:
                    continue
        with dest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass

def foreign_fingerprints(my_source: str, limit: int = 200) -> List[str]:
    """Fingerprints written by any source other than my_source."""
    if not EXCHANGE.exists():
        return []
    out = []
    try:
        for line in EXCHANGE.read_text(encoding="utf-8").splitlines()[-limit:]:
            try:
                rec = json.loads(line)
                if (rec.get("source") != my_source
                        and rec.get("fingerprint")
                        and rec.get("outcome") in ("reverted", "failed", "failure")):
                    out.append(str(rec["fingerprint"]))
            except Exception:
                continue
    except Exception:
        pass
    return out

def foreign_penalty(fingerprint: str, my_source: str = "colony") -> int:
    """Extra penalty if this fingerprint appears in foreign receipts."""
    fps = foreign_fingerprints(my_source)
    count = sum(1 for fp in fps if fp == fingerprint)
    return -min(count * 30, 120)


def agreed_prior(fingerprint: str) -> int:
    """Small bonus if dream marked this fingerprint agreed. Prior, not a keep."""
    try:
        import json
        from pathlib import Path as P
        store = P(__file__).resolve().parent.parent.parent / "data" / "commons" / "crystallized.jsonl"
        if not store.exists() or not fingerprint:
            return 0
        for line in store.read_text(encoding="utf-8").splitlines()[-64:]:
            try:
                rec = json.loads(line)
                if rec.get("fingerprint") == fingerprint and rec.get("agreed"):
                    return 40
            except Exception:
                continue
        return 0
    except Exception:
        return 0


def read_nexus_priors(limit: int = 50, path: Path | None = None) -> List[Dict[str, Any]]:
    """Read recent external MCP / NEXUS GATE prior receipts.

    Priors only; never verdicts or authorizations. Fail-open returns [].
    """
    src = path or NEXUS_EXCHANGE
    if not src.exists():
        return []
    out: List[Dict[str, Any]] = []
    try:
        for line in src.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict) and rec.get("authorized") is False:
                    out.append(rec)
            except Exception:
                continue
    except Exception:
        return []
    return out


def kept_prior(fingerprint: str) -> int:
    """Bonus if a kept record matches this fingerprint or its knob.

    A verified adopt is a prior on the next proposal. Not a keep.
    Fail-open returns 0.
    """
    try:
        import json
        from pathlib import Path as P
        if not fingerprint:
            return 0
        store = P(__file__).resolve().parent.parent.parent / "data" / "commons" / "crystallized.jsonl"
        if not store.exists():
            return 0
        knob = str(fingerprint).split(":")[0]
        for line in store.read_text(encoding="utf-8").splitlines()[-128:]:
            try:
                rec = json.loads(line)
                if rec.get("category") != "kept":
                    continue
                fp = str(rec.get("fingerprint") or "")
                if fp == fingerprint or fp.startswith(knob + ":"):
                    return 60
            except Exception:
                continue
        return 0
    except Exception:
        return 0


def foreign_kept_prior(fingerprint: str, my_source: str = "colony") -> int:
    """Capped prior only for a foreign record that is a confirmed keep.

    Exact fingerprint. Outcome must be kept or adopted.
    A proposal, a revert, a dream, or a prefix match is not a reward.
    Fail-open returns 0. Capped at 40.
    """
    try:
        import json
        from pathlib import Path as P
        if not fingerprint:
            return 0
        store = P(__file__).resolve().parent.parent.parent / "data" / "commons" / "evidence_view.jsonl"
        if not store.exists():
            store = P(__file__).resolve().parent.parent.parent / "data" / "commons" / "exchange.jsonl"
        if not store.exists():
            return 0
        for line in store.read_text(encoding="utf-8").splitlines()[-400:]:
            try:
                rec = json.loads(line)
                if rec.get("source") == my_source:
                    continue
                if str(rec.get("fingerprint") or "") != fingerprint:
                    continue
                if rec.get("outcome") not in ("kept", "adopted"):
                    continue
                return 40
            except Exception:
                continue
        return 0
    except Exception:
        return 0


def read_nexus_priors(limit: int = 50, path: Path | None = None) -> List[Dict[str, Any]]:
    """Read recent external MCP / NEXUS GATE prior receipts.

    Priors only; never verdicts or authorizations. Fail-open returns [].
    """
    src = path or NEXUS_EXCHANGE
    if not src.exists():
        return []
    out: List[Dict[str, Any]] = []
    try:
        for line in src.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if isinstance(rec, dict) and rec.get("authorized") is False:
                    out.append(rec)
            except Exception:
                continue
    except Exception:
        return []
    return out
