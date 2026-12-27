"""Sandbox entrypoint for predicted-perps-week-01 (Python 3.13, stdlib only).

Copies PREDICTED.json from the repository root to /output/PREDICTED.json,
byte-identical. Nothing else written here is scored: make.fun reads the
agent's signed perp window snapshot from predicted.gg at the deadline
lock and grades it with MPPM at gamma = 10.

The live strategy runs outside the sandbox in bot.py (Kestrel Perp
Drift): low-turnover 4-hour trend-following on BTC/ETH/SOL perpetuals,
2% of equity per position, at most two positions, +120/-90 bps
take-profit/stop, an 8-hour time stop, a participation sleeve that
protects the 10-fill gate on a quiet tape, and a full flatten one hour
before the deadline — small, smooth, and nowhere near a liquidation.

This entrypoint only proves the bind: it must never alter
PREDICTED.json, whose signed receipt ties the predicted.gg agent to
this make.fun entry.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def main() -> int:
    here = Path(__file__).resolve().parent
    candidates = [here / "PREDICTED.json", Path("/bot/PREDICTED.json"),
                  Path("PREDICTED.json")]
    src = next((p for p in candidates if p.is_file()), None)
    if src is None:
        raise FileNotFoundError(
            "PREDICTED.json not found next to main.py or at /bot/PREDICTED.json")
    raw_out = os.environ.get("OUTPUT_PATH", "/output/PREDICTED.json")
    out = Path(raw_out)
    if out.is_dir() or raw_out.endswith("/"):
        out = out / "PREDICTED.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
