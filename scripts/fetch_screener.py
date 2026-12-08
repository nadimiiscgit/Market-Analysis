"""Fetch Screener.in consolidated Stage B CSVs for specified symbols."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.ingest.screener_fetch import fetch_screener_consolidated_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch Screener.in consolidated 5Y-10Y CSVs into inputs/screener/.")
    parser.add_argument("--symbols", nargs="+", required=True, help="NSE symbols to fetch")
    parser.add_argument("--out-dir", default=str(ROOT / "inputs" / "screener"))
    parser.add_argument("--max-years", type=int, default=10)
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    sess = requests.Session()
    results = {}
    syms = [s.strip().upper() for s in args.symbols if s.strip()]
    for idx, sym in enumerate(syms):
        path, count, err = fetch_screener_consolidated_csv(sym, out_dir=out_dir, session=sess, max_years=args.max_years)
        results[sym] = {
            "csv_path": str(path) if path else None,
            "years_written": count,
            "error": err,
        }
        if idx + 1 < len(syms):
            import time
            time.sleep(0.45)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
