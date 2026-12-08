"""Back-to-back evolve chaining: decision logic and workflow contract."""
from __future__ import annotations

from pathlib import Path

import pytest

import colony.chain_next as CN

WF = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "colony-evolve.yml"


def _run(rid, status="completed", conclusion="success", branch="main"):
    return {"id": rid, "status": status, "conclusion": conclusion, "head_branch": branch}


def test_kill_switch_default_on():
    assert CN.kill_switch_off(None) is False
    assert CN.kill_switch_off("") is False
    assert CN.kill_switch_off("on") is False
    assert CN.kill_switch_off("ON") is False
    assert CN.kill_switch_off("off") is True
    assert CN.kill_switch_off("OFF") is True
    assert CN.kill_switch_off(" off ") is True


def test_dispatch_when_default_on_and_main_clear():
    ok, reason = CN.should_dispatch(
        chain_var=None,
        ref="refs/heads/main",
        current_run_id=11,
        other_active=[_run(11, status="in_progress", conclusion="")],
        prior_completed=[_run(10, conclusion="success")],
        current_evolve_result="success",
    )
    assert ok is True and reason == "ok"


def test_skip_when_kill_switch_off():
    ok, reason = CN.should_dispatch(
        chain_var="off",
        ref="main",
        current_run_id=11,
        other_active=[],
        prior_completed=[],
        current_evolve_result="success",
    )
    assert ok is False and reason == "kill_switch"


def test_skip_when_not_main():
    ok, reason = CN.should_dispatch(
        chain_var="",
        ref="refs/heads/chain-and-caps",
        current_run_id=11,
        other_active=[],
        prior_completed=[],
        current_evolve_result="success",
    )
    assert ok is False and reason == "not_main"


def test_skip_if_another_run_queued_or_in_progress():
    ok, reason = CN.should_dispatch(
        chain_var="",
        ref="main",
        current_run_id=11,
        other_active=[_run(12, status="queued", conclusion="")],
        prior_completed=[],
        current_evolve_result="success",
    )
    assert ok is False and reason == "already_active"
    ok, reason = CN.should_dispatch(
        chain_var="",
        ref="main",
        current_run_id=11,
        other_active=[_run(13, status="in_progress", conclusion="")],
        prior_completed=[],
        current_evolve_result="success",
    )
    assert ok is False and reason == "already_active"


def test_current_run_does_not_count_as_already_active():
    ok, reason = CN.should_dispatch(
        chain_var="",
        ref="main",
        current_run_id=11,
        other_active=[_run(11, status="in_progress", conclusion="")],
        prior_completed=[],
        current_evolve_result="success",
    )
    assert ok is True and reason == "ok"


def test_chain_after_single_or_double_failure():
    ok, reason = CN.should_dispatch(
        chain_var="",
        ref="main",
        current_run_id=11,
        other_active=[],
        prior_completed=[_run(10, conclusion="success")],
        current_evolve_result="failure",
    )
    assert ok is True and reason == "ok"
    ok, reason = CN.should_dispatch(
        chain_var="",
        ref="main",
        current_run_id=13,
        other_active=[],
        prior_completed=[
            _run(12, conclusion="failure"),
            _run(11, conclusion="success"),
        ],
        current_evolve_result="failure",
    )
    assert ok is True and reason == "ok"


def test_stop_after_three_consecutive_failures():
    ok, reason = CN.should_dispatch(
        chain_var="",
        ref="main",
        current_run_id=13,
        other_active=[],
        prior_completed=[
            _run(12, conclusion="failure"),
            _run(11, conclusion="timed_out"),
            _run(10, conclusion="success"),
        ],
        current_evolve_result="failure",
    )
    assert ok is False and reason == "consecutive_failures"


def test_cancelled_runs_do_not_count_toward_streak():
    # Two real failures around a cancelled run: still chain.
    assert CN.consecutive_failure_streak(
        [_run(12, conclusion="cancelled"), _run(11, conclusion="failure")],
        "failure",
    ) == 2
    # A success after failures resets.
    assert CN.consecutive_failure_streak(
        [_run(12, conclusion="failure"), _run(11, conclusion="failure")],
        "success",
    ) == 0


def test_dispatch_inputs_never_authorize():
    inputs = CN.dispatch_inputs()
    assert inputs["authorize"] == "false"
    assert inputs["cycles"] == "3"
    assert inputs["run_control"] == "true"
    with pytest.raises(ValueError, match="never dispatch with authorize"):
        CN.dispatch_inputs(authorize="true")
    with pytest.raises(ValueError, match="never dispatch with authorize"):
        CN.dispatch_inputs(authorize="TRUE")


def test_workflow_chains_on_main_with_kill_switch_and_actions_write():
    s = WF.read_text(encoding="utf-8")
    assert "chain-next:" in s
    assert "colony.chain_next" in s or "colony/chain_next.py" in s
    assert "vars.COLONY_CHAIN" in s
    assert "actions: write" in s
    # The chain job itself must not run the Authorizer, and the dispatch
    # must hard-code authorize=false.
    assert "EVOLVE_RESULT: ${{ needs.evolve.result }}" in s
    assert "CURRENT_RUN_ID: ${{ github.run_id }}" in s
    chain = s[s.index("chain-next:"):]
    assert "authorize=true" not in chain
    assert "inputs.authorize" not in chain
    # Always run after the evolve jobs, including on failure, only on main.
    header = chain.split("steps:")[0]
    assert "always()" in header
    assert "github.ref == 'refs/heads/main'" in header
    # Concurrency still serializes the evolve group (no pile-up of overlapping evolves).
    assert "group: colony-evolve" in s
    assert "cancel-in-progress: false" in s


def test_list_statuses_cover_active_including_pending():
    assert "pending" in CN.ACTIVE_LIST_STATUSES
    assert set(CN.ACTIVE_LIST_STATUSES) >= set(CN._ACTIVE_STATUSES)


def test_pending_run_blocks_dispatch():
    ok, reason = CN.should_dispatch(
        chain_var=None, ref="refs/heads/main", current_run_id=1,
        other_active=[{"id": 2, "status": "pending"}], prior_completed=[],
        current_evolve_result="success",
    )
    assert (ok, reason) == (False, "already_active")


def test_main_queries_pending(monkeypatch):
    seen = []
    def fake_list(repo, status, token):
        seen.append(status)
        return [{"id": 9, "status": "pending"}] if status == "pending" else []
    monkeypatch.setattr(CN, "_list_runs", fake_list)
    monkeypatch.setattr(CN, "_dispatch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("dispatched")))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("CURRENT_RUN_ID", "1")
    monkeypatch.delenv("COLONY_CHAIN", raising=False)
    assert CN.main() == 0
    assert "pending" in seen


def test_current_run_result_matches_run_level_conclusion():
    import json as _j
    ok = _j.dumps({"evolve": {"result": "success"}, "evolve-control": {"result": "success"}, "twin-scoreboard": {"result": "skipped"}})
    assert CN.current_run_result(ok, "success") == "success"
    ctrl_fail = _j.dumps({"evolve": {"result": "success"}, "evolve-control": {"result": "failure"}})
    assert CN.current_run_result(ctrl_fail, "success") == "failure"
    assert CN.current_run_result("", "failure") == "failure"
    assert CN.current_run_result("not json", "success") == "success"


def test_streak_counts_current_like_prior_runs():
    import json as _j
    prior = [{"conclusion": "failure"}, {"conclusion": "failure"}]
    cur = CN.current_run_result(_j.dumps({"evolve": {"result": "success"}, "evolve-control": {"result": "failure"}}), "success")
    assert CN.consecutive_failure_streak(prior, cur) == 3
    cur_ok = CN.current_run_result(_j.dumps({"evolve": {"result": "success"}, "evolve-control": {"result": "success"}}), "success")
    assert CN.consecutive_failure_streak(prior, cur_ok) == 0


def test_workflow_passes_needs_json():
    from pathlib import Path
    s = Path(".github/workflows/colony-evolve.yml").read_text()
    assert "NEEDS_JSON: ${{ toJSON(needs) }}" in s


# --- ghost runs (queued forever with zero jobs, e.g. 47900045623) ---------
from datetime import datetime, timezone

_NOW = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)
_CUR = {"id": 100, "status": "in_progress", "created_at": "2026-12-08T04:30:00Z"}
_GHOST = {"id": 47900045623, "status": "queued", "created_at": "2026-12-07T19:19:33Z"}


def _split(runs, jobs=0, now=_NOW):
    return CN.split_ghost_runs(runs, 100, now=now, job_count=lambda r: jobs)


def test_ghost_queued_zero_jobs_old_is_ignored():
    kept, ghosts = _split([_CUR, _GHOST])
    assert [g["id"] for g in ghosts] == [47900045623]
    ok, reason = CN.should_dispatch(
        chain_var=None, ref="refs/heads/main", current_run_id=100,
        other_active=kept, prior_completed=[], current_evolve_result="success",
    )
    assert (ok, reason) == (True, "ok")


@pytest.mark.parametrize("status", ["pending", "requested"])
def test_ghost_pending_and_requested_also_ignored(status):
    kept, ghosts = _split([_CUR, dict(_GHOST, status=status)])
    assert len(ghosts) == 1


def test_run_with_jobs_still_active():
    kept, ghosts = _split([_CUR, _GHOST], jobs=2)
    assert ghosts == []
    assert any(r["id"] == 47900045623 for r in kept)


def test_young_zero_job_run_still_active():
    young = dict(_GHOST, created_at="2026-12-08T05:30:00Z")
    cur = dict(_CUR, created_at="2026-12-08T05:45:00Z")
    kept, ghosts = _split([cur, young])
    assert ghosts == []


def test_pending_run_created_after_current_still_active():
    # A real run James started while this one runs: older than 60 min but
    # created after the current run, so it is waiting its turn (PR #27).
    cur = dict(_CUR, created_at="2026-12-08T03:00:00Z")
    waiting = {"id": 7, "status": "pending", "created_at": "2026-12-08T04:00:00Z"}
    kept, ghosts = _split([cur, waiting])
    assert ghosts == []
    ok, reason = CN.should_dispatch(
        chain_var=None, ref="refs/heads/main", current_run_id=100,
        other_active=kept, prior_completed=[], current_evolve_result="success",
    )
    assert (ok, reason) == (False, "already_active")


def test_in_progress_and_waiting_never_ghost():
    for status in ("in_progress", "waiting"):
        kept, ghosts = _split([_CUR, dict(_GHOST, status=status)])
        assert ghosts == []


def test_unknown_job_count_or_timestamps_count_as_active():
    kept, ghosts = _split([_CUR, _GHOST], jobs=None)
    assert ghosts == []
    kept, ghosts = _split([_CUR, dict(_GHOST, created_at=None)])
    assert ghosts == []
    # Current run not in the list: no reference time, nothing is a ghost.
    kept, ghosts = _split([_GHOST])
    assert ghosts == []

    def boom(r):
        raise RuntimeError("api down")
    kept, ghosts = CN.split_ghost_runs([_CUR, _GHOST], 100, now=_NOW, job_count=boom)
    assert ghosts == []


def test_main_ignores_ghost_and_dispatches(monkeypatch, capsys):
    def fake_list(repo, status, token):
        if status == "in_progress":
            return [dict(_CUR, created_at="2026-12-08T04:30:00Z")]
        if status == "queued":
            return [_GHOST]
        return []
    sent = []
    monkeypatch.setattr(CN, "_list_runs", fake_list)
    monkeypatch.setattr(CN, "_job_count", lambda repo, token, rid: 0)
    monkeypatch.setattr(CN, "_dispatch", lambda repo, token, inputs: sent.append(dict(inputs)))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("CURRENT_RUN_ID", "100")
    monkeypatch.setenv("EVOLVE_RESULT", "success")
    monkeypatch.delenv("NEEDS_JSON", raising=False)
    monkeypatch.delenv("COLONY_CHAIN", raising=False)
    assert CN.main() == 0
    out = capsys.readouterr().out
    assert "ignore ghost run id=47900045623" in out
    assert len(sent) == 1 and sent[0]["authorize"] == "false"
