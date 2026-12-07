"""Deterministic valuation engine (Gate 6) — Code computes every number.

Non-financials: 3-stage FCFF DCF (normalized/median margins, 20% growth haircut,
Ke floor 12%, terminal_g <= 5%) cross-checked against conservative P/E (lower of
both; flag >40% divergence) + Reverse DCF implied growth + +100 bps WACC shock.

Financials: Excess-return Fair P/B = (ROE - g) / (Ke - g) * BVPS + +100 bps Ke shock.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional, Sequence


@dataclass(frozen=True)
class ValuationResult:
    symbol: str
    method: str
    cmp: float
    bear_fv: float
    base_fv: float
    bull_fv: float
    dcf_fv: Optional[float]
    pe_fv: Optional[float]
    reverse_dcf_implied_growth: Optional[float]
    mos_base: float
    mos_wacc_shock: float
    pe_dcf_divergence: Optional[float]
    pe_dcf_divergence_flagged: bool
    bear_ratio_to_cmp: float
    wacc: float
    ke: float
    terminal_g: float
    passed_gate6: bool
    reasons: List[str]
    inputs: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def compute_cost_of_equity(
    gsec_10y: float,
    beta: float = 1.0,
    erp: float = 0.055,
    floor: float = 0.12,
) -> float:
    b = max(0.5, min(2.0, float(beta if beta is not None else 1.0)))
    raw = float(gsec_10y) + b * float(erp)
    return max(float(floor), raw)


def compute_wacc(
    ke: float,
    cost_of_debt: float,
    tax_rate: float,
    debt_cr: float,
    equity_mcap_cr: float,
) -> float:
    d = max(0.0, float(debt_cr))
    e = max(1e-6, float(equity_mcap_cr))
    total = d + e
    after_tax_kd = float(cost_of_debt) * (1.0 - float(tax_rate))
    return (e / total) * float(ke) + (d / total) * after_tax_kd


def fcff_dcf_per_share(
    base_revenue_cr: float,
    normalized_ebit_margin: float,
    tax_rate: float,
    reinvestment_rate: float,
    stage1_growth: float,
    terminal_growth: float,
    wacc: float,
    net_debt_cr: float,
    shares_cr: float,
    stage1_years: int = 5,
    stage2_years: int = 5,
) -> float:
    """3-stage FCFF DCF returning intrinsic equity value per share (INR)."""
    if shares_cr <= 0:
        raise ValueError("shares_cr must be positive")
    if wacc <= terminal_growth:
        raise ValueError(f"WACC ({wacc:.4f}) must exceed terminal_growth ({terminal_growth:.4f})")

    rev = float(base_revenue_cr)
    pv_fcff = 0.0
    year = 0

    # Stage 1: explicit high-growth phase
    for _ in range(stage1_years):
        year += 1
        rev *= (1.0 + stage1_growth)
        nopat = rev * normalized_ebit_margin * (1.0 - tax_rate)
        fcff = nopat * (1.0 - reinvestment_rate)
        pv_fcff += fcff / ((1.0 + wacc) ** year)

    # Stage 2: linear fade from stage1_growth down to terminal_growth
    for step in range(1, stage2_years + 1):
        year += 1
        frac = step / float(stage2_years)
        g_t = stage1_growth + (terminal_growth - stage1_growth) * frac
        rev *= (1.0 + g_t)
        nopat = rev * normalized_ebit_margin * (1.0 - tax_rate)
        # Reinvestment moderates smoothly toward steady-state reinvestment (g/ROIC proxy)
        fade_reinv = reinvestment_rate * (1.0 - 0.35 * frac)
        fcff = nopat * (1.0 - fade_reinv)
        pv_fcff += fcff / ((1.0 + wacc) ** year)

    # Stage 3: Gordon terminal value at end of Stage 2
    rev_term = rev * (1.0 + terminal_growth)
    nopat_term = rev_term * normalized_ebit_margin * (1.0 - tax_rate)
    fcff_term = nopat_term * (1.0 - reinvestment_rate * 0.65)
    tv = fcff_term / (wacc - terminal_growth)
    pv_tv = tv / ((1.0 + wacc) ** year)

    enterprise_value_cr = pv_fcff + pv_tv
    equity_value_cr = enterprise_value_cr - float(net_debt_cr)
    return max(0.0, equity_value_cr / float(shares_cr))


def reverse_dcf_implied_growth(
    cmp: float,
    base_revenue_cr: float,
    normalized_ebit_margin: float,
    tax_rate: float,
    reinvestment_rate: float,
    terminal_growth: float,
    wacc: float,
    net_debt_cr: float,
    shares_cr: float,
    stage1_years: int = 5,
    stage2_years: int = 5,
) -> Optional[float]:
    """Bisection solver for Stage-1 revenue/FCFF growth rate implied by CMP."""
    if cmp <= 0 or shares_cr <= 0 or wacc <= terminal_growth:
        return None
    low, high = -0.20, 0.50

    def val(g: float) -> float:
        return fcff_dcf_per_share(
            base_revenue_cr=base_revenue_cr,
            normalized_ebit_margin=normalized_ebit_margin,
            tax_rate=tax_rate,
            reinvestment_rate=reinvestment_rate,
            stage1_growth=g,
            terminal_growth=terminal_growth,
            wacc=wacc,
            net_debt_cr=net_debt_cr,
            shares_cr=shares_cr,
            stage1_years=stage1_years,
            stage2_years=stage2_years,
        )

    v_low, v_high = val(low), val(high)
    if cmp < v_low:
        return round(low, 4)
    if cmp > v_high:
        return round(high, 4)

    for _ in range(60):
        mid = (low + high) / 2.0
        if val(mid) < cmp:
            low = mid
        else:
            high = mid
        if abs(high - low) < 1e-5:
            break
    return round((low + high) / 2.0, 4)


def value_non_financial(
    symbol: str,
    cmp: float,
    revenue_cr: float,
    ebit_margins_5y: Sequence[float],
    pat_cr: float,
    shares_cr: float,
    total_debt_cr: float,
    cash_cr: float,
    hist_sales_cagr: float,
    gsec_10y: float,
    beta: float,
    conservative_pe: float,
    reinvestment_rate: float,
    thresholds: Dict[str, Any],
    terminal_growth_input: float = 0.05,
) -> ValuationResult:
    """Compute Gate 6 valuation for non-financial companies."""
    cfg = thresholds["gate6_valuation"]
    haircut = float(cfg["growth_haircut"])
    max_tg = float(cfg["max_terminal_growth"])
    ke_floor = float(cfg["min_cost_of_equity"])
    erp = float(cfg["equity_risk_premium"])
    shock_bps = float(cfg["wacc_shock_bps"]) / 10000.0
    min_mos = float(cfg["min_margin_of_safety"])
    div_flag_thresh = float(cfg["pe_dcf_divergence_flag"])
    s1_yrs = int(cfg["stage1_years"])
    s2_yrs = int(cfg["stage2_years"])
    tax_rate = float(cfg.get("default_tax_rate", 0.2517))
    kd = float(cfg.get("default_cost_of_debt", 0.085))

    norm_margin = float(statistics.median(ebit_margins_5y))
    terminal_g = min(float(terminal_growth_input), max_tg)
    # 20% haircut on historical growth; capped sensibly at 25% for base DCF
    stage1_g_base = min(0.25, max(0.0, float(hist_sales_cagr) * (1.0 - haircut)))
    reinv = max(0.05, min(0.85, float(reinvestment_rate)))

    ke = compute_cost_of_equity(gsec_10y=gsec_10y, beta=beta, erp=erp, floor=ke_floor)
    mcap_cr = float(cmp) * float(shares_cr)
    wacc = compute_wacc(ke=ke, cost_of_debt=kd, tax_rate=tax_rate, debt_cr=total_debt_cr, equity_mcap_cr=mcap_cr)
    # Enforce Ke/WACC discipline: WACC cannot fall below Ke - 150 bps for low-debt value screens
    wacc = max(wacc, min(ke, ke_floor - 0.015))
    net_debt_cr = float(total_debt_cr) - float(cash_cr)

    dcf_fv = fcff_dcf_per_share(
        base_revenue_cr=revenue_cr,
        normalized_ebit_margin=norm_margin,
        tax_rate=tax_rate,
        reinvestment_rate=reinv,
        stage1_growth=stage1_g_base,
        terminal_growth=terminal_g,
        wacc=wacc,
        net_debt_cr=net_debt_cr,
        shares_cr=shares_cr,
        stage1_years=s1_yrs,
        stage2_years=s2_yrs,
    )

    eps = float(pat_cr) / float(shares_cr)
    pe_fv = max(0.0, eps * float(conservative_pe))

    # Base FV = lower of DCF and conservative P/E
    base_fv = min(dcf_fv, pe_fv) if pe_fv > 0 else dcf_fv
    pe_dcf_div = None
    div_flagged = False
    if dcf_fv > 0 and pe_fv > 0:
        pe_dcf_div = abs(dcf_fv - pe_fv) / min(dcf_fv, pe_fv)
        div_flagged = pe_dcf_div > div_flag_thresh

    # WACC +100 bps shock test
    dcf_shock = fcff_dcf_per_share(
        base_revenue_cr=revenue_cr,
        normalized_ebit_margin=norm_margin,
        tax_rate=tax_rate,
        reinvestment_rate=reinv,
        stage1_growth=stage1_g_base,
        terminal_growth=terminal_g,
        wacc=wacc + shock_bps,
        net_debt_cr=net_debt_cr,
        shares_cr=shares_cr,
        stage1_years=s1_yrs,
        stage2_years=s2_yrs,
    )
    shock_base_fv = min(dcf_shock, pe_fv) if pe_fv > 0 else dcf_shock

    # Deterministic Bear & Bull scenarios (never LLM invented)
    bear_margin = max(0.01, norm_margin * 0.80)
    bear_g = max(0.0, stage1_g_base * 0.50)
    bear_tg = min(terminal_g, 0.035)
    bear_dcf = fcff_dcf_per_share(
        base_revenue_cr=revenue_cr,
        normalized_ebit_margin=bear_margin,
        tax_rate=tax_rate,
        reinvestment_rate=min(0.85, reinv * 1.15),
        stage1_growth=bear_g,
        terminal_growth=bear_tg,
        wacc=wacc + 0.015,
        net_debt_cr=net_debt_cr,
        shares_cr=shares_cr,
        stage1_years=s1_yrs,
        stage2_years=s2_yrs,
    )
    bear_pe = max(0.0, eps * float(conservative_pe) * 0.75)
    bear_fv = min(bear_dcf, bear_pe) if bear_pe > 0 else bear_dcf

    bull_margin = norm_margin * 1.10
    bull_g = min(0.30, stage1_g_base * 1.25)
    bull_fv = fcff_dcf_per_share(
        base_revenue_cr=revenue_cr,
        normalized_ebit_margin=bull_margin,
        tax_rate=tax_rate,
        reinvestment_rate=max(0.05, reinv * 0.90),
        stage1_growth=bull_g,
        terminal_growth=terminal_g,
        wacc=max(terminal_g + 0.02, wacc - 0.005),
        net_debt_cr=net_debt_cr,
        shares_cr=shares_cr,
        stage1_years=s1_yrs,
        stage2_years=s2_yrs,
    )

    rev_g = reverse_dcf_implied_growth(
        cmp=cmp,
        base_revenue_cr=revenue_cr,
        normalized_ebit_margin=norm_margin,
        tax_rate=tax_rate,
        reinvestment_rate=reinv,
        terminal_growth=terminal_g,
        wacc=wacc,
        net_debt_cr=net_debt_cr,
        shares_cr=shares_cr,
        stage1_years=s1_yrs,
        stage2_years=s2_yrs,
    )

    mos_base = (base_fv - cmp) / base_fv if base_fv > 0 else -1.0
    mos_shock = (shock_base_fv - cmp) / shock_base_fv if shock_base_fv > 0 else -1.0
    bear_ratio = bear_fv / cmp if cmp > 0 else 0.0

    reasons: List[str] = []
    if mos_base < min_mos:
        reasons.append(f"MoS {mos_base*100:.1f}% < {min_mos*100:.0f}% threshold")
    if mos_shock <= 0.0:
        reasons.append(f"MoS under +100 bps WACC shock is {mos_shock*100:.1f}% (<= 0%)")
    if div_flagged:
        reasons.append(f"FLAG_VALUATION_DIVERGENCE: DCF vs P/E gap {pe_dcf_div*100:.1f}% > {div_flag_thresh*100:.0f}%")

    passed = (mos_base >= min_mos) and (mos_shock > 0.0)
    return ValuationResult(
        symbol=symbol,
        method="FCFF_3STAGE_DCF_AND_PE",
        cmp=round(cmp, 2),
        bear_fv=round(bear_fv, 2),
        base_fv=round(base_fv, 2),
        bull_fv=round(bull_fv, 2),
        dcf_fv=round(dcf_fv, 2),
        pe_fv=round(pe_fv, 2),
        reverse_dcf_implied_growth=rev_g,
        mos_base=round(mos_base, 4),
        mos_wacc_shock=round(mos_shock, 4),
        pe_dcf_divergence=round(pe_dcf_div, 4) if pe_dcf_div is not None else None,
        pe_dcf_divergence_flagged=div_flagged,
        bear_ratio_to_cmp=round(bear_ratio, 4),
        wacc=round(wacc, 4),
        ke=round(ke, 4),
        terminal_g=round(terminal_g, 4),
        passed_gate6=passed,
        reasons=reasons,
        inputs={
            "revenue_cr": revenue_cr,
            "norm_ebit_margin": round(norm_margin, 4),
            "stage1_g_base": round(stage1_g_base, 4),
            "reinvestment_rate": round(reinv, 4),
            "conservative_pe": conservative_pe,
            "net_debt_cr": round(net_debt_cr, 2),
            "shares_cr": shares_cr,
        },
    )


def value_financial(
    symbol: str,
    cmp: float,
    bvps: float,
    roe_5y_median: float,
    gsec_10y: float,
    beta: float,
    thresholds: Dict[str, Any],
    sustainable_growth_input: float = 0.05,
) -> ValuationResult:
    """Excess-return P/B model for banks & NBFCs: Fair P/B = (ROE - g) / (Ke - g)."""
    cfg = thresholds["gate6_valuation"]
    max_tg = float(cfg["max_terminal_growth"])
    ke_floor = float(cfg["min_cost_of_equity"])
    erp = float(cfg["equity_risk_premium"])
    shock_bps = float(cfg["wacc_shock_bps"]) / 10000.0
    min_mos = float(cfg["min_margin_of_safety"])

    ke = compute_cost_of_equity(gsec_10y=gsec_10y, beta=beta, erp=erp, floor=ke_floor)
    g = min(float(sustainable_growth_input), max_tg)
    roe = float(roe_5y_median)
    if ke <= g:
        raise ValueError("Ke must exceed sustainable growth g")

    fair_pb_base = max(0.0, (roe - g) / (ke - g))
    base_fv = fair_pb_base * float(bvps)

    fair_pb_shock = max(0.0, (roe - g) / ((ke + shock_bps) - g))
    shock_fv = fair_pb_shock * float(bvps)

    # Bear: ROE compressed by 300 bps, Ke +150 bps, g reduced to 3%
    bear_roe = max(0.04, roe - 0.03)
    bear_g = min(g, 0.03)
    bear_pb = max(0.0, (bear_roe - bear_g) / ((ke + 0.015) - bear_g))
    bear_fv = bear_pb * float(bvps)

    # Bull: ROE +150 bps, Ke -50 bps (still respecting floor-ish spread > g)
    bull_ke = max(g + 0.03, ke - 0.005)
    bull_pb = max(0.0, (roe + 0.015 - g) / (bull_ke - g))
    bull_fv = bull_pb * float(bvps)

    mos_base = (base_fv - cmp) / base_fv if base_fv > 0 else -1.0
    mos_shock = (shock_fv - cmp) / shock_fv if shock_fv > 0 else -1.0
    bear_ratio = bear_fv / cmp if cmp > 0 else 0.0

    # Implied ROE priced into CMP at base Ke & g: CMP/BVPS = (ROE_imp - g)/(Ke - g)
    implied_roe = None
    if bvps > 0:
        pb_now = cmp / bvps
        implied_roe = round(pb_now * (ke - g) + g, 4)

    reasons: List[str] = []
    if mos_base < min_mos:
        reasons.append(f"MoS {mos_base*100:.1f}% < {min_mos*100:.0f}% threshold")
    if mos_shock <= 0.0:
        reasons.append(f"MoS under +100 bps Ke shock is {mos_shock*100:.1f}% (<= 0%)")

    passed = (mos_base >= min_mos) and (mos_shock > 0.0)
    return ValuationResult(
        symbol=symbol,
        method="FINANCIAL_EXCESS_RETURN_PB",
        cmp=round(cmp, 2),
        bear_fv=round(bear_fv, 2),
        base_fv=round(base_fv, 2),
        bull_fv=round(bull_fv, 2),
        dcf_fv=None,
        pe_fv=None,
        reverse_dcf_implied_growth=implied_roe,
        mos_base=round(mos_base, 4),
        mos_wacc_shock=round(mos_shock, 4),
        pe_dcf_divergence=None,
        pe_dcf_divergence_flagged=False,
        bear_ratio_to_cmp=round(bear_ratio, 4),
        wacc=round(ke, 4),
        ke=round(ke, 4),
        terminal_g=round(g, 4),
        passed_gate6=passed,
        reasons=reasons,
        inputs={
            "bvps": bvps,
            "roe_5y_median": roe,
            "fair_pb_base": round(fair_pb_base, 3),
            "implied_roe_at_cmp": implied_roe,
        },
    )
