"""Live check: every catalog enable since the #92 baseline is Oracle-backed. Exit 1 if not."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colony.trust import catalog_enable_audit as A  # noqa: E402


def _rows(p: Path):
    if not p.is_file():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


root = A.ROOT
enables = A.new_enables(A.load_baseline(), A.current_enabled())
res = A.audit(enables, _rows(root / "data" / "commons" / "oracle.jsonl"),
              _rows(root / "data" / "commons" / "lessons.jsonl"))
res["new_enables"] = {k: sorted(v) for k, v in enables.items()}
print(json.dumps(res, indent=1))
sys.exit(0 if res["ok"] else 1)
