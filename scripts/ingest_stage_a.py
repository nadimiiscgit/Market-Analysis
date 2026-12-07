"""Populate data/market.db with Stage A EOD prices, Stage A fundamentals & Benchmark TRI.

Supports:
- Optional local NSE CM-UDiFF bhavcopy CSV/ZIP (`--bhavcopy path/to/file.csv.zip`)
- Batched `yf.download(..., threads=True)` for 500-stock Nifty 500 scale
- Automatic AMFI NAVAll.txt Nifty 500 TRI proxy fetch
- Optional `--auto-financials` to fetch 4-5Y yfinance annual statements for symbols
  lacking manual Screener consolidated CSVs (never overwrites manual audited imports)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.db import MarketDB
from value_system.ingest.prices import (
    fetch_yfinance_annual_stage_b,
    fetch_yfinance_bars_batched,
    fetch_yfinance_stage_a_info,
    load_nse_bhavcopy_file,
)
from value_system.ingest.tri import fetch_amfi_nifty500_tri_proxy
from value_system.ingest.universe import load_universe_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest Stage A prices, fundamentals, and TRI into market.db")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument("--universe", default=None, help="CSV path (defaults to config/nifty500.csv or config/watchlist.csv)")
    parser.add_argument("--bhavcopy", default=None, help="Optional local NSE CM-UDiFF bhavcopy .csv or .zip")
    parser.add_argument("--batch-size", type=int, default=50, help="yfinance batch size for EOD downloads")
    parser.add_argument("--skip-yfinance", action="store_true", help="Skip yfinance network calls")
    parser.add_argument("--skip-info", action="store_true", help="Skip per-ticker yfinance .info calls")
    parser.add_argument(
        "--auto-financials",
        action="store_true",
        help="Auto-fetch 4-5Y yfinance annual statements when manual Screener CSV is absent (capped by --max-auto-financials)",
    )
    parser.add_argument("--max-auto-financials", type=int, default=20, help="Max symbols for auto annual statements")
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
            bars_by_sym, errs = fetch_yfinance_bars_batched(
                symbols, period="2y", min_bars=210, batch_size=args.batch_size
            )
            for sym, bars in bars_by_sym.items():
                db.upsert_prices(bars)
                if not args.skip_info:
                    sa = fetch_yfinance_stage_a_info(sym, as_of_date=bars[-1]["trade_date"])
                    db.upsert_fundamentals_stage_a(sa)

            print(f"yfinance Stage A batched complete: {len(bars_by_sym)}/{len(symbols)} OK; failures={len(errs)}")
            for sym, err in list(errs.items())[:10]:
                print(f"  FAILED {sym}: {err}")

            if args.auto_financials:
                auto_ok = 0
                for sym in list(bars_by_sym.keys())[: args.max_auto_financials]:
                    existing = db.get_stage_b_history(sym)
                    has_manual = any(r.get("cross_check_status") != "AUTO_YFINANCE_UNAUDITED" for r in existing)
                    if has_manual:
                        continue
                    try:
                        stmt_rows = fetch_yfinance_annual_stage_b(sym)
                        if stmt_rows:
                            db.upsert_fundamentals_stage_b(stmt_rows)
                            auto_ok += 1
                    except Exception as exc:
                        print(f"  AUTO_FINANCIALS WARNING {sym}: {str(exc)[:100]}")
                print(f"Auto annual statements populated for {auto_ok} symbols")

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
