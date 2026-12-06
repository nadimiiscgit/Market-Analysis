"""Pulls EOD prices for the watchlist, computes technicals, writes data/latest.json.
Every field carries its source and date. Anything stale or missing is flagged, never filled in.
Fundamentals from yfinance are marked UNVERIFIED: cross-check against Screener/filings.
Units: roe_pct is a percent (26.8 = 26.8%); debt_to_equity_x is a ratio (0.70 = 0.70x).
52-week high/low are CLOSING-price based, not intraday."""
import json, sys
from datetime import datetime, timezone, date
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent.parent
MAX_STALE_DAYS = 4        # covers weekends; beyond this the price is flagged STALE
MAX_BAD_FRACTION = 0.05   # more than this share of stocks not OK blocks the whole run


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def atr(df, n=14):
    pc = df["Close"].shift()
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(), (df["Low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def mfi(df, n=14):
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    flow = tp * df["Volume"]
    pos = flow.where(tp > tp.shift(), 0.0).rolling(n).sum()
    neg = flow.where(tp < tp.shift(), 0.0).rolling(n).sum()
    return 100 - 100 / (1 + pos / neg)


def num(x, nd=2):
    return None if x is None or pd.isna(x) else round(float(x), nd)


def de_ratio(yahoo_de):
    """Yahoo reports debtToEquity as a percent (69.65 = 0.6965x). Convert to a ratio."""
    return None if yahoo_de is None or pd.isna(yahoo_de) else round(float(yahoo_de) / 100.0, 4)


def roe_pct(yahoo_roe):
    """Yahoo reports returnOnEquity as a decimal (0.2677). Convert to percent."""
    return None if yahoo_roe is None or pd.isna(yahoo_roe) else round(float(yahoo_roe) * 100.0, 2)


def price_status(age_days):
    return "STALE" if age_days > MAX_STALE_DAYS else "OK"


def evaluate_run(stocks):
    """Freshness gate. Returns (blocked, not_ok_symbols)."""
    bad = [s["symbol"] for s in stocks if s["status"] != "OK"]
    blocked = (len(bad) / max(len(stocks), 1)) > MAX_BAD_FRACTION
    return blocked, bad


def process(symbol):
    ticker = symbol + ".NS"
    df = yf.Ticker(ticker).history(period="2y", auto_adjust=False)
    if df.empty or len(df) < 210:
        return {"symbol": symbol, "status": "FAILED", "reason": "insufficient price history"}
    df = df.dropna(subset=["Close"])
    last = df.index[-1].date()
    age = (date.today() - last).days
    c = df["Close"]
    out = {
        "symbol": symbol,
        "status": price_status(age),
        "price_source": "Yahoo Finance via yfinance (unadjusted EOD)",
        "last_bar_date": str(last),
        "close": num(c.iloc[-1]),
        "sma20": num(c.rolling(20).mean().iloc[-1]),
        "sma50": num(c.rolling(50).mean().iloc[-1]),
        "sma200": num(c.rolling(200).mean().iloc[-1]),
        "rsi14": num(rsi(c).iloc[-1], 1),
        "mfi14": num(mfi(df).iloc[-1], 1),
        "atr14": num(atr(df).iloc[-1]),
        "avg_traded_value_20d_cr": num((c * df["Volume"]).tail(20).mean() / 1e7),
        "high_52w_close": num(c.tail(252).max()),
        "low_52w_close": num(c.tail(252).min()),
    }
    try:
        info = yf.Ticker(ticker).info
        out["fundamentals_UNVERIFIED"] = {
            "source": "yfinance info (not audited; verify on Screener/filings)",
            "trailing_pe": num(info.get("trailingPE")),
            "forward_pe": num(info.get("forwardPE")),
            "roe_pct": roe_pct(info.get("returnOnEquity")),
            "debt_to_equity_x": de_ratio(info.get("debtToEquity")),
        }
    except Exception as e:
        out["fundamentals_UNVERIFIED"] = {"error": str(e)[:100]}
    return out


def main():
    wl = pd.read_csv(ROOT / "config" / "watchlist.csv")
    stocks = []
    for sym in wl["symbol"]:
        try:
            stocks.append(process(sym))
        except Exception as e:
            stocks.append({"symbol": sym, "status": "FAILED", "reason": str(e)[:150]})
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rules": "Use only numbers in this file. STALE/FAILED/UNVERIFIED fields must not drive decisions.",
        "stocks": stocks,
    }
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "data" / "history").mkdir(exist_ok=True)
    blocked, bad = evaluate_run(stocks)
    status_path = ROOT / "data" / "last_run_status.json"
    if blocked:
        status = {"generated_at": payload["generated_at"], "run": "BLOCKED",
                  "not_ok": {s["symbol"]: s["status"] for s in stocks if s["status"] != "OK"}}
        status_path.write_text(json.dumps(status, indent=2))
        print(f"BLOCKED: latest.json NOT updated; not OK: {bad}")
        sys.exit(1)
    text = json.dumps(payload, indent=2)
    (ROOT / "data" / "latest.json").write_text(text)
    (ROOT / "data" / "history" / f"{date.today()}.json").write_text(text)
    status_path.write_text(json.dumps({"generated_at": payload["generated_at"], "run": "OK", "not_ok": {}}, indent=2))
    print(f"Wrote {len(stocks)} stocks; not OK: {bad or 'none'}")


if __name__ == "__main__":
    main()
