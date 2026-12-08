"""Live check: every catalog enable since the #92 baseline is Oracle-backed. Exit 1 if not."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colony.trust import catalog_enable_audit as A  # noqa: E402

res = A.live_audit()
print(json.dumps(res, indent=1))
sys.exit(0 if res["ok"] else 1)
