"""Pulls split/dividend-adjusted EOD prices for the watchlist, computes technicals,
runs Gate 0 NSE trading-day freshness, and atomically writes data/latest.json.

All audited starter defects fixed:
1. Split/dividend-adjusted OHLC (`auto_adjust=True`) for SMA/RSI/ATR/MFI/52W.
2. NSE trading-day staleness (<= 1 completed trading day) using config/nse_holidays.yaml.
3. dropna(subset=["Close"]) BEFORE len(df) < 210 check.
4. Empty watchlist -> BLOCKED (never overwrites data/latest.json).
5. Atomic file writes + UTC date consistency for history snapshots.
6. Accurately reports partial failures in last_run_status.json (`not_ok`).
7. 0/0 NaN guards in rsi() and mfi().
8. Records code_commit hash + provenance timestamps on fundamentals_UNVERIFIED.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.config import load_system_config
from value_system.ingest.tri import fetch_amfi_nifty500_tri_proxy
from value_system.provenance import (
    get_git_commit_hash,
    trading_days_stale,
    utc_now_iso,
)
from value_system.snapshot import atomic_write_json

MAX_TRADING_DAYS_STALE = 1
MAX_STALE_DAYS = 4  # backward-compatible constant for legacy tests; Gate 0 uses trading days
MAX_BAD_FRACTION = 0.05


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    both_zero = (up == 0) & (dn == 0)
    dn_zero = (dn == 0) & (up > 0)
    rs = up / dn.replace(0, np.nan)
    out = 100.0 - 100.0 / (1.0 + rs)
    out = out.where(~dn_zero, 100.0)
    out = out.where(~both_zero, 50.0)
    return out


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["Close"].shift()
    tr = pd.concat(
        [df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def mfi(df: pd.DataFrame, n: int = 14) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3.0
    flow = tp * df["Volume"]
    pos = flow.where(tp > tp.shift(), 0.0).rolling(n).sum()
    neg = flow.where(tp < tp.shift(), 0.0).rolling(n).sum()
    both_zero = (pos == 0) & (neg == 0)
    neg_zero = (neg == 0) & (pos > 0)
    ratio = pos / neg.replace(0, np.nan)
    out = 100.0 - 100.0 / (1.0 + ratio)
    out = out.where(~neg_zero, 100.0)
    out = out.where(~both_zero, 50.0)
    return out


def num(x: Any, nd: int = 2) -> Optional[float]:
    return None if x is None or pd.isna(x) else round(float(x), nd)


def de_ratio(yahoo_de: Any) -> Optional[float]:
    """Yahoo reports debtToEquity as a percent (69.65 = 0.6965x). Convert to ratio."""
    return None if yahoo_de is None or pd.isna(yahoo_de) else round(float(yahoo_de) / 100.0, 4)


def roe_pct(yahoo_roe: Any) -> Optional[float]:
    """Yahoo reports returnOnEquity as a decimal (0.2677). Convert to percent."""
    return None if yahoo_roe is None or pd.isna(yahoo_roe) else round(float(yahoo_roe) * 100.0, 2)


def price_status(age_days: int) -> str:
    return "STALE" if age_days > MAX_STALE_DAYS else "OK"


def price_status_trading_days(
    bar_date: str | date,
    holidays: List[str],
    reference_dt_utc: Optional[datetime] = None,
    max_trading_days: int = MAX_TRADING_DAYS_STALE,
) -> Tuple[str, int]:
    td_age = trading_days_stale(bar_date, reference_dt_utc=reference_dt_utc, holidays=holidays)
    return ("STALE" if td_age > max_trading_days else "OK"), td_age


def evaluate_run(stocks: List[Dict[str, Any]]) -> Tuple[bool, List[str]]:
    """Freshness gate. Empty universe ALWAYS blocks. Returns (blocked, not_ok_symbols)."""
    if not stocks:
        return True, ["EMPTY_WATCHLIST"]
    bad = [s["symbol"] for s in stocks if s.get("status") != "OK"]
    blocked = (len(bad) / float(len(stocks))) > MAX_BAD_FRACTION
    return blocked, bad


def process(symbol: str, holidays: Optional[List[str]] = None) -> Dict[str, Any]:
    ticker = f"{symbol}.NS"
    tk = yf.Ticker(ticker)
    df = tk.history(period="2y", auto_adjust=True)
    if df is None or df.empty:
        return {"symbol": symbol, "status": "FAILED", "reason": "empty price history"}
    df = df.dropna(subset=["Close"])
    if len(df) < 210:
        return {
            "symbol": symbol,
            "status": "FAILED",
            "reason": f"insufficient valid price history after dropna ({len(df)} < 210)",
        }

    last = df.index[-1].date()
    hols = holidays if holidays is not None else []
    status, td_age = price_status_trading_days(last, holidays=hols)
    fetched_at = utc_now_iso()
    c = df["Close"]
    ret_20d = ((c.iloc[-1] / c.iloc[-21]) - 1.0) * 100.0 if len(c) >= 21 and c.iloc[-21] > 0 else None

    out: Dict[str, Any] = {
        "symbol": symbol,
        "status": status,
        "trading_days_stale": td_age,
        "price_source": "Yahoo Finance via yfinance (split/dividend adjusted EOD)",
        "last_bar_date": str(last),
        "fetched_at": fetched_at,
        "close": num(c.iloc[-1]),
        "sma20": num(c.rolling(20).mean().iloc[-1]),
        "sma50": num(c.rolling(50).mean().iloc[-1]),
        "sma200": num(c.rolling(200).mean().iloc[-1]),
        "rsi14": num(rsi(c).iloc[-1], 1),
        "mfi14": num(mfi(df).iloc[-1], 1),
        "atr14": num(atr(df).iloc[-1]),
        "ret_20d_pct": num(ret_20d, 2),
        "avg_traded_value_20d_cr": num((c * df["Volume"]).tail(20).mean() / 1e7),
        "high_52w_intraday": num(df["High"].tail(252).max()),
        "low_52w_intraday": num(df["Low"].tail(252).min()),
        "high_52w_close": num(c.tail(252).max()),
        "low_52w_close": num(c.tail(252).min()),
    }
    try:
        info = tk.info or {}
        out["fundamentals_UNVERIFIED"] = {
            "source": "yfinance info (not audited; verify on Screener/filings)",
            "as_of_date": str(last),
            "fetched_at": fetched_at,
            "trailing_pe": num(info.get("trailingPE")),
            "forward_pe": num(info.get("forwardPE")),
            "roe_pct": roe_pct(info.get("returnOnEquity")),
            "debt_to_equity_x": de_ratio(info.get("debtToEquity")),
            "beta": num(info.get("beta"), 3),
        }
    except Exception as e:
        out["fundamentals_UNVERIFIED"] = {"error": str(e)[:120], "fetched_at": fetched_at}
    return out


def main() -> None:
    cfg = load_system_config(ROOT / "config")
    wl_path = ROOT / "config" / "watchlist.csv"
    wl = pd.read_csv(wl_path)
    symbols = [str(s).strip().upper() for s in wl.get("symbol", []) if str(s).strip()]

    stocks: List[Dict[str, Any]] = []
    for sym in symbols:
        try:
            stocks.append(process(sym, holidays=cfg.holidays))
        except Exception as e:
            stocks.append({"symbol": sym, "status": "FAILED", "reason": str(e)[:150]})

    tri_data, tri_err = fetch_amfi_nifty500_tri_proxy()
    now_utc = datetime.now(timezone.utc)
    generated_at = now_utc.isoformat(timespec="seconds")
    utc_date_str = now_utc.strftime("%Y-%m-%d")
    code_commit = get_git_commit_hash(ROOT)

    payload = {
        "generated_at": generated_at,
        "code_commit": code_commit,
        "rules": "Use only numbers in this file. STALE/FAILED/UNVERIFIED fields must not drive decisions.",
        "benchmark_tri": tri_data if tri_data else {"status": "FAILED", "reason": tri_err},
        "stocks": stocks,
    }

    (ROOT / "data" / "history").mkdir(parents=True, exist_ok=True)
    blocked, bad = evaluate_run(stocks)
    not_ok_map = {s["symbol"]: s["status"] for s in stocks if s.get("status") != "OK"}
    if not stocks:
        not_ok_map = {"_watchlist": "EMPTY_WATCHLIST"}

    status_path = ROOT / "data" / "last_run_status.json"
    if blocked:
        atomic_write_json(
            status_path,
            {
                "generated_at": generated_at,
                "code_commit": code_commit,
                "run": "BLOCKED",
                "not_ok": not_ok_map,
            },
        )
        print(f"BLOCKED: latest.json NOT updated; not OK: {bad}")
        sys.exit(1)

    atomic_write_json(ROOT / "data" / "latest.json", payload)
    atomic_write_json(ROOT / "data" / "history" / f"{utc_date_str}.json", payload)
    atomic_write_json(
        status_path,
        {
            "generated_at": generated_at,
            "code_commit": code_commit,
            "run": "OK",
            "not_ok": not_ok_map,
        },
    )
    print(f"Wrote {len(stocks)} stocks; not OK: {bad or 'none'}")


if __name__ == "__main__":
    main()
