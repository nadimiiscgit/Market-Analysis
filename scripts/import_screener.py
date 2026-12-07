"""Import manual Stage B consolidated Screener/filing CSVs into SQLite and run 3% cross-check."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.config import load_system_config
from value_system.db import MarketDB
from value_system.ingest.screener import cross_check_stage_a_vs_b, load_stage_b_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Import Stage B consolidated CSV into market.db")
    parser.add_argument("--symbol", required=True, help="NSE symbol (e.g., POLYCAB)")
    parser.add_argument("--csv", required=True, help="Path to Stage B consolidated CSV")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"), help="Path to SQLite DB")
    args = parser.parse_args()

    cfg = load_system_config(ROOT / "config")
    tol = float(cfg.thresholds["gate6_valuation"]["stage_b_cross_check_tolerance"])
    rows = load_stage_b_csv(Path(args.csv), symbol=args.symbol)

    with MarketDB(args.db) as db:
        sa_row = db.conn.execute(
            "SELECT * FROM fundamentals_stage_a WHERE symbol = ? ORDER BY as_of_date DESC LIMIT 1",
            (args.symbol.upper(),),
        ).fetchone()
        stage_a = dict(sa_row) if sa_row else None
        cc = cross_check_stage_a_vs_b(stage_a, rows[-1], tolerance=tol) if rows else {"status": "EMPTY"}
        for r in rows:
            r["cross_check_status"] = cc["status"]
        n = db.upsert_fundamentals_stage_b(rows)
        print(json.dumps({"symbol": args.symbol.upper(), "rows_imported": n, "cross_check": cc}, indent=2))


if __name__ == "__main__":
    main()
