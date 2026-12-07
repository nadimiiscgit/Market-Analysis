"""Populate data/market.db with Stage A EOD prices, Stage A fundamentals, Shareholding & TRI.

Supports:
- Optional local NSE CM-UDiFF bhavcopy CSV/ZIP (`--bhavcopy path/to/file.csv.zip`)
- Batched `yf.download(..., threads=True)` for 500-stock Nifty 500 scale
- Concurrent ThreadPoolExecutor for per-ticker `yfinance` Stage A ratios (~1 min for 500 stocks)
- Automatic AMFI NAVAll.txt Nifty 500 TRI proxy fetch
- Smart `--auto-financials`: ranks Gate-1-passing candidates (plus watchlist) instead of alphabetical order
- Optional `--fetch-shareholding` to fetch NSE promoter pledge data for top candidates
"""
from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Tuple

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.config import load_system_config
from value_system.db import MarketDB
from value_system.ingest.prices import (
    fetch_yfinance_annual_stage_b,
    fetch_yfinance_bars_batched,
    fetch_yfinance_stage_a_info,
    load_nse_bhavcopy_file,
)
from value_system.ingest.shareholding import fetch_nse_shareholding, load_shareholding_csv
from value_system.ingest.tri import fetch_amfi_nifty500_tri_proxy
from value_system.ingest.universe import load_universe_csv
from value_system.technicals import compute_technical_snapshot


def _select_top_candidates_for_auto_financials(
    bars_by_sym: Dict[str, List[dict]],
    stage_a_by_sym: Dict[str, dict],
    watchlist_syms: set,
    max_share_price: float,
    min_adtv_cr: float,
    limit: int,
    is_financial_by_sym: Dict[str, bool] | None = None,
    min_roe_nf: float = 15.0,
    min_roe_fin: float = 14.0,
    max_de_nf: float = 0.50,
) -> List[str]:
    """Prioritize watchlist + Gate-1 & Stage-A quality-hygiene passers (never distressed/alphabetical)."""
    fin_map = is_financial_by_sym or {}
    scored: List[Tuple[int, float, str]] = []
    for sym, bars in bars_by_sym.items():
        try:
            tech = compute_technical_snapshot(bars)
        except Exception:
            continue
        close = tech.get("close")
        adtv = tech.get("avg_traded_value_20d_cr")
        if close is None or adtv is None:
            continue
        in_watch = 1 if sym in watchlist_syms else 0
        if not in_watch and (close > max_share_price or adtv < min_adtv_cr):
            continue
        sa = stage_a_by_sym.get(sym) or {}
        raw_roe = sa.get("roe_pct")
        raw_ey = sa.get("earnings_yield_pct")
        raw_de = sa.get("debt_to_equity_x")
        is_fin = bool(fin_map.get(sym, False))

        if not in_watch:
            min_q = min_roe_fin if is_fin else min_roe_nf
            if raw_roe is None or float(raw_roe) < min_q:
                continue
            if not is_fin and raw_de is not None and float(raw_de) > max_de_nf:
                continue
            if raw_ey is None or float(raw_ey) <= 0:
                continue

        roe_capped = min(max(float(raw_roe or 0.0), 0.0), 40.0)
        ey_capped = min(max(float(raw_ey or 0.0), 0.0), 15.0)
        score = 0.6 * (roe_capped / 8.0) + 0.4 * (ey_capped / 3.0)
        scored.append((in_watch, score, sym))

    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    return [sym for _, _, sym in scored[:limit]]


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest Stage A prices, fundamentals, shareholding, and TRI into market.db")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument("--universe", default=None, help="CSV path (defaults to config/nifty500.csv or config/watchlist.csv)")
    parser.add_argument("--bhavcopy", default=None, help="Optional local NSE CM-UDiFF bhavcopy .csv or .zip")
    parser.add_argument("--batch-size", type=int, default=50, help="yfinance batch size for EOD downloads")
    parser.add_argument("--info-workers", type=int, default=8, help="Concurrent workers for Stage A .info calls")
    parser.add_argument("--skip-yfinance", action="store_true", help="Skip yfinance network calls")
    parser.add_argument("--skip-info", action="store_true", help="Skip per-ticker yfinance .info calls")
    parser.add_argument(
        "--auto-financials",
        action="store_true",
        help="Auto-fetch 4-5Y yfinance annual statements for top ranked Gate-1 candidates when manual Screener CSV is absent",
    )
    parser.add_argument("--max-auto-financials", type=int, default=20, help="Max symbols for auto annual statements")
    parser.add_argument(
        "--fetch-shareholding",
        action="store_true",
        help="Attempt live NSE shareholding/pledge fetch for top candidates",
    )
    args = parser.parse_args()

    cfg = load_system_config(ROOT / "config")
    g1_cfg = cfg.thresholds["gate1_liquidity_size"]
    max_price = float(g1_cfg["max_share_price_inr"])
    min_adtv = float(g1_cfg["min_adtv_20d_cr"])

    uni_path = Path(args.universe) if args.universe else (
        ROOT / "config" / "nifty500.csv"
        if (ROOT / "config" / "nifty500.csv").exists()
        else ROOT / "config" / "watchlist.csv"
    )
    watchlist_syms = set()
    watch_path = ROOT / "config" / "watchlist.csv"
    if watch_path.exists():
        watchlist_syms = {r["symbol"] for r in load_universe_csv(watch_path)}

    with MarketDB(args.db) as db:
        uni_rows = load_universe_csv(uni_path)
        db.upsert_universe(uni_rows)
        symbols = [r["symbol"] for r in uni_rows]
        is_fin_map = {r["symbol"]: bool(r.get("is_financial")) for r in uni_rows}
        sym_set = set(symbols)

        # Auto-load verified public NSE promoter pledge CSV if committed under config/
        pledge_csv = ROOT / "config" / "promoter_pledge.csv"
        if pledge_csv.exists():
            pledge_rows = load_shareholding_csv(pledge_csv)
            if pledge_rows:
                n_pl = db.upsert_shareholding(pledge_rows)
                print(f"Loaded {n_pl} shareholding/pledge records from {pledge_csv.name}")

        if args.bhavcopy:
            bhav_rows = load_nse_bhavcopy_file(Path(args.bhavcopy), symbols_filter=sym_set)
            n_bhav = db.upsert_prices(bhav_rows)
            print(f"Imported {n_bhav} NSE bhavcopy rows from {args.bhavcopy}")

        stage_a_by_sym: Dict[str, dict] = {}
        top_targets: List[str] = []

        if not args.skip_yfinance:
            bars_by_sym, errs = fetch_yfinance_bars_batched(
                symbols, period="2y", min_bars=210, batch_size=args.batch_size
            )
            for sym, bars in bars_by_sym.items():
                db.upsert_prices(bars)

            if not args.skip_info and bars_by_sym:
                with ThreadPoolExecutor(max_workers=max(1, args.info_workers)) as pool:
                    futs = {
                        pool.submit(fetch_yfinance_stage_a_info, sym, bars[-1]["trade_date"]): sym
                        for sym, bars in bars_by_sym.items()
                    }
                    for fut in as_completed(futs):
                        sym = futs[fut]
                        try:
                            sa = fut.result()
                            stage_a_by_sym[sym] = sa
                            db.upsert_fundamentals_stage_a(sa)
                        except Exception:
                            pass

            print(f"yfinance Stage A batched complete: {len(bars_by_sym)}/{len(symbols)} OK; failures={len(errs)}")
            for sym, err in list(errs.items())[:10]:
                print(f"  FAILED {sym}: {err}")

            top_targets = _select_top_candidates_for_auto_financials(
                bars_by_sym=bars_by_sym,
                stage_a_by_sym=stage_a_by_sym,
                watchlist_syms=watchlist_syms,
                max_share_price=max_price,
                min_adtv_cr=min_adtv,
                limit=args.max_auto_financials,
                is_financial_by_sym=is_fin_map,
                min_roe_nf=float(cfg.thresholds["gate2_non_financial"]["min_roce_5y_median_pct"]),
                min_roe_fin=float(cfg.thresholds["gate2_financial"]["min_roe_5y_median_pct"]),
                max_de_nf=float(cfg.thresholds["gate2_non_financial"]["max_debt_to_equity"]),
            )

            if args.auto_financials and top_targets:
                auto_ok = 0
                for sym in top_targets:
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
                print(f"Auto annual statements populated for {auto_ok} top Gate-1 candidates")

            if args.fetch_shareholding and top_targets:
                sess = requests.Session()
                sh_ok = 0
                for sym in top_targets:
                    rec, _ = fetch_nse_shareholding(sym, session=sess)
                    if rec:
                        db.upsert_shareholding([rec])
                        sh_ok += 1
                print(f"NSE shareholding/pledge fetched for {sh_ok}/{len(top_targets)} top candidates")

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
