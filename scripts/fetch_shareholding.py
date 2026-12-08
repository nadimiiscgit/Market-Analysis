"""Fetch NSE shareholding & promoter pledge data (or import from CSV) into market.db."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.db import MarketDB
from value_system.ingest.shareholding import fetch_shareholding_multi_source, load_shareholding_csv
from value_system.ingest.universe import load_universe_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch or import shareholding & promoter pledge data.")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument("--csv", default=None, help="Optional offline shareholding CSV to import")
    parser.add_argument("--symbols", nargs="*", default=None, help="Symbols to fetch from NSE (defaults to watchlist.csv)")
    args = parser.parse_args()

    with MarketDB(args.db) as db:
        if args.csv:
            rows = load_shareholding_csv(Path(args.csv))
            n = db.upsert_shareholding(rows)
            print(json.dumps({"mode": "csv_import", "imported": n}, indent=2))
            return

        symbols: List[str]
        if args.symbols:
            symbols = [s.strip().upper() for s in args.symbols if s.strip()]
        else:
            symbols = [r["symbol"] for r in load_universe_csv(ROOT / "config" / "watchlist.csv")]

        sess = requests.Session()
        ok, failed = [], {}
        for sym in symbols:
            rec, err = fetch_shareholding_multi_source(sym, session=sess)
            if rec:
                db.upsert_shareholding([rec])
                ok.append({"symbol": sym, "as_of_date": rec["as_of_date"], "pledge_pct": rec["promoter_pledge_pct"], "source": rec["source"]})
            else:
                failed[sym] = err

        print(json.dumps({"mode": "multi_source_live", "ok": ok, "failed": failed}, indent=2))


if __name__ == "__main__":
    main()
