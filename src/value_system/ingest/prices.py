"""Stage A EOD price ingestion: NSE CM-UDiFF bhavcopy parser + yfinance adjusted fallback.

Fixes audited starter defects:
- Uses split/dividend-adjusted OHLC (`auto_adjust=True`) for technicals.
- Drops NaN Close rows BEFORE minimum-length checks (`len >= 210`).
- Attaches explicit `source`, `as_of_date`, and `fetched_at` to every record.
"""
from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..provenance import utc_now_iso


def parse_nse_bhavcopy_csv(
    csv_text: str,
    symbols_filter: Optional[set] = None,
    fetched_at: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Parse NSE CM-UDiFF (or legacy EQ) bhavcopy CSV into normalized prices_eod rows."""
    ts = fetched_at or utc_now_iso()
    reader = csv.DictReader(io.StringIO(csv_text))
    rows: List[Dict[str, Any]] = []
    for raw in reader:
        norm = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
        sym = (norm.get("TckrSymb") or norm.get("SYMBOL") or "").upper()
        series = (norm.get("SctySrs") or norm.get("SERIES") or "").upper()
        if not sym or series not in ("EQ", "BE", "BZ", ""):
            continue
        if symbols_filter and sym not in symbols_filter:
            continue

        trade_date = (norm.get("TradDt") or norm.get("TIMESTAMP") or "")[:10]
        close_s = norm.get("ClsPric") or norm.get("CLOSE")
        if not trade_date or not close_s:
            continue

        open_p = float(norm.get("OpnPric") or norm.get("OPEN") or close_s)
        high_p = float(norm.get("HghPric") or norm.get("HIGH") or close_s)
        low_p = float(norm.get("LwPric") or norm.get("LOW") or close_s)
        close_p = float(close_s)
        vol = float(norm.get("TtlTradgVol") or norm.get("TOTTRDQTY") or 0.0)
        val_raw = norm.get("TtlTrfVal") or norm.get("TOTTRDVAL")
        traded_val_cr = (float(val_raw) / 1e7) if val_raw else ((close_p * vol) / 1e7)

        rows.append({
            "symbol": sym,
            "trade_date": trade_date,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "adj_close": close_p,
            "volume": vol,
            "traded_value_cr": round(traded_val_cr, 4),
            "source": "NSE CM-UDiFF Bhavcopy",
            "fetched_at": ts,
        })
    return rows


def load_nse_bhavcopy_file(
    path: Path,
    symbols_filter: Optional[set] = None,
) -> List[Dict[str, Any]]:
    """Load a locally downloaded NSE bhavcopy .csv or .csv.zip file."""
    p = Path(path)
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as zf:
            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_names:
                raise ValueError(f"No CSV inside bhavcopy archive: {p}")
            csv_text = zf.read(csv_names[0]).decode("utf-8-sig", errors="replace")
    else:
        csv_text = p.read_text(encoding="utf-8-sig", errors="replace")
    return parse_nse_bhavcopy_csv(csv_text, symbols_filter=symbols_filter)


def fetch_yfinance_bars_and_stage_a(
    symbol: str,
    period: str = "2y",
    min_bars: int = 210,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Fetch split/dividend-adjusted EOD bars + UNVERIFIED Stage A ratios from yfinance."""
    import pandas as pd  # type: ignore
    import yfinance as yf  # type: ignore

    ticker_sym = f"{symbol}.NS"
    tk = yf.Ticker(ticker_sym)
    # Split/dividend-adjusted OHLC keeps 200D SMA, RSI, ATR, and 52W levels consistent
    df_adj = tk.history(period=period, auto_adjust=True)
    if df_adj is None or df_adj.empty:
        raise RuntimeError("empty adjusted price history from yfinance")
    df_adj = df_adj.dropna(subset=["Close"])
    if len(df_adj) < min_bars:
        raise RuntimeError(f"insufficient valid price bars after dropna: {len(df_adj)} < {min_bars}")

    ts = utc_now_iso()
    bars: List[Dict[str, Any]] = []
    for idx, row in df_adj.iterrows():
        tdate = str(idx.date())
        close_p = float(row["Close"])
        vol = float(row.get("Volume") or 0.0)
        bars.append({
            "symbol": symbol,
            "trade_date": tdate,
            "open": float(row["Open"]),
            "high": float(row["High"]),
            "low": float(row["Low"]),
            "close": close_p,
            "adj_close": close_p,
            "volume": vol,
            "traded_value_cr": round((close_p * vol) / 1e7, 4),
            "source": "Yahoo Finance via yfinance (split/div adjusted EOD)",
            "fetched_at": ts,
        })

    stage_a: Dict[str, Any] = {
        "symbol": symbol,
        "as_of_date": bars[-1]["trade_date"],
        "is_unverified": 1,
        "source": "yfinance info (UNVERIFIED Stage A - cross-check on Screener/filings)",
        "fetched_at": ts,
    }
    try:
        info = tk.info or {}
        pe = info.get("trailingPE")
        de_raw = info.get("debtToEquity")
        roe_raw = info.get("returnOnEquity")
        mcap = info.get("marketCap")
        stage_a.update({
            "trailing_pe": None if pe is None or pd.isna(pe) else round(float(pe), 2),
            "forward_pe": None if info.get("forwardPE") is None or pd.isna(info.get("forwardPE")) else round(float(info["forwardPE"]), 2),
            "pb": None if info.get("priceToBook") is None or pd.isna(info.get("priceToBook")) else round(float(info["priceToBook"]), 2),
            "roe_pct": None if roe_raw is None or pd.isna(roe_raw) else round(float(roe_raw) * 100.0, 2),
            "debt_to_equity_x": None if de_raw is None or pd.isna(de_raw) else round(float(de_raw) / 100.0, 4),
            "market_cap_cr": None if mcap is None or pd.isna(mcap) else round(float(mcap) / 1e7, 2),
            "beta": None if info.get("beta") is None or pd.isna(info.get("beta")) else round(float(info["beta"]), 3),
            "earnings_yield_pct": round(100.0 / float(pe), 2) if (pe is not None and not pd.isna(pe) and float(pe) > 0) else None,
        })
    except Exception as exc:
        stage_a["error"] = str(exc)[:120]

    return bars, stage_a
