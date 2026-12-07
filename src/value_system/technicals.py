"""Deterministic technical indicators (pure-Python core, zero NaN/0-div crashes).

All price-based indicators MUST be computed on split/bonus-adjusted OHLCV series
to avoid false breaks across corporate actions.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence


def _clean_float(val: Optional[float], ndigits: int = 2) -> Optional[float]:
    if val is None or isinstance(val, bool) or math.isnan(val) or math.isinf(val):
        return None
    return round(float(val), ndigits)


def sma_series(values: Sequence[float], window: int) -> List[Optional[float]]:
    if window <= 0:
        raise ValueError("window must be positive")
    out: List[Optional[float]] = []
    running = 0.0
    for i, v in enumerate(values):
        running += float(v)
        if i >= window:
            running -= float(values[i - window])
        if i + 1 >= window:
            out.append(running / window)
        else:
            out.append(None)
    return out


def wilder_rsi_series(closes: Sequence[float], n: int = 14) -> List[Optional[float]]:
    """Wilder-smoothed RSI(n) matching pandas ewm(alpha=1/n, adjust=False) with 0/0 guards."""
    if n <= 0:
        raise ValueError("n must be positive")
    m = len(closes)
    if m < 2:
        return [None] * m
    alpha = 1.0 / n
    out: List[Optional[float]] = [None] * m
    avg_up: Optional[float] = None
    avg_dn: Optional[float] = None

    for i in range(1, m):
        diff = float(closes[i]) - float(closes[i - 1])
        up = max(diff, 0.0)
        dn = max(-diff, 0.0)
        if avg_up is None or avg_dn is None:
            avg_up = up
            avg_dn = dn
        else:
            avg_up = (1.0 - alpha) * avg_up + alpha * up
            avg_dn = (1.0 - alpha) * avg_dn + alpha * dn

        if avg_up == 0.0 and avg_dn == 0.0:
            out[i] = 50.0
        elif avg_dn == 0.0:
            out[i] = 100.0
        else:
            rs = avg_up / avg_dn
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def wilder_atr_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    n: int = 14,
) -> List[Optional[float]]:
    """Wilder-smoothed ATR(n) matching pandas ewm(alpha=1/n, adjust=False)."""
    m = len(closes)
    if not (len(highs) == len(lows) == m):
        raise ValueError("highs, lows, closes must have identical lengths")
    if m == 0:
        return []
    alpha = 1.0 / n
    out: List[Optional[float]] = []
    ewm_val: Optional[float] = None
    for i in range(m):
        h, l = float(highs[i]), float(lows[i])
        if i == 0:
            tr = h - l
        else:
            pc = float(closes[i - 1])
            tr = max(h - l, abs(h - pc), abs(l - pc))
        ewm_val = tr if ewm_val is None else (1.0 - alpha) * ewm_val + alpha * tr
        out.append(ewm_val)
    return out


def mfi_series(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
    n: int = 14,
) -> List[Optional[float]]:
    """Money Flow Index(n) with strict 0/0 protection."""
    m = len(closes)
    if not (len(highs) == len(lows) == len(volumes) == m):
        raise ValueError("OHLCV sequences must have identical lengths")
    if m == 0:
        return []
    tp = [(float(highs[i]) + float(lows[i]) + float(closes[i])) / 3.0 for i in range(m)]
    pos = [0.0] * m
    neg = [0.0] * m
    for i in range(1, m):
        flow = tp[i] * float(volumes[i])
        if tp[i] > tp[i - 1]:
            pos[i] = flow
        elif tp[i] < tp[i - 1]:
            neg[i] = flow

    out: List[Optional[float]] = [None] * m
    for i in range(n - 1, m):
        p_sum = sum(pos[i - n + 1 : i + 1])
        n_sum = sum(neg[i - n + 1 : i + 1])
        if p_sum == 0.0 and n_sum == 0.0:
            out[i] = 50.0
        elif n_sum == 0.0:
            out[i] = 100.0
        else:
            out[i] = 100.0 - (100.0 / (1.0 + p_sum / n_sum))
    return out


def compute_technical_snapshot(
    bars: Sequence[Dict[str, float]],
    min_bars_for_sma200: int = 200,
) -> Dict[str, Optional[float]]:
    """Compute full technical snapshot from chronological split-adjusted OHLCV bars.

    Each bar dict must provide keys: high, low, close, volume (and optionally raw_close).
    """
    clean_bars = [
        b for b in bars
        if b.get("close") is not None and not math.isnan(float(b["close"]))
    ]
    if len(clean_bars) < min_bars_for_sma200:
        raise ValueError(f"Insufficient valid bars: {len(clean_bars)} < {min_bars_for_sma200}")

    highs = [float(b["high"]) for b in clean_bars]
    lows = [float(b["low"]) for b in clean_bars]
    closes = [float(b["close"]) for b in clean_bars]
    vols = [float(b.get("volume") or 0.0) for b in clean_bars]

    sma20 = sma_series(closes, 20)[-1]
    sma50 = sma_series(closes, 50)[-1]
    sma200 = sma_series(closes, 200)[-1]
    rsi14 = wilder_rsi_series(closes, 14)[-1]
    atr14 = wilder_atr_series(highs, lows, closes, 14)[-1]
    mfi14 = mfi_series(highs, lows, closes, vols, 14)[-1]

    # 20-day average traded value in INR Crore (1 Cr = 1e7)
    last_20 = clean_bars[-20:]
    tv_20 = []
    for b in last_20:
        if b.get("traded_value_cr") is not None:
            tv_20.append(float(b["traded_value_cr"]))
        else:
            px = float(b.get("raw_close", b["close"]))
            tv_20.append((px * float(b.get("volume") or 0.0)) / 1e7)
    adtv_20d_cr = sum(tv_20) / len(tv_20)

    # 20-trading-day return %
    ret_20d_pct = None
    if len(closes) >= 21 and closes[-21] > 0:
        ret_20d_pct = ((closes[-1] / closes[-21]) - 1.0) * 100.0

    win_52w_close = closes[-252:]
    win_52w_high = highs[-252:]
    win_52w_low = lows[-252:]

    return {
        "close": _clean_float(closes[-1], 2),
        "sma20": _clean_float(sma20, 2),
        "sma50": _clean_float(sma50, 2),
        "sma200": _clean_float(sma200, 2),
        "rsi14": _clean_float(rsi14, 1),
        "mfi14": _clean_float(mfi14, 1),
        "atr14": _clean_float(atr14, 2),
        "ret_20d_pct": _clean_float(ret_20d_pct, 2),
        "avg_traded_value_20d_cr": _clean_float(adtv_20d_cr, 2),
        "high_52w_intraday": _clean_float(max(win_52w_high), 2),
        "low_52w_intraday": _clean_float(min(win_52w_low), 2),
        "high_52w_close": _clean_float(max(win_52w_close), 2),
        "low_52w_close": _clean_float(min(win_52w_close), 2),
    }
