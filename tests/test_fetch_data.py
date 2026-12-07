import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_data as fd


def ohlcv(close, high=None, low=None, vol=None):
    close = pd.Series(close, dtype=float)
    return pd.DataFrame({
        "Open": close, "Close": close,
        "High": close if high is None else pd.Series(high, dtype=float),
        "Low": close if low is None else pd.Series(low, dtype=float),
        "Volume": pd.Series([1000.0] * len(close) if vol is None else vol, dtype=float),
    })


def wilder_rsi_loop(prices, n=14):
    """Independent loop version of Wilder smoothing (same seed as the pandas code)."""
    gains = [0.0] + [max(prices[i] - prices[i - 1], 0) for i in range(1, len(prices))]
    losses = [0.0] + [max(prices[i - 1] - prices[i], 0) for i in range(1, len(prices))]
    avg_g, avg_l = gains[1], losses[1]
    for i in range(2, len(prices)):
        avg_g = avg_g * (1 - 1 / n) + gains[i] / n
        avg_l = avg_l * (1 - 1 / n) + losses[i] / n
    return 100 - 100 / (1 + avg_g / avg_l)


def test_rsi_matches_independent_loop():
    rng = np.random.default_rng(7)
    prices = list(100 + np.cumsum(rng.normal(0, 1, 80)))
    got = fd.rsi(pd.Series(prices)).iloc[-1]
    assert got == pytest.approx(wilder_rsi_loop(prices), abs=1e-6)


def test_rsi_extremes_and_flat_zero_guard():
    up = pd.Series(range(1, 40), dtype=float)
    down = pd.Series(range(40, 1, -1), dtype=float)
    flat = pd.Series([100.0] * 40, dtype=float)
    assert fd.rsi(up).iloc[-1] == pytest.approx(100.0)
    assert fd.rsi(down).iloc[-1] == pytest.approx(0.0, abs=1e-9)
    assert fd.rsi(flat).iloc[-1] == pytest.approx(50.0)


def test_atr_constant_range():
    close = [100.0] * 40
    df = ohlcv(close, high=[102.0] * 40, low=[98.0] * 40)
    assert fd.atr(df).iloc[-1] == pytest.approx(4.0)


def test_mfi_hand_calculated_and_flat_guard():
    df = ohlcv([10, 11, 10.5, 12], vol=[100, 100, 100, 100])
    pos = 11 * 100 + 12 * 100
    neg = 10.5 * 100
    expected = 100 - 100 / (1 + pos / neg)
    assert fd.mfi(df, n=3).iloc[-1] == pytest.approx(expected)

    flat_df = ohlcv([100.0] * 20, vol=[0.0] * 20)
    assert fd.mfi(flat_df, n=14).iloc[-1] == pytest.approx(50.0)


def test_unit_conversions():
    assert fd.de_ratio(69.65) == pytest.approx(0.6965)
    assert fd.de_ratio(None) is None
    assert fd.roe_pct(0.2677) == pytest.approx(26.77)
    assert fd.roe_pct(None) is None


def test_trading_day_freshness_weekend_vs_midweek():
    # Sunday Dec 6, 2026 10:00 UTC -> latest NSE trading day is Friday Dec 4, 2026 (0 trading days stale)
    ref_sun = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    st, td = fd.price_status_trading_days("2026-12-04", holidays=[], reference_dt_utc=ref_sun)
    assert st == "OK" and td == 0

    # Thursday Dec 10, 2026 12:00 UTC (17:30 IST after close) -> Monday Dec 7 is 3 trading days stale => STALE
    ref_thu = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    st2, td2 = fd.price_status_trading_days("2026-12-07", holidays=[], reference_dt_utc=ref_thu)
    assert st2 == "STALE" and td2 == 3


def mk(status, n):
    return [{"symbol": f"S{i}", "status": status} for i in range(n)]


def test_empty_watchlist_blocks():
    blocked, bad = fd.evaluate_run([])
    assert blocked and bad == ["EMPTY_WATCHLIST"]


def test_freshness_gate_blocks_over_5_percent():
    stocks = mk("OK", 94) + mk("STALE", 6)
    blocked, bad = fd.evaluate_run(stocks)
    assert blocked and len(bad) == 6


def test_freshness_gate_allows_5_percent_or_less():
    stocks = mk("OK", 95) + mk("FAILED", 5)
    blocked, _ = fd.evaluate_run(stocks)
    assert not blocked


def test_small_watchlist_any_failure_blocks():
    blocked, _ = fd.evaluate_run(mk("OK", 3) + mk("FAILED", 1))
    assert blocked
