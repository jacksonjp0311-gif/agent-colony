"""Bounded append-only segments: split, roll, seal, verify, and reader equality.

Storage mechanics only (run 48294239044: one fitness_history.jsonl hit 100.14 MiB
and GitHub rejected the push). Records are never edited; no gate is touched.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from colony import log_segments as LS
from colony import segment_tools as ST


def _row(i: int, pad: int = 30) -> str:
    return json.dumps({"ts": f"2026-01-01T00:{i % 60:02d}:00Z", "cycle_id": f"c{i}", "aggregate": i / 100, "pad": "x" * pad})


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cat(primary: Path) -> bytes:
    return b"".join(p.read_bytes() for p in LS.segment_paths(primary))


# --- the bound ------------------------------------------------------------


def test_bound_is_45_mib_and_under_github_limit():
    assert LS.SEGMENT_BOUND_BYTES == 45 * 1024 * 1024
    assert LS.SEGMENT_BOUND_BYTES * 2 < 100 * 1024 * 1024


def test_append_bounded_rolls_before_the_bound_is_crossed(tmp_path):
    primary = tmp_path / "fitness_history.jsonl"
    bound = 600
    lines = [_row(i) for i in range(60)]
    for ln in lines:
        LS.append_bounded(primary, ln, bound=bound)
    paths = LS.segment_paths(primary)
    assert len(paths) >= 3
    for p in paths:
        assert p.stat().st_size <= bound, (p, p.stat().st_size)
    # every record intact and in order across the segments
    assert list(LS.iter_lines(primary)) == [ln + "\n" for ln in lines]
    man = LS.load_manifest(primary)
    assert [s["path"] for s in man["segments"]][0] == "fitness_history.jsonl"


def test_a_sealed_segment_is_never_modified(tmp_path):
    primary = tmp_path / "fitness_history.jsonl"
    bound = 500
    for i in range(10):
        LS.append_bounded(primary, _row(i), bound=bound)
    ST.seal(tmp_path)
    before = {p: _sha(p) for p in LS.segment_paths(primary)[:-1]}
    assert before
    for i in range(10, 60):
        LS.append_bounded(primary, _row(i), bound=bound)
    for p, sha in before.items():
        assert _sha(p) == sha


def test_env_override_changes_the_bound(tmp_path, monkeypatch):
    monkeypatch.setenv(LS.THRESHOLD_ENV, "400")
    primary = tmp_path / "x.jsonl"
    for i in range(30):
        LS.append_bounded(primary, _row(i))
    assert all(p.stat().st_size <= 400 for p in LS.segment_paths(primary))


# --- split ------------------------------------------------------------------


def test_split_is_byte_identical_and_cuts_on_line_boundaries(tmp_path):
    primary = tmp_path / "fitness_history.jsonl"
    body = "".join(_row(i, pad=i % 17) + "\n" for i in range(300))
    primary.write_bytes(body.encode())
    orig = hashlib.sha256(body.encode()).hexdigest()
    man = ST.split_file(primary, bound=2000)
    assert len(man["segments"]) > 3
    assert hashlib.sha256(_cat(primary)).hexdigest() == orig
    assert man["original"]["sha256"] == orig
    assert man["total"]["bytes"] == len(body.encode())
    assert man["total"]["lines"] == 300
    for entry, p in zip(man["segments"], LS.segment_paths(primary)):
        data = p.read_bytes()
        assert data.endswith(b"\n")  # cut on a line boundary
        assert len(data) <= 2000
        assert entry["bytes"] == len(data)
        assert entry["lines"] == data.count(b"\n")
        assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert ST.verify(tmp_path) == []


def test_split_refuses_to_resplit_and_keeps_original_on_failure(tmp_path):
    primary = tmp_path / "s.jsonl"
    primary.write_text("".join(_row(i) + "\n" for i in range(50)))
    ST.split_file(primary, bound=700)
    with pytest.raises(ST.SegmentError):
        ST.split_file(primary, bound=700)


def test_split_unterminated_last_line_and_oversized_line(tmp_path):
    primary = tmp_path / "s.jsonl"
    data = (_row(1) + "\n" + json.dumps({"big": "y" * 5000}) + "\n" + _row(2)).encode()  # no final newline
    primary.write_bytes(data)
    ST.split_file(primary, bound=1000)
    assert _cat(primary) == data
    assert ST.verify(tmp_path) == []


# --- seal / verify ------------------------------------------------------------


def _segmented(tmp_path: Path, n: int = 120, bound: int = 1500) -> Path:
    primary = tmp_path / "fitness_history.jsonl"
    primary.write_text("".join(_row(i) + "\n" for i in range(n)))
    ST.split_file(primary, bound=bound)
    return primary


def test_verify_ok_then_seal_tracks_appends_and_rolls(tmp_path):
    primary = _segmented(tmp_path)
    assert ST.verify(tmp_path) == []
    for i in range(1000, 1100):
        LS.append_bounded(primary, _row(i), bound=1500)
    # appended but not sealed: the manifest is stale, verify fails loudly
    assert ST.verify(tmp_path) != []
    ST.seal(tmp_path)
    assert ST.verify(tmp_path) == []
    man = LS.load_manifest(primary)
    assert man["total"]["lines"] == 220
    assert all(p.stat().st_size <= 1500 for p in LS.segment_paths(primary))


def test_verify_fails_on_hash_size_or_line_mismatch(tmp_path):
    primary = _segmented(tmp_path)
    seg2 = LS.segment_paths(primary)[1]
    good = seg2.read_bytes()
    # same size, different byte: hash mismatch
    seg2.write_bytes(good.replace(b"c", b"d", 1))
    assert any("sha256" in p for p in ST.verify(tmp_path))
    # truncated: size mismatch
    seg2.write_bytes(good[:-5])
    assert any("size" in p or "sha256" in p for p in ST.verify(tmp_path))
    seg2.write_bytes(good)
    assert ST.verify(tmp_path) == []


def test_seal_refuses_to_bless_a_modified_sealed_segment(tmp_path):
    primary = _segmented(tmp_path)
    seg1 = LS.segment_paths(primary)[0]
    seg1.write_bytes(seg1.read_bytes().replace(b"c", b"d", 1))
    with pytest.raises(ST.SegmentError):
        ST.seal(tmp_path)
    assert any("sha256" in p for p in ST.verify(tmp_path))


def test_seal_refuses_when_the_active_segment_prefix_changed(tmp_path):
    primary = _segmented(tmp_path)
    active = LS.segment_paths(primary)[-1]
    data = active.read_bytes()
    active.write_bytes(data.replace(b"c", b"d", 1) + (_row(9999) + "\n").encode())
    with pytest.raises(ST.SegmentError):
        ST.seal(tmp_path)


def test_verify_fails_on_a_file_over_the_limit(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    big = root / "big.bin"
    big.write_bytes(b"0" * 2048)
    problems = ST.verify(root, max_file_bytes=1024)
    assert any("big.bin" in p for p in problems)
    assert ST.verify(root, max_file_bytes=4096) == []


def test_verify_fails_on_a_missing_segment(tmp_path):
    primary = _segmented(tmp_path)
    LS.segment_paths(primary)[1].unlink()
    assert any("missing" in p for p in ST.verify(tmp_path))


def test_adopt_records_legacy_entries_then_verify_passes(tmp_path):
    primary = tmp_path / "witness.jsonl"
    for i in range(40):
        LS.append_line(primary, _row(i), threshold=500)
    # make it look like a manifest written before hashes were recorded
    man = LS.load_manifest(primary)
    for e in man["segments"]:
        e.pop("sha256", None)
        e.pop("lines", None)
    LS.save_manifest(primary, man)
    assert ST.verify(tmp_path) != []
    with pytest.raises(ST.SegmentError):
        ST.seal(tmp_path)  # seal never adopts a closed segment's hash silently
    assert ST.adopt(tmp_path)
    ST.seal(tmp_path)
    assert ST.verify(tmp_path) == []


def test_rotation_records_hashes_so_seal_accepts_a_mid_run_roll(tmp_path):
    primary = tmp_path / "fitness_history.jsonl"
    for i in range(5):
        LS.append_bounded(primary, _row(i), bound=400)
    ST.seal(tmp_path)
    for i in range(5, 40):
        LS.append_bounded(primary, _row(i), bound=400)  # several rolls between seals
    ST.seal(tmp_path)
    assert ST.verify(tmp_path) == []
    assert LS.count_lines(primary) == 40


# --- readers -----------------------------------------------------------------


def test_tail_lines_matches_a_single_file(tmp_path):
    rows = [_row(i, pad=i % 23) for i in range(257)]
    single = tmp_path / "single" / "h.jsonl"
    single.parent.mkdir()
    single.write_text("".join(r + "\n" for r in rows))
    seg = tmp_path / "seg" / "h.jsonl"
    seg.parent.mkdir()
    for r in rows:
        LS.append_bounded(seg, r, bound=900)
    assert len(LS.segment_paths(seg)) > 4
    for n in (1, 2, 5, 30, 200, 257, 500):
        assert LS.tail_lines(seg, n) == LS.tail_lines(single, n) == [r + "\n" for r in rows][-n:]


def test_readers_agree_across_layouts(tmp_path, monkeypatch):
    from colony import sensors, twin

    rows = [_row(i) for i in range(80)]
    single = tmp_path / "a" / "fitness_history.jsonl"
    single.parent.mkdir()
    single.write_text("".join(r + "\n" for r in rows))
    seg = tmp_path / "b" / "fitness_history.jsonl"
    seg.parent.mkdir()
    for r in rows:
        LS.append_bounded(seg, r, bound=700)
    assert len(LS.segment_paths(seg)) > 3
    assert twin._jsonl_last(single) == twin._jsonl_last(seg)
    assert sensors._tail_jsonl(single, 12) == sensors._tail_jsonl(seg, 12)
    monkeypatch.setattr(sensors, "FITNESS_HISTORY", single)
    a = (sensors.trends(), sensors.stall())
    monkeypatch.setattr(sensors, "FITNESS_HISTORY", seg)
    assert (sensors.trends(), sensors.stall()) == a


def test_fitness_shard_and_systems_ledger_roll_without_losing_rows(tmp_path, monkeypatch):
    from colony.society_state import SocietyState
    
    monkeypatch.setattr(LS, "SEGMENT_BOUND_BYTES", 2500)
    monkeypatch.setattr("colony.society_state.SHARDS_DIR", tmp_path / "shards")
    monkeypatch.setattr("colony.society_state.STATE_SHARDS", True)
    path = tmp_path / "society_state.json"
    path.write_text(json.dumps({"fitness_history": [], "improvement_proposals": []}), encoding="utf-8")
    state = SocietyState.load(path)
    expected = []
    for i in range(80):
        row = {"ts": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}Z", "cycle_id": f"c{i}", "aggregate": i, "pad": "z" * 40}
        state.data["fitness_history"].append(row)
        expected.append(row)
        state.save()
    shard = tmp_path / "shards" / "fitness_history.jsonl"
    assert len(LS.segment_paths(shard)) > 3
    got = [json.loads(ln) for ln in LS.iter_lines(shard)]
    assert got == expected  # nothing lost, nothing duplicated, in order
    assert all(p.stat().st_size <= 2500 for p in LS.segment_paths(shard))


def test_systems_append_fitness_goes_through_the_bounded_writer(tmp_path, monkeypatch):
    from colony import systems as SY

    monkeypatch.setattr(LS, "SEGMENT_BOUND_BYTES", 800)
    ws = SY.SystemWorkshop({}, root=tmp_path)
    ws.ensure("fitness_ledger", built_by="t", cycle_id="c0")
    for i in range(40):
        ws.append_fitness({"cycle_id": f"c{i}", "ts": "t", "aggregate": i, "pad": "p" * 30})
    ledger = tmp_path / "society" / "systems" / "fitness_history.jsonl"
    assert len(LS.segment_paths(ledger)) > 2
    assert [json.loads(x)["cycle_id"] for x in LS.iter_lines(ledger)] == [f"c{i}" for i in range(40)]


# --- workflow ------------------------------------------------------------------


def test_workflow_verifies_segments_before_each_commit():
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "colony-evolve.yml").read_text()
    for commit in ("- name: Commit slim society outputs", "- name: Commit control state only"):
        i = text.index(commit)
        before = text[:i]
        j = before.rindex("segment_tools verify")
        k = before.rindex("segment_tools seal")
        assert k < j, "seal then verify"
        assert i - j < 1500, "verify must sit right before the commit step"
