"""Stage A EOD price ingestion & automated multi-year yfinance financial statements.

Supports:
- Local NSE CM-UDiFF bhavcopy CSV/ZIP parser
- Batched `yf.download(..., group_by='ticker', auto_adjust=True, threads=True)` for 500-stock scale
- Automated 5-year annual statement extraction from yfinance (never overwrites manual Screener CSVs)
"""
from __future__ import annotations

import csv
import io
import math
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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


def _df_to_bar_rows(symbol: str, df_adj: Any, min_bars: int, ts: str) -> List[Dict[str, Any]]:
    if df_adj is None or df_adj.empty:
        raise RuntimeError("empty adjusted price history from yfinance")
    df_clean = df_adj.dropna(subset=["Close"])
    if len(df_clean) < min_bars:
        raise RuntimeError(f"insufficient valid price bars after dropna: {len(df_clean)} < {min_bars}")
    bars: List[Dict[str, Any]] = []
    for idx, row in df_clean.iterrows():
        close_p = float(row["Close"])
        vol = float(row.get("Volume") or 0.0)
        bars.append({
            "symbol": symbol,
            "trade_date": str(idx.date()),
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
    return bars


def fetch_yfinance_bars_batched(
    symbols: Sequence[str],
    period: str = "2y",
    min_bars: int = 210,
    batch_size: int = 50,
    pause_seconds: float = 0.5,
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, str]]:
    """Batch-download split/dividend-adjusted EOD bars cleanly for up to 500 NSE stocks."""
    import yfinance as yf  # type: ignore

    ts = utc_now_iso()
    bars_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    errors: Dict[str, str] = {}
    sym_list = [s.strip().upper() for s in symbols if s.strip()]

    for i in range(0, len(sym_list), batch_size):
        batch = sym_list[i : i + batch_size]
        tickers = [f"{s}.NS" for s in batch]
        try:
            raw = yf.download(
                tickers=tickers,
                period=period,
                auto_adjust=True,
                group_by="ticker",
                threads=True,
                progress=False,
            )
        except Exception as exc:
            for s in batch:
                errors[s] = f"batch download failed: {str(exc)[:100]}"
            continue

        for s, tk in zip(batch, tickers):
            try:
                if len(batch) == 1:
                    sub = raw[tk] if (hasattr(raw.columns, "levels") and tk in raw.columns.get_level_values(0)) else raw
                else:
                    if not hasattr(raw.columns, "levels") or tk not in raw.columns.get_level_values(0):
                        raise RuntimeError("ticker missing from batch response")
                    sub = raw[tk]
                bars_by_sym[s] = _df_to_bar_rows(s, sub, min_bars=min_bars, ts=ts)
            except Exception as exc:
                errors[s] = str(exc)[:120]

        if i + batch_size < len(sym_list) and pause_seconds > 0:
            time.sleep(pause_seconds)

    return bars_by_sym, errors


def fetch_yfinance_stage_a_info(symbol: str, as_of_date: str) -> Dict[str, Any]:
    """Fetch UNVERIFIED Stage A valuation & quality ratios from yfinance .info."""
    import pandas as pd  # type: ignore
    import yfinance as yf  # type: ignore

    ts = utc_now_iso()
    stage_a: Dict[str, Any] = {
        "symbol": symbol,
        "as_of_date": as_of_date,
        "is_unverified": 1,
        "source": "yfinance info (UNVERIFIED Stage A - cross-check on Screener/filings)",
        "fetched_at": ts,
    }
    try:
        info = yf.Ticker(f"{symbol}.NS").info or {}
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
    return stage_a


def fetch_yfinance_bars_and_stage_a(
    symbol: str,
    period: str = "2y",
    min_bars: int = 210,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Backward-compatible single-symbol fetcher."""
    bars_map, errs = fetch_yfinance_bars_batched([symbol], period=period, min_bars=min_bars, batch_size=1, pause_seconds=0)
    if symbol not in bars_map:
        raise RuntimeError(errs.get(symbol, "unknown fetch failure"))
    bars = bars_map[symbol]
    stage_a = fetch_yfinance_stage_a_info(symbol, as_of_date=bars[-1]["trade_date"])
    return bars, stage_a


def _pick_stmt_val(df: Any, col: Any, candidates: Sequence[str]) -> Optional[float]:
    if df is None or df.empty or col not in df.columns:
        return None
    for name in candidates:
        if name in df.index:
            val = df.loc[name, col]
            if val is not None:
                try:
                    f = float(val)
                    if not math.isnan(f) and not math.isinf(f):
                        return f
                except (TypeError, ValueError):
                    continue
    return None


def fetch_yfinance_annual_stage_b(symbol: str) -> List[Dict[str, Any]]:
    """Automatically extract 4-5 years of annual financials (in INR Crore) from yfinance.

    Tagged explicitly as `AUTO_YFINANCE_UNAUDITED` so manual Screener CSVs always
    take precedence. Missing fields stay None (never fabricated).
    """
    import yfinance as yf  # type: ignore

    tk = yf.Ticker(f"{symbol}.NS")
    fin = tk.financials
    cf = tk.cashflow
    bs = tk.balance_sheet
    if fin is None or fin.empty:
        return []

    ts = utc_now_iso()
    rows: List[Dict[str, Any]] = []
    cols = sorted(list(fin.columns))

    for col in cols:
        fy_date = str(col)[:10]
        fy_year = int(fy_date[:4])
        fy_label = f"FY{str(fy_year)[-2:]}"

        rev = _pick_stmt_val(fin, col, ("Total Revenue", "Operating Revenue"))
        ebit = _pick_stmt_val(fin, col, ("EBIT", "Operating Income"))
        pat = _pick_stmt_val(fin, col, ("Net Income", "Net Income Continuous Operations"))
        ocf = _pick_stmt_val(cf, col, ("Operating Cash Flow",))
        capex = _pick_stmt_val(cf, col, ("Capital Expenditure",))
        fcf = _pick_stmt_val(cf, col, ("Free Cash Flow",))
        debt = _pick_stmt_val(bs, col, ("Total Debt", "Long Term Debt"))
        cash = _pick_stmt_val(bs, col, ("Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"))
        equity = _pick_stmt_val(bs, col, ("Stockholders Equity",))
        shares = _pick_stmt_val(bs, col, ("Ordinary Shares Number", "Share Issued"))

        # Convert INR to INR Crore (1 Cr = 1e7)
        to_cr = lambda x: None if x is None else round(x / 1e7, 2)
        rev_cr, ebit_cr, pat_cr = to_cr(rev), to_cr(ebit), to_cr(pat)
        ocf_cr = to_cr(ocf)
        capex_cr = None if capex is None else round(abs(capex) / 1e7, 2)
        fcf_cr = to_cr(fcf)
        debt_cr, cash_cr, eq_cr = to_cr(debt), to_cr(cash), to_cr(equity)
        shares_cr = None if shares is None else round(shares / 1e7, 4)

        roce_pct = None
        if ebit_cr is not None and eq_cr is not None:
            cap_emp = eq_cr + (debt_cr or 0.0)
            if cap_emp > 0:
                roce_pct = round((ebit_cr / cap_emp) * 100.0, 2)

        roe_pct = None
        if pat_cr is not None and eq_cr is not None and eq_cr > 0:
            roe_pct = round((pat_cr / eq_cr) * 100.0, 2)

        rows.append({
            "symbol": symbol.upper(),
            "fiscal_year": fy_label,
            "consolidation_type": "CONSOLIDATED",
            "revenue_cr": rev_cr,
            "ebit_cr": ebit_cr,
            "pat_cr": pat_cr,
            "ocf_cr": ocf_cr,
            "capex_cr": capex_cr,
            "fcf_cr": fcf_cr,
            "total_debt_cr": debt_cr,
            "cash_cr": cash_cr,
            "equity_cr": eq_cr,
            "shares_cr": shares_cr,
            "roce_pct": roce_pct,
            "roe_pct": roe_pct,
            "gnpa_pct": None,
            "nnpa_pct": None,
            "car_pct": None,
            "promoter_pledge_pct": None,
            "cross_check_status": "AUTO_YFINANCE_UNAUDITED",
            "source": "Yahoo Finance annual statements via yfinance (auto; cross-check vs Screener)",
            "as_of_date": fy_date,
            "fetched_at": ts,
        })
    return rows
