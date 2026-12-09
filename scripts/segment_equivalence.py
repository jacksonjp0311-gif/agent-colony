"""Reader-equality proof for the segmented fitness/bench-history layout (read-only).

Run it from a repo checkout (cwd = repo root, ``PYTHONPATH=.``). It prints one JSON
document of key numbers computed through the repo's own readers: the twin scoreboard
inputs (``colony.twin.collect_arm_metrics`` for both arms, which includes each arm's
latest fitness row), the sensors' fitness trend/stall, the item-100 fitness
decomposition, the bench ``_previous_aggregate``, the shortlist shard reader, and
independent raw-stream numbers (row count, mean aggregate, last row) from the stream
files themselves. It works on the old single-file layout and on the segmented one, so
the two outputs can be diffed:

    (cd old_checkout && PYTHONPATH=. python scripts/segment_equivalence.py) > before.json
    (cd new_checkout && PYTHONPATH=. python scripts/segment_equivalence.py) > after.json
    diff before.json after.json && echo IDENTICAL

Storage mechanics only: it reads, it never writes.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path.cwd()
STREAMS = [
    "society/systems/fitness_history.jsonl",
    "data/society_shards/fitness_history.jsonl",
    "society/benchmarks/history.jsonl",
    "control/society/systems/fitness_history.jsonl",
    "control/data/society_shards/fitness_history.jsonl",
    "control/society/benchmarks/history.jsonl",
]


def _stream_files(rel: str) -> list[Path]:
    primary = ROOT / rel
    man = primary.parent / f"{primary.stem}.segments.json"
    if man.is_file():
        segs = json.loads(man.read_text(encoding="utf-8"))["segments"]
        return [primary.parent / s["path"] for s in segs]
    return [primary]


def raw_stream(rel: str) -> dict:
    """Independent of colony code: concatenate the stream's files, parse the rows."""
    h = hashlib.sha256()
    rows = []
    total = 0
    for f in _stream_files(rel):
        data = f.read_bytes()
        h.update(data)
        total += len(data)
        for ln in data.decode("utf-8").split("\n"):
            if ln.strip():
                try:
                    rows.append(json.loads(ln))
                except json.JSONDecodeError:
                    pass
    key = "aggregate" if "fitness" in rel else "aggregate_score"
    vals = [float(r.get(key) or 0.0) for r in rows if isinstance(r, dict)]
    return {
        "files": len(_stream_files(rel)),
        "bytes": total,
        "sha256": h.hexdigest(),
        "rows": len(rows),
        "mean_" + key: round(sum(vals) / max(1, len(vals)), 10),
        "last_row": rows[-1] if rows else None,
    }


def main() -> None:
    import sys

    sys.path.insert(0, str(ROOT))
    out: dict = {"raw": {rel: raw_stream(rel) for rel in STREAMS}}
    from colony import twin

    t = twin.collect_arm_metrics(ROOT)
    c = twin.collect_arm_metrics(ROOT / "control")
    out["twin"] = {"treatment": t, "control": c}
    out["twin_delta"] = twin._delta(t, c)
    from colony import sensors

    out["sensors"] = {"trends": sensors.trends(), "stall": sensors.stall(), "bench_timing": sensors.bench_timing()}
    from colony import benchmarks_fit

    out["bench_previous_aggregate"] = benchmarks_fit._previous_aggregate()
    sys.path.insert(0, str(ROOT / "scripts"))
    import item100_fitness_decomposition as d100

    out["item100"] = d100.decompose(30)
    from colony import shortlist

    out["shortlist_shard_proposals"] = len(shortlist.shard_proposals(ROOT / "data/society_shards/improvement_proposals.jsonl"))
    print(json.dumps(out, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
