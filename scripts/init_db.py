"""Initialize data/market.db with the 8-table v2 schema and load active universe."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.db import MarketDB
from value_system.ingest.universe import load_universe_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize Value System v2 SQLite database.")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"), help="Path to SQLite DB")
    parser.add_argument(
        "--universe",
        default=None,
        help="Path to Nifty 500 CSV (defaults to config/nifty500.csv if present, else config/watchlist.csv)",
    )
    args = parser.parse_args()

    uni_path = Path(args.universe) if args.universe else (
        ROOT / "config" / "nifty500.csv"
        if (ROOT / "config" / "nifty500.csv").exists()
        else ROOT / "config" / "watchlist.csv"
    )

    with MarketDB(args.db) as db:
        rows = load_universe_csv(uni_path)
        n = db.upsert_universe(rows)
        print(f"Initialized {args.db} with tables: {', '.join(db.list_tables())}")
        print(f"Loaded {n} symbols from {uni_path.name}")


if __name__ == "__main__":
    main()
