"""Portfolio sizing, tranche scheduling, holdings monitor & replacement logic (Gate 9).

Rule 3: Cash is the default. If zero stocks clear every gate, output is NO_BUY.
Rule 6: Execution mode stays PAPER_ONLY until all 6 Go/No-Go checklist items pass.
Zero price stop-losses: >=15% drop from cost or >=20% drop from peak triggers a
mandatory thesis re-check within 1 week.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from .performance import buy_transaction_cost, estimate_capital_gains_tax, sell_transaction_cost


def build_portfolio_plan(
    qualified_candidates: Sequence[Dict[str, Any]],
    current_holdings: Sequence[Dict[str, Any]],
    total_capital_inr: float,
    cash_available_inr: float,
    thresholds: Dict[str, Any],
    go_no_go_status: Dict[str, Any],
) -> Dict[str, Any]:
    """Generate position-sized buy tranches respecting 12% stock & 30% sector caps."""
    cfg = thresholds["gate9_portfolio_entry_exit"]
    max_positions = int(cfg["max_positions"])
    max_stock_w = float(cfg["max_position_weight"])
    max_sector_w = float(cfg["max_sector_weight"])
    tranches_min = int(cfg["tranches_min"])
    tranches_max = int(cfg["tranches_max"])
    min_tranche_gap_days = int(cfg["min_tranche_gap_days"])

    max_stock_inr = total_capital_inr * max_stock_w
    max_sector_inr = total_capital_inr * max_sector_w

    sector_exposure: Dict[str, float] = {}
    stock_exposure: Dict[str, float] = {}
    active_symbols = set()

    for h in current_holdings:
        sym = h["symbol"]
        cost = float(h.get("cost_basis_inr", 0.0))
        sec = str(h.get("sector") or "Default")
        if cost > 0:
            active_symbols.add(sym)
            stock_exposure[sym] = stock_exposure.get(sym, 0.0) + cost
            sector_exposure[sec] = sector_exposure.get(sec, 0.0) + cost

    if not qualified_candidates:
        return {
            "action": "NO_BUY_CASH_DEFAULT",
            "execution_mode": go_no_go_status["execution_mode"],
            "real_money_allowed": go_no_go_status["real_money_allowed"],
            "orders": [],
            "remaining_cash_inr": round(cash_available_inr, 2),
            "note": "Rule 3: No stock cleared all gates. Stay in cash / liquid fund.",
        }

    # Rank qualified candidates by highest Margin of Safety
    ranked = sorted(qualified_candidates, key=lambda x: (-float(x.get("mos_base", 0.0)), x["symbol"]))
    orders: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    cash_left = float(cash_available_inr)

    for c in ranked:
        sym = c["symbol"]
        sec = str(c.get("sector") or "Default")
        cmp = float(c["cmp"])

        if sym not in active_symbols and len(active_symbols) >= max_positions:
            skipped.append({"symbol": sym, "reason": f"Max portfolio positions ({max_positions}) reached"})
            continue

        stock_room = max(0.0, max_stock_inr - stock_exposure.get(sym, 0.0))
        sector_room = max(0.0, max_sector_inr - sector_exposure.get(sec, 0.0))
        target_alloc = min(stock_room, sector_room, cash_left)

        if target_alloc < cmp:
            skipped.append({
                "symbol": sym,
                "reason": f"Insufficient cap/cash room (₹{target_alloc:.2f} < 1 share ₹{cmp:.2f})",
            })
            continue

        total_shares = math.floor(target_alloc / cmp)
        # Split across 2-3 tranches spaced >= 1 week apart when total_shares >= 2
        if total_shares >= 3:
            num_tranches = tranches_max
        elif total_shares == 2:
            num_tranches = tranches_min
        else:
            num_tranches = 1

        tranche1_shares = max(1, math.floor(total_shares / num_tranches))
        tranche1_cost = round(tranche1_shares * cmp, 2)
        total_planned_cost = round(total_shares * cmp, 2)

        orders.append({
            "symbol": sym,
            "sector": sec,
            "cmp": cmp,
            "mos_base": c.get("mos_base"),
            "total_target_shares": total_shares,
            "total_target_cost_inr": total_planned_cost,
            "planned_tranches": num_tranches,
            "min_tranche_gap_days": min_tranche_gap_days,
            "tranche_1_shares": tranche1_shares,
            "tranche_1_cost_inr": tranche1_cost,
            "execution_mode": go_no_go_status["execution_mode"],
        })
        active_symbols.add(sym)
        stock_exposure[sym] = stock_exposure.get(sym, 0.0) + total_planned_cost
        sector_exposure[sec] = sector_exposure.get(sec, 0.0) + total_planned_cost
        cash_left -= total_planned_cost

    return {
        "action": "PAPER_BUY_PLAN" if not go_no_go_status["real_money_allowed"] else "BUY_PLAN",
        "execution_mode": go_no_go_status["execution_mode"],
        "real_money_allowed": go_no_go_status["real_money_allowed"],
        "orders": orders,
        "skipped": skipped,
        "remaining_cash_inr": round(max(0.0, cash_left), 2),
    }


def evaluate_holding_monitor(
    symbol: str,
    avg_cost: float,
    peak_price: float,
    cmp: float,
    base_fv: float,
    thesis_break_triggered: bool,
    thresholds: Dict[str, Any],
    governance_veto_triggered: bool = False,
) -> Dict[str, Any]:
    """Monitor open holdings with ZERO price stop-losses.

    Exit triggers: governance veto, pre-written thesis-break KPI, 100% FV (trim half),
    115% FV (full exit). Large drawdowns force a thesis re-check within 1 week.
    """
    cfg = thresholds["gate9_portfolio_entry_exit"]
    recheck_cost_dd = float(cfg["recheck_drop_from_cost_pct"])
    recheck_peak_dd = float(cfg["recheck_drop_from_peak_pct"])
    trim_ratio = float(cfg["trim_half_fv_ratio"])
    exit_ratio = float(cfg["full_exit_fv_ratio"])

    dd_from_cost_pct = ((avg_cost - cmp) / avg_cost) * 100.0 if avg_cost > 0 else 0.0
    dd_from_peak_pct = ((peak_price - cmp) / peak_price) * 100.0 if peak_price > 0 else 0.0
    fv_ratio = cmp / base_fv if base_fv > 0 else 0.0

    actions: List[str] = []
    reasons: List[str] = []

    if governance_veto_triggered:
        actions.append("EXIT_GOVERNANCE_VETO")
        reasons.append("Binding governance veto triggered")
    elif thesis_break_triggered:
        actions.append("EXIT_THESIS_BREAK")
        reasons.append("Pre-written quantitative thesis-break trigger fired")
    elif fv_ratio >= exit_ratio:
        actions.append("EXIT_OVERVALUED")
        reasons.append(f"CMP ₹{cmp:.2f} >= {exit_ratio*100:.0f}% of Base FV (₹{base_fv:.2f})")
    elif fv_ratio >= trim_ratio:
        actions.append("TRIM_HALF_FAIR_VALUE")
        reasons.append(f"CMP ₹{cmp:.2f} >= {trim_ratio*100:.0f}% of Base FV (₹{base_fv:.2f})")

    if dd_from_cost_pct >= recheck_cost_dd or dd_from_peak_pct >= recheck_peak_dd:
        actions.append("MANDATORY_THESIS_RECHECK_WITHIN_7D")
        reasons.append(
            f"Drawdown alert (NO automatic stop-loss): -{dd_from_cost_pct:.1f}% from cost, "
            f"-{dd_from_peak_pct:.1f}% from peak"
        )

    if not actions:
        actions.append("HOLD")

    return {
        "symbol": symbol,
        "actions": actions,
        "reasons": reasons,
        "metrics": {
            "avg_cost": round(avg_cost, 2),
            "peak_price": round(peak_price, 2),
            "cmp": round(cmp, 2),
            "base_fv": round(base_fv, 2),
            "fv_ratio": round(fv_ratio, 4),
            "dd_from_cost_pct": round(dd_from_cost_pct, 2),
            "dd_from_peak_pct": round(dd_from_peak_pct, 2),
        },
    }


def evaluate_replacement(
    incumbent_value_inr: float,
    incumbent_cost_inr: float,
    incumbent_holding_days: int,
    incumbent_mos: float,
    candidate_mos: float,
    costs_cfg: Dict[str, Any],
    thresholds: Dict[str, Any],
    ltcg_exemption_remaining_inr: Optional[float] = None,
) -> Dict[str, Any]:
    """Replacement requires >= +15pp MoS improvement NET of Indian costs & taxes."""
    min_gain_pp = float(thresholds["gate9_portfolio_entry_exit"]["replacement_min_mos_gain_pp"])
    sell_cost = sell_transaction_cost(incumbent_value_inr, costs_cfg)
    realized_gain = max(0.0, incumbent_value_inr - incumbent_cost_inr - sell_cost)
    tax_info = estimate_capital_gains_tax(
        realized_gain_inr=realized_gain,
        holding_days=incumbent_holding_days,
        costs_cfg=costs_cfg,
        ltcg_exemption_remaining_inr=ltcg_exemption_remaining_inr,
    )
    net_proceeds = max(0.0, incumbent_value_inr - sell_cost - tax_info["tax_inr"])
    buy_cost = buy_transaction_cost(net_proceeds, costs_cfg)
    total_friction_inr = sell_cost + tax_info["tax_inr"] + buy_cost
    friction_pct = (total_friction_inr / incumbent_value_inr) if incumbent_value_inr > 0 else 1.0

    gross_mos_gain_pp = (candidate_mos - incumbent_mos) * 100.0
    net_mos_gain_pp = gross_mos_gain_pp - (friction_pct * 100.0)
    should_replace = net_mos_gain_pp >= min_gain_pp

    return {
        "replace": should_replace,
        "gross_mos_gain_pp": round(gross_mos_gain_pp, 2),
        "friction_drag_pp": round(friction_pct * 100.0, 2),
        "net_mos_gain_pp": round(net_mos_gain_pp, 2),
        "threshold_pp": min_gain_pp,
        "sell_cost_inr": sell_cost,
        "buy_cost_inr": buy_cost,
        "tax_inr": tax_info["tax_inr"],
        "tax_type": tax_info["tax_type"],
    }
