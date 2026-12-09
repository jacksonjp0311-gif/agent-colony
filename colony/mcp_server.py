"""Governed stdio MCP server for Agent Colony (stdlib only, zero new dependencies).

Exposes Agent Colony to frontier models (Codex, Grok, Antigravity/Gemini, Claude) and
local PEGASUS through NEXUS GATE or any MCP client while preserving all hard boundaries:

* Read-only observation: colony_status, colony_sense, colony_recall, colony_verify_invariants.
* Proposal-only input: colony_submit_prior writes ONLY to data/commons/exchange_nexus.jsonl
  (Item 116 one-writer-per-file rule). It NEVER writes exchange.jsonl, crystallized.jsonl,
  or self_heal.json, and NEVER authorizes a keep. Foreign receipts are priors, not verdicts.

Run:
    python -B -m colony.mcp_server
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VERSION = "0.1.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
ROOT = Path(__file__).resolve().parent.parent

ALLOWED_OUTCOMES = frozenset({"prior", "candidate", "reverted", "failed", "failure", "observed"})
ALLOWED_KINDS = frozenset({"conjecture_prior", "failure_prior", "method_prior", "diagnostic_prior", "holdout_hint"})


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tail_jsonl(path: Path, limit: int = 20) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except json.JSONDecodeError:
            continue
    return out


def _count_jsonl(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())


def _nexus_exchange_path(root: Path | None = None) -> Path:
    base = root or ROOT
    return base / "data" / "commons" / "exchange_nexus.jsonl"


def tool_status(root: Path | None = None) -> dict[str, Any]:
    base = root or ROOT
    commons = base / "data" / "commons"
    self_heal_path = base / "society" / "systems" / "self_heal.json"
    self_heal: dict[str, Any] = {}
    if self_heal_path.exists():
        try:
            self_heal = json.loads(self_heal_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            self_heal = {}
    ext_attr: dict[str, Any] = {}
    try:
        from colony import external_priors
        ext_attr = external_priors.attribution()
    except Exception:  # noqa: BLE001
        ext_attr = {"external_priors": False}
    return {
        "ok": True,
        "server": "agent-colony",
        "version": VERSION,
        "ts": _utc(),
        "counts": {
            "crystallized": _count_jsonl(commons / "crystallized.jsonl"),
            "exchange": _count_jsonl(commons / "exchange.jsonl"),
            "exchange_watch": _count_jsonl(commons / "exchange_watch.jsonl"),
            "exchange_nexus": _count_jsonl(_nexus_exchange_path(base)),
            "lessons": _count_jsonl(commons / "lessons.jsonl"),
        },
        "self_heal": {
            "adopted_count": self_heal.get("adopted_count"),
            "last_event": self_heal.get("event"),
        },
        "external_priors": ext_attr,
        "claim_boundary": "read_only_snapshot_not_authorization",
    }


def tool_sense(limit: int = 5) -> dict[str, Any]:
    limit = max(1, min(int(limit), 50))
    from colony.tools.swarm_facade import query_tools
    return {
        "ok": True,
        "ts": _utc(),
        "sense": query_tools({"action": "sense"}),
        "sensors": query_tools({"action": "sensors"}),
        "failures": query_tools({"action": "failures", "limit": limit}),
        "athanor": query_tools({"action": "athanor"}),
        "claim_boundary": "sensory_evidence_only_not_verdict",
    }


def tool_recall(kind: str = "", limit: int = 10, root: Path | None = None) -> dict[str, Any]:
    limit = max(1, min(int(limit), 50))
    base = root or ROOT
    from colony.tools.swarm_facade import query_tools
    req: dict[str, Any] = {"action": "recall"}
    if kind:
        req["kind"] = str(kind)[:64]
    return {
        "ok": True,
        "ts": _utc(),
        "memory": query_tools(req),
        "recent_crystallized": _tail_jsonl(base / "data" / "commons" / "crystallized.jsonl", limit=limit),
        "recent_nexus_priors": _tail_jsonl(_nexus_exchange_path(base), limit=limit),
        "claim_boundary": "recalled_records_are_priors_not_universal_proof",
    }


def tool_submit_prior(args: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    source = str(args.get("source") or "").strip()
    kind = str(args.get("kind") or "conjecture_prior").strip()
    fingerprint = str(args.get("fingerprint") or "").strip()
    outcome = str(args.get("outcome") or "prior").strip()
    summary = str(args.get("summary") or "").strip()
    evidence = args.get("evidence") or []

    if not source or len(source) > 64:
        raise ValueError("source must be a non-empty string (<= 64 chars)")
    if source.lower() in {"colony", "oracle", "human", "authorize"}:
        raise ValueError("external priors cannot spoof reserved internal sources")
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"kind must be one of: {sorted(ALLOWED_KINDS)}")
    if not fingerprint or len(fingerprint) > 128:
        raise ValueError("fingerprint must be a non-empty string (<= 128 chars)")
    if outcome not in ALLOWED_OUTCOMES:
        raise ValueError(f"outcome must be one of: {sorted(ALLOWED_OUTCOMES)}")
    if not summary or len(summary) > 500:
        raise ValueError("summary must be a non-empty string (<= 500 chars)")
    if not isinstance(evidence, list) or len(evidence) > 12:
        raise ValueError("evidence must be a list of at most 12 short strings")

    ts = _utc()
    clean_ev = [str(e)[:200] for e in evidence]
    raw = "|".join([source, kind, fingerprint, outcome, ts, summary])
    event_id = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    rec = {
        "ts": ts,
        "source": source,
        "lineage": f"nexus:{source}",
        "kind": kind,
        "fingerprint": fingerprint,
        "outcome": outcome,
        "summary": summary,
        "evidence": clean_ev,
        "event_id": event_id,
        "scope": "external_prior",
        "status": "prior_only",
        "authorized": False,
        "authority_transfer": False,
    }

    dest = _nexus_exchange_path(root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, sort_keys=True, ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "written_to": str(dest),
        "event_id": event_id,
        "record": rec,
        "claim_boundary": "prior_recorded_only_oracle_and_human_authorize_required_for_keep",
    }


def tool_verify_invariants(root: Path | None = None) -> dict[str, Any]:
    base = root or ROOT
    nexus_path = _nexus_exchange_path(base)
    exchange_path = base / "data" / "commons" / "exchange.jsonl"
    crystallized_path = base / "data" / "commons" / "crystallized.jsonl"

    one_writer_isolated = nexus_path.resolve() != exchange_path.resolve() and nexus_path.resolve() != crystallized_path.resolve()
    all_priors_unauth = True
    bad_records = 0
    for rec in _tail_jsonl(nexus_path, limit=500):
        if rec.get("authorized") is not False or rec.get("authority_transfer") is not False:
            all_priors_unauth = False
            bad_records += 1

    checks = {
        "one_writer_per_file_isolated": one_writer_isolated,
        "all_nexus_priors_non_authorizing": all_priors_unauth,
        "bad_nexus_records": bad_records,
        "nexus_exchange_path": str(nexus_path),
    }
    return {
        "ok": one_writer_isolated and all_priors_unauth,
        "ts": _utc(),
        "checks": checks,
        "claim_boundary": "structural_invariant_check_not_proof_of_capability",
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "colony_status",
        "description": "Read-only snapshot of Agent Colony counts (crystallized, exchange, lessons), self-heal adoptions, and external-priors attribution.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "colony_sense",
        "description": "Read-only sensory snapshot of Agent Colony: sensors, recent failures, and Athanor H7 coherence signal.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5}},
            "additionalProperties": False,
        },
    },
    {
        "name": "colony_recall",
        "description": "Read-only recall from Agent Colony memory organ, recent crystallized keeps, and recent external nexus priors.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "maxLength": 64, "default": ""},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "colony_submit_prior",
        "description": "Submit a non-authorizing external prior receipt (from Codex, Grok, Antigravity, PEGASUS) into data/commons/exchange_nexus.jsonl. Proposal/prior only; never authorizes a keep.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "minLength": 1, "maxLength": 64},
                "kind": {"type": "string", "enum": sorted(ALLOWED_KINDS), "default": "conjecture_prior"},
                "fingerprint": {"type": "string", "minLength": 1, "maxLength": 128},
                "outcome": {"type": "string", "enum": sorted(ALLOWED_OUTCOMES), "default": "prior"},
                "summary": {"type": "string", "minLength": 1, "maxLength": 500},
                "evidence": {"type": "array", "items": {"type": "string"}, "maxItems": 12, "default": []},
            },
            "required": ["source", "fingerprint", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "colony_verify_invariants",
        "description": "Verify Agent Colony MCP boundary invariants: one-writer-per-file isolation and zero unauthorized promotions in exchange_nexus.jsonl.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


def dispatch_tool(name: str, args: dict[str, Any] | None, *, root: Path | None = None) -> dict[str, Any]:
    a = args or {}
    if name == "colony_status":
        return tool_status(root=root)
    if name == "colony_sense":
        return tool_sense(limit=int(a.get("limit", 5)))
    if name == "colony_recall":
        return tool_recall(kind=str(a.get("kind", "")), limit=int(a.get("limit", 10)), root=root)
    if name == "colony_submit_prior":
        return tool_submit_prior(a, root=root)
    if name == "colony_verify_invariants":
        return tool_verify_invariants(root=root)
    raise ValueError(f"unknown tool: {name}")


def handle_request(req: dict[str, Any], *, root: Path | None = None) -> dict[str, Any] | None:
    if "id" not in req:
        return None
    rid = req.get("id")
    method = req.get("method")
    try:
        if method == "initialize":
            want = (req.get("params") or {}).get("protocolVersion")
            proto = want if want in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            result: Any = {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agent-colony", "version": VERSION},
                "instructions": (
                    "Agent Colony governed MCP bridge. Read-only inspection plus non-authorizing "
                    "external prior submission (exchange_nexus.jsonl). Foreign receipts are priors, "
                    "never verdicts; Oracle and human authorization remain required for any keep."
                ),
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            p = req.get("params") or {}
            payload = dispatch_tool(str(p.get("name") or ""), p.get("arguments") or {}, root=root)
            result = {"content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}]}
        elif method in ("resources/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}
    except (ValueError, TypeError, KeyError) as exc:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": str(exc)}}
    except Exception as exc:  # noqa: BLE001
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Internal error: {exc}"}}


def serve(*, root: Path | None = None) -> None:
    for raw in iter(sys.stdin.buffer.readline, b""):
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            out = handle_request(req, root=root)
        if out is not None:
            sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve()
