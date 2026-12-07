"""Indian equity delivery transaction costs, STCG/LTCG taxes, XIRR, TWRR & cash drag."""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .provenance import parse_iso_date


def buy_transaction_cost(trade_value_inr: float, costs_cfg: Dict[str, Any]) -> float:
    if trade_value_inr <= 0:
        return 0.0
    tc = costs_cfg["transaction_costs"]
    brokerage = trade_value_inr * float(tc["brokerage_pct"]) + float(tc["brokerage_flat_inr"])
    stt = trade_value_inr * float(tc["stt_buy_pct"])
    exch = trade_value_inr * float(tc["exchange_txn_pct"])
    sebi = trade_value_inr * float(tc["sebi_turnover_pct"])
    stamp = trade_value_inr * float(tc["stamp_duty_buy_pct"])
    gst = (brokerage + exch + sebi) * float(tc["gst_on_services_pct"])
    return round(brokerage + stt + exch + sebi + stamp + gst, 2)


def sell_transaction_cost(trade_value_inr: float, costs_cfg: Dict[str, Any]) -> float:
    if trade_value_inr <= 0:
        return 0.0
    tc = costs_cfg["transaction_costs"]
    brokerage = trade_value_inr * float(tc["brokerage_pct"]) + float(tc["brokerage_flat_inr"])
    stt = trade_value_inr * float(tc["stt_sell_pct"])
    exch = trade_value_inr * float(tc["exchange_txn_pct"])
    sebi = trade_value_inr * float(tc["sebi_turnover_pct"])
    gst = (brokerage + exch + sebi) * float(tc["gst_on_services_pct"])
    dp = float(tc["dp_charge_sell_inr"])
    return round(brokerage + stt + exch + sebi + gst + dp, 2)


def estimate_capital_gains_tax(
    realized_gain_inr: float,
    holding_days: int,
    costs_cfg: Dict[str, Any],
    ltcg_exemption_remaining_inr: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute Indian equity STCG (<=365d) or LTCG (>365d) tax on a realized gain."""
    tx = costs_cfg["taxes"]
    if realized_gain_inr <= 0:
        return {"tax_type": "LOSS_OR_ZERO", "taxable_gain_inr": 0.0, "tax_inr": 0.0, "effective_rate": 0.0}

    ltcg_days = int(tx["ltcg_holding_days"])
    if holding_days > ltcg_days:
        exemption = (
            float(tx["ltcg_annual_exemption_inr"])
            if ltcg_exemption_remaining_inr is None
            else max(0.0, float(ltcg_exemption_remaining_inr))
        )
        taxable = max(0.0, realized_gain_inr - exemption)
        rate = float(tx["ltcg_rate"])
        tax = round(taxable * rate, 2)
        return {
            "tax_type": "LTCG",
            "taxable_gain_inr": round(taxable, 2),
            "tax_inr": tax,
            "effective_rate": round(tax / realized_gain_inr, 4),
        }

    rate = float(tx["stcg_rate"])
    tax = round(realized_gain_inr * rate, 2)
    return {
        "tax_type": "STCG",
        "taxable_gain_inr": round(realized_gain_inr, 2),
        "tax_inr": tax,
        "effective_rate": round(rate, 4),
    }


def xirr(cashflows: Sequence[Tuple[str | date, float]]) -> Optional[float]:
    """Compute annualized XIRR for dated cash flows (outflows negative, inflows positive)."""
    if len(cashflows) < 2:
        return None
    parsed = sorted((parse_iso_date(d), float(cf)) for d, cf in cashflows)
    has_pos = any(cf > 0 for _, cf in parsed)
    has_neg = any(cf < 0 for _, cf in parsed)
    if not (has_pos and has_neg):
        return None

    t0 = parsed[0][0]
    years = [((d - t0).days / 365.0) for d, _ in parsed]
    amounts = [cf for _, cf in parsed]

    def npv(r: float) -> float:
        return sum(a / ((1.0 + r) ** t) for a, t in zip(amounts, years))

    def d_npv(r: float) -> float:
        return sum(-t * a / ((1.0 + r) ** (t + 1.0)) for a, t in zip(amounts, years))

    # Newton-Raphson first
    rate = 0.15
    for _ in range(100):
        if rate <= -0.9999:
            break
        f_val = npv(rate)
        df_val = d_npv(rate)
        if abs(f_val) < 1e-7:
            return round(rate, 6)
        if abs(df_val) < 1e-12:
            break
        nxt = rate - f_val / df_val
        if abs(nxt - rate) < 1e-7:
            return round(nxt, 6)
        rate = nxt

    # Robust bisection fallback
    low, high = -0.99, 10.0
    f_low = npv(low)
    for _ in range(200):
        mid = (low + high) / 2.0
        f_mid = npv(mid)
        if abs(f_mid) < 1e-7:
            return round(mid, 6)
        if (f_low > 0 and f_mid > 0) or (f_low < 0 and f_mid < 0):
            low, f_low = mid, f_mid
        else:
            high = mid
    return round((low + high) / 2.0, 6)


def twrr(subperiod_returns: Iterable[float]) -> float:
    """Time-Weighted Rate of Return from sub-period decimal returns (e.g., 0.05 = +5%)."""
    comp = 1.0
    for r in subperiod_returns:
        comp *= (1.0 + float(r))
    return round(comp - 1.0, 6)


def cash_drag_summary(
    equity_sleeve_return: float,
    avg_cash_weight: float,
    liquid_fund_return: float,
    benchmark_tri_return: float,
) -> Dict[str, float]:
    """Rule 3: Report cash drag openly alongside benchmark TRI comparison."""
    cw = max(0.0, min(1.0, float(avg_cash_weight)))
    total_return = (1.0 - cw) * float(equity_sleeve_return) + cw * float(liquid_fund_return)
    cash_drag = total_return - float(equity_sleeve_return)
    alpha_vs_tri = total_return - float(benchmark_tri_return)
    return {
        "avg_cash_weight": round(cw, 4),
        "equity_sleeve_return": round(equity_sleeve_return, 4),
        "liquid_fund_return": round(liquid_fund_return, 4),
        "total_portfolio_return": round(total_return, 4),
        "cash_drag": round(cash_drag, 4),
        "benchmark_tri_return": round(benchmark_tri_return, 4),
        "alpha_vs_tri": round(alpha_vs_tri, 4),
    }
