"""Tests for the governed Agent Colony MCP server (colony/mcp_server.py)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from colony import mcp_server
from colony.tools.symbiotic_exchange import read_nexus_priors


def test_initialize_and_list_tools(tmp_path: Path) -> None:
    r1 = mcp_server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test"}},
        },
        root=tmp_path,
    )
    assert r1 is not None
    assert r1["result"]["serverInfo"]["name"] == "agent-colony"

    r2 = mcp_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, root=tmp_path)
    assert r2 is not None
    names = {t["name"] for t in r2["result"]["tools"]}
    assert names == {
        "colony_status",
        "colony_sense",
        "colony_recall",
        "colony_submit_prior",
        "colony_verify_invariants",
    }
    # Keep names short enough for strict host 64-char prefixed tool limits.
    assert all(len(n) <= 32 for n in names)


def test_submit_prior_isolates_writer_and_never_authorizes(tmp_path: Path) -> None:
    res = mcp_server.tool_submit_prior(
        {
            "source": "antigravity",
            "kind": "conjecture_prior",
            "fingerprint": "fp_pell_991_screen",
            "outcome": "prior",
            "summary": "Flag finite-window Pell-991 check for symbolic escalation.",
            "evidence": ["perci:exact:pass"],
        },
        root=tmp_path,
    )
    assert res["ok"] is True
    rec = res["record"]
    assert rec["authorized"] is False
    assert rec["authority_transfer"] is False
    assert rec["status"] == "prior_only"
    assert rec["scope"] == "external_prior"

    nexus_file = tmp_path / "data" / "commons" / "exchange_nexus.jsonl"
    assert nexus_file.exists()
    # One writer per file: never touches exchange.jsonl or crystallized.jsonl.
    assert not (tmp_path / "data" / "commons" / "exchange.jsonl").exists()
    assert not (tmp_path / "data" / "commons" / "crystallized.jsonl").exists()

    priors = read_nexus_priors(limit=10, path=nexus_file)
    assert len(priors) == 1
    assert priors[0]["fingerprint"] == "fp_pell_991_screen"

    inv = mcp_server.tool_verify_invariants(root=tmp_path)
    assert inv["ok"] is True
    assert inv["checks"]["one_writer_per_file_isolated"] is True
    assert inv["checks"]["all_nexus_priors_non_authorizing"] is True


def test_submit_prior_rejects_spoofed_internal_sources(tmp_path: Path) -> None:
    for bad in ("colony", "oracle", "human", "authorize"):
        with pytest.raises(ValueError, match="spoof"):
            mcp_server.tool_submit_prior(
                {"source": bad, "fingerprint": "x", "summary": "attempt"},
                root=tmp_path,
            )


def test_submit_prior_rejects_invalid_kind_and_outcome(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="kind"):
        mcp_server.tool_submit_prior(
            {"source": "codex", "kind": "authorize_keep", "fingerprint": "x", "summary": "bad"},
            root=tmp_path,
        )
    with pytest.raises(ValueError, match="outcome"):
        mcp_server.tool_submit_prior(
            {"source": "codex", "outcome": "kept", "fingerprint": "x", "summary": "bad"},
            root=tmp_path,
        )


def test_status_and_recall_read_only(tmp_path: Path) -> None:
    st = mcp_server.tool_status(root=tmp_path)
    assert st["ok"] is True
    assert st["counts"]["exchange_nexus"] == 0
    rc = mcp_server.tool_recall(limit=5, root=tmp_path)
    assert rc["ok"] is True
    assert rc["recent_nexus_priors"] == []


def test_stdio_process_roundtrip() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    msgs = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "colony_verify_invariants", "arguments": {}}}),
        ]
    ) + "\n"
    run = subprocess.run(
        [sys.executable, "-B", "-m", "colony.mcp_server"],
        input=msgs,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
        timeout=30,
    )
    assert run.returncode == 0, run.stderr
    replies = [json.loads(line) for line in run.stdout.splitlines() if line.strip()]
    assert len(replies) == 3
    assert replies[0]["result"]["serverInfo"]["name"] == "agent-colony"
    assert len(replies[1]["result"]["tools"]) == 5
    body = json.loads(replies[2]["result"]["content"][0]["text"])
    assert body["ok"] is True
