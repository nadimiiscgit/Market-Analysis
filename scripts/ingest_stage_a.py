"""Populate data/market.db with Stage A EOD prices, Stage A fundamentals & Benchmark TRI.

Supports:
- Optional local NSE CM-UDiFF bhavcopy CSV/ZIP (`--bhavcopy path/to/file.csv.zip`)
- Automatic yfinance split/dividend-adjusted EOD history & Stage A ratios
- Automatic AMFI NAVAll.txt Nifty 500 TRI proxy fetch
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.db import MarketDB
from value_system.ingest.prices import fetch_yfinance_bars_and_stage_a, load_nse_bhavcopy_file
from value_system.ingest.tri import fetch_amfi_nifty500_tri_proxy
from value_system.ingest.universe import load_universe_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest Stage A prices, fundamentals, and TRI into market.db")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument("--universe", default=None, help="CSV path (defaults to config/nifty500.csv or config/watchlist.csv)")
    parser.add_argument("--bhavcopy", default=None, help="Optional local NSE CM-UDiFF bhavcopy .csv or .zip")
    parser.add_argument("--skip-yfinance", action="store_true", help="Skip yfinance network calls")
    args = parser.parse_args()

    uni_path = Path(args.universe) if args.universe else (
        ROOT / "config" / "nifty500.csv"
        if (ROOT / "config" / "nifty500.csv").exists()
        else ROOT / "config" / "watchlist.csv"
    )

    with MarketDB(args.db) as db:
        uni_rows = load_universe_csv(uni_path)
        db.upsert_universe(uni_rows)
        symbols = [r["symbol"] for r in uni_rows]
        sym_set = set(symbols)

        if args.bhavcopy:
            bhav_rows = load_nse_bhavcopy_file(Path(args.bhavcopy), symbols_filter=sym_set)
            n_bhav = db.upsert_prices(bhav_rows)
            print(f"Imported {n_bhav} NSE bhavcopy rows from {args.bhavcopy}")

        if not args.skip_yfinance:
            ok_cnt = 0
            fail_list = []
            for sym in symbols:
                try:
                    bars, stage_a = fetch_yfinance_bars_and_stage_a(sym)
                    db.upsert_prices(bars)
                    db.upsert_fundamentals_stage_a(stage_a)
                    ok_cnt += 1
                except Exception as exc:
                    fail_list.append((sym, str(exc)[:120]))
            print(f"yfinance Stage A complete: {ok_cnt}/{len(symbols)} OK; failures={len(fail_list)}")
            for sym, err in fail_list[:10]:
                print(f"  FAILED {sym}: {err}")

        tri, tri_err = fetch_amfi_nifty500_tri_proxy()
        if tri:
            db.upsert_benchmark_tri(
                tri["index_name"], tri["trade_date"], tri["tri_value"], tri["source"], tri["fetched_at"]
            )
            print(f"Benchmark TRI updated: {tri['trade_date']} = {tri['tri_value']} ({tri['source']})")
        else:
            print(f"Benchmark TRI WARNING: {tri_err}")


if __name__ == "__main__":
    main()
