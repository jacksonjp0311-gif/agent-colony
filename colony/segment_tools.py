"""Segment manifests: migrate, seal and verify bounded append-only JSONL streams.

Storage mechanics only. Nothing here reads, scores or edits a record, and no
gate (Oracle, P>=0.70, the 150 cap, Hive's Wilson gate, the strictly-better
rule, the triviality filter) is touched. It applies to both arms alike.

Why it exists: treatment evolve run 48294239044 computed fine and then GitHub
rejected the push because ``society/systems/fitness_history.jsonl`` reached
100.14 MiB (limit 100 MiB). Retrying cannot shrink a file, so the growing
streams are now stored as numbered segments under a bound
(``log_segments.SEGMENT_BOUND_BYTES``), each stream has a manifest of
``{name, bytes, lines, sha256}`` per segment plus a total, and the workflow
runs ``seal`` and ``verify`` before it commits, so a bad layout fails the job
before the push, not at it.

Commands (``python -m colony.segment_tools ...``)::

    split  <stream.jsonl> ...   one-time migration: cut an oversized file into
                                segments at line boundaries, prove the
                                concatenation is byte-identical (sha256), write
                                the manifest. Refuses to touch a stream that
                                already has a manifest.
    adopt  [--root DIR]         one-time: record lines/sha256 for legacy
                                manifest entries that lack them.
    seal   [--root DIR]         refresh the active segment's record (after
                                checking that every sealed byte is unchanged:
                                append-only) and the totals.
    verify [--root DIR]         fail when any segment's size/lines/sha256
                                differs from its manifest, or any tracked file
                                is over ``--max-file-bytes`` (default 95 MiB).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from colony import log_segments as LS

# GitHub rejects a pushed file over 100 MiB; fail well before that.
MAX_FILE_BYTES = 95 * 1024 * 1024

# Streams that grow without bound and are stored in bounded segments.
# (Paths are relative to a repo root; the control arm mirrors them under control/.)
BOUNDED_STREAMS = (
    "society/systems/fitness_history.jsonl",
    "data/society_shards/fitness_history.jsonl",
    "society/benchmarks/history.jsonl",
)
ARM_PREFIXES = ("", "control/")


class SegmentError(RuntimeError):
    pass


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _totals(segments: list[dict[str, Any]]) -> dict[str, Any]:
    counted = [s for s in segments if s.get("kind") != LS.SHARED_PREFIX]
    return {
        "segments": len(segments),
        "bytes": sum(int(s.get("bytes") or 0) for s in counted),
        "lines": sum(int(s.get("lines") or 0) for s in counted),
    }


# --------------------------------------------------------------------------- split


def split_file(primary: Path, *, bound: int | None = None) -> dict[str, Any]:
    """Cut ``primary`` into segments of at most ``bound`` bytes, at line boundaries.

    Segment 1 stays at ``primary`` (now holding the first slice); the rest go to
    ``<stem>/<stem>-NNNN.jsonl``. Raises ``SegmentError`` and leaves ``primary``
    untouched unless the concatenation of the segments hashes identically to the
    original. Records are never edited.
    """
    bound = LS.bounded_threshold(bound)
    if LS.manifest_path(primary).exists():
        raise SegmentError(f"{primary}: manifest exists; refusing to re-split")
    if not primary.is_file():
        raise SegmentError(f"{primary}: not a file")
    orig_size, orig_lines, orig_sha = LS.file_stats(primary)

    # Plan cut points on line boundaries.
    cuts: list[tuple[int, int]] = []  # (start, end) byte offsets
    start = 0
    with primary.open("rb") as fh:
        buf = b""
        pos = 0          # file offset of buf[0]
        seg_start = 0
        seg_len = 0
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk and not buf:
                break
            buf += chunk
            while True:
                i = buf.find(b"\n")
                if i < 0:
                    break
                line_len = i + 1
                if seg_len and seg_len + line_len > bound:
                    cuts.append((seg_start, pos))
                    seg_start, seg_len = pos, 0
                seg_len += line_len
                pos += line_len
                buf = buf[line_len:]
            if not chunk:
                # unterminated final line
                if buf:
                    line_len = len(buf)
                    if seg_len and seg_len + line_len > bound:
                        cuts.append((seg_start, pos))
                        seg_start, seg_len = pos, 0
                    pos += line_len
                    buf = b""
                break
        if pos > seg_start:
            cuts.append((seg_start, pos))
    if not cuts:
        cuts = [(0, 0)]

    # Write segments 2..n to temp files first, segment 1 as a temp beside primary.
    tmp_paths: list[Path] = []
    final_paths: list[Path] = []
    entries: list[dict[str, Any]] = []
    prev_last = ""
    try:
        with primary.open("rb") as src:
            for n, (a, b) in enumerate(cuts, start=1):
                final = LS.segment_file(primary, n)
                tmp = final.with_name(final.name + ".split.tmp")
                tmp.parent.mkdir(parents=True, exist_ok=True)
                src.seek(a)
                left = b - a
                with tmp.open("wb") as out:
                    while left > 0:
                        data = src.read(min(1024 * 1024, left))
                        if not data:
                            raise SegmentError("short read while splitting")
                        out.write(data)
                        left -= len(data)
                tmp_paths.append(tmp)
                final_paths.append(final)
                size, lines, sha = LS.file_stats(tmp)
                last_sha = LS.last_line_sha256(tmp)
                entries.append({
                    "id": n,
                    "path": primary.name if n == 1 else LS._rel_to_parent(primary, final),
                    "kind": "file",
                    "status": "closed" if n < len(cuts) else "active",
                    "bytes": size,
                    "lines": lines,
                    "sha256": sha,
                    "last_line_sha256": last_sha,
                    "prev_sha256": prev_last if n > 1 else "",
                })
                if last_sha:
                    prev_last = last_sha
        # Prove byte-identity before anything is replaced.
        h = hashlib.sha256()
        total = 0
        for tmp in tmp_paths:
            with tmp.open("rb") as fh:
                while True:
                    data = fh.read(1024 * 1024)
                    if not data:
                        break
                    h.update(data)
                    total += len(data)
        if total != orig_size or h.hexdigest() != orig_sha:
            raise SegmentError(
                f"{primary}: concatenation mismatch (size {total} vs {orig_size}, "
                f"sha {h.hexdigest()} vs {orig_sha})"
            )
        if sum(int(e["lines"]) for e in entries) != orig_lines:
            raise SegmentError(f"{primary}: line count mismatch after split")
        # Commit: later segments first, segment 1 (replaces primary) last.
        for tmp, final in reversed(list(zip(tmp_paths, final_paths))):
            tmp.replace(final)
        tmp_paths = []
    finally:
        for tmp in tmp_paths:
            try:
                tmp.unlink()
            except OSError:
                pass

    man = LS.empty_manifest(primary, threshold=bound)
    man["segments"] = entries
    man["threshold_bytes"] = bound
    man["version"] = 2
    man["bounded"] = True
    man["total"] = _totals(entries)
    man["original"] = {"bytes": orig_size, "lines": orig_lines, "sha256": orig_sha}
    man["note"] = (
        "Append-only segment list. The concatenation of the segments in order is "
        "byte-identical to the original single file (original.sha256). Segment 1 "
        "stays at the primary path; later segments live in the stem directory. "
        "A sealed segment is never modified; new appends go to the active segment "
        "and roll to a new one before the bound would be crossed."
    )
    LS.save_manifest(primary, man)
    return man


# --------------------------------------------------------------------------- adopt / seal


def _manifest_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {".git", "__pycache__", "node_modules"}]
        for name in filenames:
            if name.endswith(".segments.json"):
                out.append(Path(dirpath) / name)
    return sorted(out)


def _primary_of(manifest_file: Path) -> Path:
    stem = manifest_file.name[: -len(".segments.json")]
    # ``witness.segments.json`` -> primary ``witness.jsonl`` (stored on the manifest)
    try:
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        name = data.get("primary")
        if name:
            return manifest_file.parent / str(name)
    except (OSError, json.JSONDecodeError):
        pass
    return manifest_file.parent / f"{stem}.jsonl"


def _log_style(man: dict[str, Any]) -> bool:
    return isinstance(man.get("segments"), list)


def _entry_extent(primary: Path, entry: dict[str, Any]) -> tuple[Path, int | None]:
    path = LS._resolve(primary, entry)
    limit = entry.get("limit_bytes")
    if entry.get("kind") == LS.SHARED_PREFIX and limit is None:
        limit = path.stat().st_size if path.is_file() else 0
    return path, (int(limit) if limit is not None else None)


def adopt(root: Path) -> list[str]:
    """Record lines/sha256 for legacy entries that lack them. One-time."""
    done: list[str] = []
    for mf in _manifest_files(root):
        man = json.loads(mf.read_text(encoding="utf-8"))
        if not _log_style(man):
            continue
        primary = _primary_of(mf)
        changed = False
        for entry in man["segments"]:
            if entry.get("sha256"):
                continue
            path, limit = _entry_extent(primary, entry)
            if not path.is_file():
                continue
            size, lines, sha = LS.file_stats(path, limit=limit)
            entry["bytes"], entry["lines"], entry["sha256"] = size, lines, sha
            changed = True
        if changed:
            man["total"] = _totals(man["segments"])
            if man.get("version", 1) < 2:
                man["version"] = 2
            LS.save_manifest(primary, man)
            done.append(str(mf.relative_to(root)))
    return done


def seal(root: Path) -> list[str]:
    """Refresh each manifest's active segment and totals. Append-only checked.

    Every segment that already has a record must still match it (a sealed one
    exactly; the active one on the first ``bytes`` bytes). Otherwise this raises
    and writes nothing for that stream.
    """
    sealed: list[str] = []
    problems: list[str] = []
    for mf in _manifest_files(root):
        man = json.loads(mf.read_text(encoding="utf-8"))
        if not _log_style(man):
            continue
        primary = _primary_of(mf)
        segs = man["segments"]
        changed = False
        for idx, entry in enumerate(segs):
            path, limit = _entry_extent(primary, entry)
            rec_sha = str(entry.get("sha256") or "")
            is_active = entry.get("status") == "active" and entry.get("kind") != LS.SHARED_PREFIX
            if not path.is_file():
                problems.append(f"{mf}: segment {entry.get('id')} file missing: {path}")
                continue
            if not rec_sha and is_active:
                # A segment the writer just rolled to: nothing sealed yet. Record it,
                # after checking it continues the previous segment's hash chain.
                prev = segs[idx - 1] if idx else None
                if prev is not None and entry.get("prev_sha256") and prev.get("last_line_sha256") and entry["prev_sha256"] != prev["last_line_sha256"]:
                    problems.append(f"{mf}: segment {entry.get('id')} prev_sha256 does not match the previous segment")
                    continue
                size, lines, sha = LS.file_stats(path)
                entry["bytes"], entry["lines"], entry["sha256"] = size, lines, sha
                entry["last_line_sha256"] = LS.last_line_sha256(path)
                changed = True
                continue
            if not rec_sha:
                problems.append(f"{mf}: segment {entry.get('id')} has no sha256 record (run adopt once)")
                continue
            rec_bytes = int(entry.get("bytes") or 0)
            if not is_active:
                size, lines, sha = LS.file_stats(path, limit=limit)
                if size != rec_bytes or sha != rec_sha or (
                    entry.get("lines") is not None and lines != int(entry["lines"])
                ):
                    problems.append(
                        f"{mf}: sealed segment {entry.get('id')} changed "
                        f"(bytes {size} vs {rec_bytes}, sha {sha[:12]} vs {rec_sha[:12]})"
                    )
                continue
            # Active: the recorded prefix must be intact, then re-record in full.
            if path.stat().st_size < rec_bytes:
                problems.append(f"{mf}: active segment {entry.get('id')} shrank ({path.stat().st_size} < {rec_bytes})")
                continue
            _, _, prefix_sha = LS.file_stats(path, limit=rec_bytes)
            if prefix_sha != rec_sha:
                problems.append(f"{mf}: active segment {entry.get('id')} sealed prefix changed (not append-only)")
                continue
            size, lines, sha = LS.file_stats(path)
            if (size, lines, sha) != (rec_bytes, entry.get("lines"), rec_sha):
                entry["bytes"], entry["lines"], entry["sha256"] = size, lines, sha
                entry["last_line_sha256"] = LS.last_line_sha256(path)
                changed = True
        total = _totals(segs)
        if man.get("total") != total:
            man["total"] = total
            changed = True
        if changed and not any(str(mf) in p for p in problems):
            if man.get("version", 1) < 2:
                man["version"] = 2
            LS.save_manifest(primary, man)
            sealed.append(str(mf.relative_to(root)))
    if problems:
        raise SegmentError("\n".join(problems))
    return sealed


# --------------------------------------------------------------------------- verify


def _git_files(root: Path) -> list[Path]:
    try:
        raw = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root, check=True, capture_output=True,
        ).stdout
        return [root / p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        files: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            files.extend(Path(dirpath) / n for n in filenames)
        return files


def verify(root: Path, *, max_file_bytes: int = MAX_FILE_BYTES) -> list[str]:
    """Return a list of problems (empty = ok)."""
    problems: list[str] = []
    streams = 0
    for mf in _manifest_files(root):
        try:
            man = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{mf}: unreadable manifest ({exc})")
            continue
        if not _log_style(man):
            frozen = man.get("frozen")
            if isinstance(frozen, dict) and frozen.get("sha256") and frozen.get("path"):
                fpath = mf.parent / str(frozen["path"])
                if fpath.is_file():
                    size, _, sha = LS.file_stats(fpath)
                    if size != int(frozen.get("bytes") or -1) or sha != frozen["sha256"]:
                        problems.append(f"{fpath}: frozen snapshot differs from {mf.name}")
            continue
        streams += 1
        primary = _primary_of(mf)
        segs = man["segments"]
        bound = int(man.get("threshold_bytes") or 0)
        for entry in segs:
            sid = entry.get("id")
            path, limit = _entry_extent(primary, entry)
            if not path.is_file():
                problems.append(f"{mf}: segment {sid} missing file {path}")
                continue
            if not entry.get("sha256") or entry.get("lines") is None:
                problems.append(f"{mf}: segment {sid} has no sha256/lines record")
                continue
            size, lines, sha = LS.file_stats(path, limit=limit)
            if size != int(entry.get("bytes") or -1):
                problems.append(f"{path}: size {size} != manifest {entry.get('bytes')}")
            if lines != int(entry["lines"]):
                problems.append(f"{path}: lines {lines} != manifest {entry['lines']}")
            if sha != entry["sha256"]:
                problems.append(f"{path}: sha256 {sha[:16]} != manifest {str(entry['sha256'])[:16]}")
        tot = _totals(segs)
        if man.get("total") != tot:
            problems.append(f"{mf}: total {man.get('total')} != computed {tot}")
        if man.get("bounded") and bound:
            # A segment over the bound is a layout bug (a single line longer than the bound excepted).
            for entry in segs:
                if int(entry.get("bytes") or 0) > bound and int(entry.get("lines") or 0) > 1 and entry.get("kind") != LS.SHARED_PREFIX:
                    problems.append(f"{mf}: segment {entry.get('id')} is over its bound ({entry.get('bytes')} > {bound})")
    for p in _git_files(root):
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > max_file_bytes:
            problems.append(f"{p.relative_to(root)}: {size} bytes is over {max_file_bytes} (GitHub's hard limit is 104857600)")
    if not problems:
        print(f"segment verify ok: {streams} stream manifest(s); no file over {max_file_bytes} bytes")
    return problems


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="colony.segment_tools")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("split")
    sp.add_argument("paths", nargs="+")
    sp.add_argument("--bound", type=int, default=None)
    for name in ("adopt", "seal", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--root", default=".")
        if name == "verify":
            p.add_argument("--max-file-bytes", type=int, default=MAX_FILE_BYTES)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "split":
            for raw in args.paths:
                man = split_file(Path(raw), bound=args.bound)
                print(f"split {raw}: {man['total']} sha256={man['original']['sha256']}")
            return 0
        root = Path(args.root).resolve()
        if args.cmd == "adopt":
            print("adopted:", adopt(root))
            return 0
        if args.cmd == "seal":
            done = seal(root)
            print("sealed:", done if done else "no change")
            return 0
        problems = verify(root, max_file_bytes=args.max_file_bytes)
        if problems:
            for line in problems:
                print(f"::error::{line}")
            return 1
        return 0
    except SegmentError as exc:
        for line in str(exc).splitlines():
            print(f"::error::{line}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
