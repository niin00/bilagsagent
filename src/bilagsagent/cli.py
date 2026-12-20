"""Small commands: reset the database, export test data and ground truth to JSON."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from . import seed
from .db import connect, default_path, reset


def init() -> None:
    conn = connect()
    reset(conn)
    conn.close()
    print(f"Database reset: {default_path()}")


def export(folder: str = "data") -> None:
    out = Path(folder)
    (out / "invoices").mkdir(parents=True, exist_ok=True)
    for inv in seed.INVOICES:
        (out / "invoices" / f"{inv['id']}.json").write_text(json.dumps(inv, ensure_ascii=False, indent=2),
                                                             encoding="utf-8")
    truth = {iid: {**t, "lines": [{"account": a, "vat_code": v, "alternatives": alt} for a, v, alt in t["lines"]]}
             for iid, t in seed.GROUND_TRUTH.items()}
    (out / "ground_truth.json").write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    counts = Counter(t["category"] for t in seed.GROUND_TRUTH.values())
    print(f"Exported {len(seed.INVOICES)} invoices to {out}/")
    for cat, n in sorted(counts.items()):
        print(f"  {cat:24} {n}")


def main() -> None:
    export() if "export" in sys.argv else init()


if __name__ == "__main__":
    main()
