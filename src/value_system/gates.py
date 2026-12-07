"""Gates 0 through 9 deterministic decision engine.

Non-Negotiable Rules Enforced Here:
- Gate 0 (Freshness), Gate 2b (Pledge > 10%), Gate 4 (Governance), and Gate 7
  (Bear Case) are BINDING VETOES. Once triggered, no later step can override them.
- Missing required data blocks or pauses (`BLOCKED_STALE`, `HOLD_PENDING_VERIFICATION`,
  `WATCHLIST_INCOMPLETE`) rather than silently passing.
- Cash is the default: zero qualifying stocks -> NO_BUY.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence

from .provenance import calendar_days_stale, trading_days_stale
from .valuation import ValuationResult


@dataclass
class GateOutcome:
    gate: str
    status: str  # PASS, FAIL, VETO, BLOCKED_STALE, HOLD_PENDING_VERIFICATION, WATCHLIST_INCOMPLETE, NOT_SIZEABLE, FLAG_ONLY
    binding_veto: bool = False
    flags: List[str] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Gate 0: Freshness Gate (Binding Veto)
# ---------------------------------------------------------------------------
def evaluate_gate0_freshness(
    price_dates_by_symbol: Dict[str, Optional[str]],
    tri_as_of_date: Optional[str],
    macro_as_of_date: Optional[str],
    thresholds: Dict[str, Any],
    holidays: Sequence[str] = (),
    reference_dt_utc: Optional[datetime] = None,
    reference_date: Optional[date] = None,
    reference_trading_day: Optional[date] = None,
    latest_quarterly_date: Optional[str] = None,
) -> GateOutcome:
    cfg = thresholds["freshness"]
    max_price_td = int(cfg["max_price_trading_days"])
    min_fresh_ratio = float(cfg["min_universe_fresh_ratio"])
    max_tri_td = int(cfg.get("max_tri_trading_days", cfg.get("max_tri_calendar_days", 2)))
    max_macro_cd = int(cfg["max_macro_calendar_days"])
    max_q_cd = int(cfg.get("max_quarterly_calendar_days", 110))

    reasons: List[str] = []
    if not price_dates_by_symbol:
        return GateOutcome(
            gate="GATE_0_FRESHNESS",
            status="BLOCKED_STALE",
            binding_veto=True,
            reasons=["Empty universe: cannot evaluate freshness"],
            metrics={"universe_size": 0, "fresh_ratio": 0.0},
        )

    stale_symbols: Dict[str, Any] = {}
    fresh_count = 0
    for sym, bar_date in price_dates_by_symbol.items():
        if not bar_date:
            stale_symbols[sym] = "MISSING"
            continue
        td_age = trading_days_stale(
            bar_date,
            reference_dt_utc=reference_dt_utc,
            holidays=holidays,
            reference_trading_day=reference_trading_day,
        )
        if td_age <= max_price_td:
            fresh_count += 1
        else:
            stale_symbols[sym] = f"STALE_{td_age}TD"

    total = len(price_dates_by_symbol)
    fresh_ratio = fresh_count / float(total)
    if fresh_ratio < min_fresh_ratio:
        reasons.append(
            f"Universe price freshness {fresh_ratio*100:.1f}% < {min_fresh_ratio*100:.0f}% "
            f"(stale/missing: {len(stale_symbols)}/{total})"
        )

    tri_age = None
    if not tri_as_of_date:
        reasons.append("Benchmark TRI date missing")
    else:
        tri_age = trading_days_stale(
            tri_as_of_date,
            reference_dt_utc=reference_dt_utc,
            holidays=holidays,
            reference_trading_day=reference_trading_day,
        )
        if tri_age > max_tri_td:
            reasons.append(f"Benchmark TRI stale: {tri_age}TD > {max_tri_td}TD")

    macro_age = None
    if not macro_as_of_date:
        reasons.append("Macro config as_of_date missing")
    else:
        macro_age = calendar_days_stale(macro_as_of_date, reference_date=reference_date)
        if macro_age > max_macro_cd:
            reasons.append(f"Macro inputs stale: {macro_age}d > {max_macro_cd}d")

    q_age = None
    if latest_quarterly_date is not None:
        q_age = calendar_days_stale(latest_quarterly_date, reference_date=reference_date)
        if q_age > max_q_cd:
            reasons.append(f"Quarterly results stale: {q_age}d > {max_q_cd}d")

    blocked = len(reasons) > 0
    return GateOutcome(
        gate="GATE_0_FRESHNESS",
        status="BLOCKED_STALE" if blocked else "PASS",
        binding_veto=blocked,
        reasons=reasons,
        metrics={
            "universe_size": total,
            "fresh_count": fresh_count,
            "fresh_ratio": round(fresh_ratio, 4),
            "stale_symbols": stale_symbols,
            "tri_age_trading_days": tri_age,
            "macro_age_days": macro_age,
            "quarterly_age_days": q_age,
        },
    )


# ---------------------------------------------------------------------------
# Gate 1: Liquidity & Position Sizeability
# ---------------------------------------------------------------------------
def evaluate_gate1_liquidity_size(
    cmp: Optional[float],
    adtv_20d_cr: Optional[float],
    thresholds: Dict[str, Any],
) -> GateOutcome:
    cfg = thresholds["gate1_liquidity_size"]
    min_adtv = float(cfg["min_adtv_20d_cr"])
    max_price = float(cfg["max_share_price_inr"])

    if cmp is None or adtv_20d_cr is None:
        return GateOutcome(
            gate="GATE_1_LIQUIDITY_SIZE",
            status="FAIL",
            reasons=["Missing CMP or 20D ADTV"],
        )

    reasons: List[str] = []
    if adtv_20d_cr < min_adtv:
        reasons.append(f"20D ADTV ₹{adtv_20d_cr:.2f} Cr < ₹{min_adtv:.2f} Cr")
        return GateOutcome(
            gate="GATE_1_LIQUIDITY_SIZE",
            status="FAIL",
            reasons=reasons,
            metrics={"cmp": cmp, "adtv_20d_cr": adtv_20d_cr},
        )

    if cmp > max_price:
        reasons.append(
            f"Share price ₹{cmp:.2f} exceeds 12% cap (₹{max_price:.0f}) at ₹{cfg['capital_inr']} capital"
        )
        return GateOutcome(
            gate="GATE_1_LIQUIDITY_SIZE",
            status="NOT_SIZEABLE",
            reasons=reasons,
            metrics={"cmp": cmp, "adtv_20d_cr": adtv_20d_cr, "max_share_price_inr": max_price},
        )

    return GateOutcome(
        gate="GATE_1_LIQUIDITY_SIZE",
        status="PASS",
        metrics={"cmp": cmp, "adtv_20d_cr": adtv_20d_cr},
    )


# ---------------------------------------------------------------------------
# Gate 2 & 2b: Quantitative Quality Screen + Promoter Pledge Gate
# ---------------------------------------------------------------------------
def evaluate_gate2_quant_screen(
    is_financial: bool,
    metrics: Dict[str, Optional[float]],
    thresholds: Dict[str, Any],
    require_stage_b: bool = True,
) -> GateOutcome:
    reasons: List[str] = []
    flags: List[str] = []

    if is_financial:
        cfg = thresholds["gate2_financial"]
        roe = metrics.get("roe_5y_median_pct")
        gnpa = metrics.get("gnpa_pct")
        nnpa = metrics.get("nnpa_pct")
        if roe is None:
            return GateOutcome("GATE_2_QUANT_SCREEN", "HOLD_PENDING_VERIFICATION", reasons=["Missing 5Y median ROE"])
        if roe < float(cfg["min_roe_5y_median_pct"]):
            reasons.append(f"5Y median ROE {roe:.2f}% < {cfg['min_roe_5y_median_pct']}%")
        if require_stage_b:
            if gnpa is None or nnpa is None:
                return GateOutcome(
                    "GATE_2_QUANT_SCREEN",
                    "HOLD_PENDING_VERIFICATION",
                    reasons=["Missing Stage B GNPA/NNPA for financial institution"],
                )
            if gnpa >= float(cfg["max_gnpa_pct"]):
                reasons.append(f"GNPA {gnpa:.2f}% >= {cfg['max_gnpa_pct']}%")
            if nnpa >= float(cfg["max_nnpa_pct"]):
                reasons.append(f"NNPA {nnpa:.2f}% >= {cfg['max_nnpa_pct']}%")
        else:
            if gnpa is None or nnpa is None:
                flags.append("STAGE_A_ONLY_NEEDS_GNPA_NNPA")
    else:
        cfg = thresholds["gate2_non_financial"]
        roce = metrics.get("roce_5y_median_pct")
        de = metrics.get("debt_to_equity_x")
        sales_cagr = metrics.get("sales_cagr_5y_pct")
        ocf_pat = metrics.get("ocf_to_pat_5y")

        missing_core = [k for k, v in [("roce_5y_median_pct", roce), ("debt_to_equity_x", de), ("sales_cagr_5y_pct", sales_cagr)] if v is None]
        if missing_core:
            return GateOutcome(
                "GATE_2_QUANT_SCREEN",
                "HOLD_PENDING_VERIFICATION",
                reasons=[f"Missing Stage A/B quant metrics: {', '.join(missing_core)}"],
            )
        if roce < float(cfg["min_roce_5y_median_pct"]):
            reasons.append(f"5Y median ROCE {roce:.2f}% < {cfg['min_roce_5y_median_pct']}%")
        if de > float(cfg["max_debt_to_equity"]):
            reasons.append(f"D/E {de:.2f}x > {cfg['max_debt_to_equity']}x")
        if sales_cagr < float(cfg["min_sales_cagr_5y_pct"]):
            reasons.append(f"5Y Sales CAGR {sales_cagr:.2f}% < {cfg['min_sales_cagr_5y_pct']}%")

        if require_stage_b:
            if ocf_pat is None:
                return GateOutcome(
                    "GATE_2_QUANT_SCREEN",
                    "HOLD_PENDING_VERIFICATION",
                    reasons=["Missing Stage B 5Y OCF/PAT ratio"],
                )
            if ocf_pat < float(cfg["min_ocf_to_pat_5y"]):
                reasons.append(f"5Y OCF/PAT {ocf_pat:.2f} < {cfg['min_ocf_to_pat_5y']}")
        elif ocf_pat is None:
            flags.append("STAGE_A_ONLY_NEEDS_OCF_PAT")

    return GateOutcome(
        gate="GATE_2_QUANT_SCREEN",
        status="FAIL" if reasons else "PASS",
        flags=flags,
        reasons=reasons,
        metrics=dict(metrics),
    )


def evaluate_gate2b_pledge(
    promoter_pledge_pct: Optional[float],
    thresholds: Dict[str, Any],
) -> GateOutcome:
    cfg = thresholds["gate2b_pledge"]
    if promoter_pledge_pct is None:
        return GateOutcome(
            gate="GATE_2B_PLEDGE",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Promoter pledge % unknown — verify on NSE/BSE shareholding filing"],
        )
    p = float(promoter_pledge_pct)
    if p > float(cfg["veto_above_pct"]):
        return GateOutcome(
            gate="GATE_2B_PLEDGE",
            status="VETO",
            binding_veto=True,
            reasons=[f"VETO_PLEDGE: Promoter pledge {p:.2f}% > {cfg['veto_above_pct']}%"],
            metrics={"promoter_pledge_pct": p},
        )
    if p > float(cfg["pass_max_pct"]):
        return GateOutcome(
            gate="GATE_2B_PLEDGE",
            status="PASS",
            flags=["FLAG_PLEDGE_5_TO_10_PCT"],
            reasons=[f"Promoter pledge {p:.2f}% in 5-10% caution band"],
            metrics={"promoter_pledge_pct": p},
        )
    return GateOutcome(
        gate="GATE_2B_PLEDGE",
        status="PASS",
        metrics={"promoter_pledge_pct": p},
    )


# ---------------------------------------------------------------------------
# Gate 3: Stage A Shortlist Ranking (Top 10-15)
# ---------------------------------------------------------------------------
def rank_gate3_shortlist(
    candidates: Sequence[Dict[str, Any]],
    gsec_10y_pct: float,
    sector_scores: Dict[str, float],
    thresholds: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Rank passing Stage A stocks on a normalized 0-5 composite (50% quality, 35% EY-GSec, 15% sector).

    Quality (ROCE/ROE) is capped at 40% and EY-GSec spread is capped to [-5%, +8%] so
    distressed accounting anomalies or cyclical refiner spikes cannot crowd out compounders.
    """
    max_n = int(thresholds["gate3_shortlist"]["shortlist_max"])
    scored: List[Dict[str, Any]] = []
    for c in candidates:
        raw_q = (
            c.get("roe_5y_median_pct")
            if c.get("is_financial")
            else (c.get("roce_5y_median_pct") if c.get("roce_5y_median_pct") is not None else c.get("roe_5y_median_pct"))
        )
        q_metric = float(raw_q if raw_q is not None else 0.0)
        raw_ey = c.get("earnings_yield_pct")
        ey = float(raw_ey if raw_ey is not None else 0.0)
        ey_spread = ey - float(gsec_10y_pct)
        sec = str(c.get("sector") or "Default")
        sec_score = float(sector_scores.get(sec, sector_scores.get("Default", 3.0)))

        # Normalized 0.0-5.0 components with anti-distortion caps
        q_norm = min(max(q_metric, 0.0), 40.0) / 8.0
        ey_capped = min(max(ey_spread, -5.0), 8.0)
        ey_norm = (ey_capped + 5.0) * (5.0 / 13.0)
        composite = round(0.50 * q_norm + 0.35 * ey_norm + 0.15 * sec_score, 4)

        item = dict(c)
        item["ey_minus_gsec_pct"] = round(ey_spread, 2)
        item["sector_score"] = sec_score
        item["gate3_rank_score"] = composite
        scored.append(item)

    scored.sort(key=lambda x: (-x["gate3_rank_score"], x["symbol"]))
    for idx, item in enumerate(scored, start=1):
        item["gate3_rank"] = idx
        item["shortlisted"] = idx <= max_n
    return scored


# ---------------------------------------------------------------------------
# Gate 4: Governance Red Flags (Binding Veto)
# ---------------------------------------------------------------------------
def evaluate_gate4_governance(
    gov_judgment: Optional[Dict[str, Any]],
    thresholds: Dict[str, Any],
) -> GateOutcome:
    if not gov_judgment:
        return GateOutcome(
            gate="GATE_4_GOVERNANCE",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Missing Annual Report / RPT governance judgment"],
        )

    if gov_judgment.get("verification_status") == "FAILED":
        return GateOutcome(
            gate="GATE_4_GOVERNANCE",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["LLM quote verification FAILED (>20% unmatched quotes); re-run required"],
        )

    cfg = thresholds["gate4_governance"]
    min_score = float(cfg["min_score"])
    reasons: List[str] = []
    flags: List[str] = []

    if gov_judgment.get("verification_status") == "REVIEW":
        flags.append("FLAG_DUAL_RUN_SCORE_SPREAD_REVIEW")

    audit_opinion = str(gov_judgment.get("audit_opinion") or "UNKNOWN").upper()
    if audit_opinion in ("QUALIFIED", "ADVERSE", "DISCLAIMER"):
        reasons.append(f"VETO_GOVERNANCE: Audit opinion is {audit_opinion}")
    elif audit_opinion == "UNKNOWN":
        return GateOutcome(
            gate="GATE_4_GOVERNANCE",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Audit opinion missing from Annual Report extraction"],
        )

    if bool(gov_judgment.get("unscheduled_auditor_resignation_3y")):
        reasons.append("VETO_GOVERNANCE: Unscheduled auditor resignation in past 3 years")
    if bool(gov_judgment.get("sebi_fraud_or_debarment")):
        reasons.append("VETO_GOVERNANCE: SEBI fraud or debarment order found")

    score = gov_judgment.get("governance_score")
    if score is None:
        return GateOutcome(
            gate="GATE_4_GOVERNANCE",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Missing governance_score"],
        )
    if float(score) < min_score:
        reasons.append(f"VETO_GOVERNANCE: governance_score {float(score):.2f} < {min_score}")

    if reasons:
        return GateOutcome(
            gate="GATE_4_GOVERNANCE",
            status="VETO",
            binding_veto=True,
            flags=flags,
            reasons=reasons,
            metrics={"governance_score": float(score), "audit_opinion": audit_opinion},
        )
    return GateOutcome(
        gate="GATE_4_GOVERNANCE",
        status="PASS",
        flags=flags,
        metrics={"governance_score": float(score), "audit_opinion": audit_opinion},
    )


# ---------------------------------------------------------------------------
# Gate 5: Business Quality & Concall Credibility
# ---------------------------------------------------------------------------
def evaluate_gate5_business_quality(
    moat_judgment: Optional[Dict[str, Any]],
    concall_judgment: Optional[Dict[str, Any]],
    thresholds: Dict[str, Any],
) -> GateOutcome:
    cfg = thresholds["gate5_business_quality"]
    min_moat = float(cfg["min_moat_score"])
    min_cred = float(cfg["min_concall_credibility"])
    min_q = int(cfg["min_concall_quarters"])

    if not moat_judgment or not concall_judgment:
        return GateOutcome(
            gate="GATE_5_BUSINESS_QUALITY",
            status="WATCHLIST_INCOMPLETE",
            reasons=["Missing moat or concall credibility LLM judgment"],
        )
    if moat_judgment.get("verification_status") == "FAILED" or concall_judgment.get("verification_status") == "FAILED":
        return GateOutcome(
            gate="GATE_5_BUSINESS_QUALITY",
            status="WATCHLIST_INCOMPLETE",
            reasons=["Quote verification FAILED on moat or concall judgment"],
        )

    quarters = int(concall_judgment.get("quarters_analyzed") or 0)
    if quarters < min_q:
        return GateOutcome(
            gate="GATE_5_BUSINESS_QUALITY",
            status="WATCHLIST_INCOMPLETE",
            reasons=[f"Only {quarters} concall quarters analyzed (< {min_q} required)"],
            metrics={"quarters_analyzed": quarters},
        )

    moat_score = float(moat_judgment.get("moat_score") or 0.0)
    cred_score = float(concall_judgment.get("concall_credibility_score") or 0.0)
    reasons: List[str] = []
    flags: List[str] = []
    if moat_judgment.get("verification_status") == "REVIEW" or concall_judgment.get("verification_status") == "REVIEW":
        flags.append("FLAG_DUAL_RUN_SCORE_SPREAD_REVIEW")
    if moat_score < min_moat:
        reasons.append(f"moat_score {moat_score:.2f} < {min_moat}")
    if cred_score < min_cred:
        reasons.append(f"concall_credibility {cred_score:.2f} < {min_cred}")

    return GateOutcome(
        gate="GATE_5_BUSINESS_QUALITY",
        status="FAIL" if reasons else "PASS",
        flags=flags,
        reasons=reasons,
        metrics={"moat_score": moat_score, "concall_credibility_score": cred_score, "quarters_analyzed": quarters},
    )


# ---------------------------------------------------------------------------
# Gate 6: Valuation Gate Wrapper
# ---------------------------------------------------------------------------
def evaluate_gate6_valuation(val_result: Optional[ValuationResult]) -> GateOutcome:
    if val_result is None:
        return GateOutcome(
            gate="GATE_6_VALUATION",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Stage B audited valuation inputs missing"],
        )
    flags = ["FLAG_PE_DCF_DIVERGENCE"] if val_result.pe_dcf_divergence_flagged else []
    return GateOutcome(
        gate="GATE_6_VALUATION",
        status="PASS" if val_result.passed_gate6 else "FAIL",
        flags=flags,
        reasons=list(val_result.reasons),
        metrics={
            "base_fv": val_result.base_fv,
            "bear_fv": val_result.bear_fv,
            "bull_fv": val_result.bull_fv,
            "mos_base": val_result.mos_base,
            "mos_wacc_shock": val_result.mos_wacc_shock,
            "reverse_dcf_implied_growth": val_result.reverse_dcf_implied_growth,
        },
    )


# ---------------------------------------------------------------------------
# Gate 7: Bear Case Gate (Binding Veto)
# ---------------------------------------------------------------------------
def evaluate_gate7_bear_veto(
    val_result: Optional[ValuationResult],
    bear_judgment: Optional[Dict[str, Any]],
    thresholds: Dict[str, Any],
) -> GateOutcome:
    if val_result is None or not bear_judgment:
        return GateOutcome(
            gate="GATE_7_BEAR_VETO",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Missing valuation or bear-case judgment"],
        )
    if bear_judgment.get("verification_status") == "FAILED":
        return GateOutcome(
            gate="GATE_7_BEAR_VETO",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Quote verification FAILED on bear-case judgment"],
        )

    cfg = thresholds["gate7_bear_veto"]
    min_ratio = float(cfg["min_bear_fv_to_cmp"])
    veto_sev = str(cfg["veto_severity"]).upper()
    min_triggers = int(cfg["min_exit_triggers"])

    reasons: List[str] = []
    if val_result.bear_ratio_to_cmp < min_ratio:
        reasons.append(
            f"VETO_BEAR_CASE: Bear_FV/CMP = {val_result.bear_ratio_to_cmp:.2f} < {min_ratio:.2f}"
        )
    severity = str(bear_judgment.get("severity") or "UNKNOWN").upper()
    if severity == veto_sev:
        reasons.append(f"VETO_BEAR_CASE: Bear severity is {severity}")

    triggers = bear_judgment.get("quantitative_exit_triggers") or []
    valid_triggers = [t for t in triggers if str(t).strip()]
    if len(valid_triggers) < min_triggers:
        reasons.append(
            f"VETO_BEAR_CASE: Only {len(valid_triggers)} quantitative exit triggers (< {min_triggers} required)"
        )

    if reasons:
        return GateOutcome(
            gate="GATE_7_BEAR_VETO",
            status="VETO",
            binding_veto=True,
            reasons=reasons,
            metrics={
                "bear_ratio_to_cmp": val_result.bear_ratio_to_cmp,
                "severity": severity,
                "exit_trigger_count": len(valid_triggers),
            },
        )
    return GateOutcome(
        gate="GATE_7_BEAR_VETO",
        status="PASS",
        metrics={
            "bear_ratio_to_cmp": val_result.bear_ratio_to_cmp,
            "severity": severity,
            "exit_trigger_count": len(valid_triggers),
        },
    )


# ---------------------------------------------------------------------------
# Gate 8: Expert / Consensus Cross-Check (Human Flag Only — NEVER flips pass/fail)
# ---------------------------------------------------------------------------
def evaluate_gate8_expert_crosscheck(
    base_fv: Optional[float],
    broker_consensus_target: Optional[float],
    thresholds: Dict[str, Any],
) -> GateOutcome:
    if base_fv is None or broker_consensus_target is None or broker_consensus_target <= 0:
        return GateOutcome(
            gate="GATE_8_EXPERT_CROSSCHECK",
            status="PASS",
            flags=["INFO_NO_CONSENSUS_TARGET"],
            metrics={"base_fv": base_fv, "broker_consensus_target": broker_consensus_target},
        )
    gap = abs(base_fv - broker_consensus_target) / broker_consensus_target
    limit = float(thresholds["gate8_expert_crosscheck"]["consensus_gap_flag"])
    flags = ["FLAG_HUMAN_REVIEW_CONSENSUS_GAP"] if gap > limit else []
    reasons = [f"Base FV differs from broker consensus by {gap*100:.1f}% (> {limit*100:.0f}%) — human review only"] if flags else []
    return GateOutcome(
        gate="GATE_8_EXPERT_CROSSCHECK",
        status="PASS",  # Never flips pass/fail!
        flags=flags,
        reasons=reasons,
        metrics={"base_fv": base_fv, "broker_consensus_target": broker_consensus_target, "gap_ratio": round(gap, 4)},
    )


# ---------------------------------------------------------------------------
# Gate 9: Entry Timing Check (Price <= 75% FV AND Not in Free Fall)
# ---------------------------------------------------------------------------
def evaluate_gate9_entry_signal(
    cmp: float,
    base_fv: float,
    sma20: Optional[float],
    rsi14: Optional[float],
    ret_20d_pct: Optional[float],
    low_52w: Optional[float],
    thresholds: Dict[str, Any],
) -> GateOutcome:
    cfg = thresholds["gate9_portfolio_entry_exit"]
    max_fv_ratio = float(cfg["entry_max_fv_ratio"])
    min_rsi = float(cfg["entry_min_rsi14"])
    min_ret20 = float(cfg["entry_min_20d_return_pct"])
    min_low_mult = float(cfg["entry_min_52w_low_multiple"])

    reasons: List[str] = []
    if base_fv <= 0 or cmp > max_fv_ratio * base_fv:
        reasons.append(f"CMP ₹{cmp:.2f} > {max_fv_ratio*100:.0f}% of Base FV (₹{max_fv_ratio*base_fv:.2f})")

    if sma20 is None or rsi14 is None or ret_20d_pct is None or low_52w is None:
        return GateOutcome(
            gate="GATE_9_ENTRY",
            status="HOLD_PENDING_VERIFICATION",
            reasons=["Missing technicals required for free-fall entry filter"],
        )

    stabilized = (cmp > sma20) or (rsi14 >= min_rsi)
    if not stabilized:
        reasons.append(f"Free-fall block: CMP <= SMA20 ({sma20:.2f}) AND RSI14 ({rsi14:.1f}) < {min_rsi}")
    if ret_20d_pct <= min_ret20:
        reasons.append(f"Free-fall block: 20D return {ret_20d_pct:.2f}% <= {min_ret20}%")
    if cmp < min_low_mult * low_52w:
        reasons.append(f"Free-fall block: CMP ₹{cmp:.2f} < {min_low_mult:.2f}x 52W low (₹{min_low_mult*low_52w:.2f})")

    return GateOutcome(
        gate="GATE_9_ENTRY",
        status="PASS" if not reasons else "FAIL",
        reasons=reasons,
        metrics={
            "cmp": cmp,
            "max_buy_price": round(max_fv_ratio * base_fv, 2),
            "sma20": sma20,
            "rsi14": rsi14,
            "ret_20d_pct": ret_20d_pct,
            "low_52w": low_52w,
        },
    )


# ---------------------------------------------------------------------------
# Master Strict-Order Stock Pipeline (Gates 0 -> 9)
# ---------------------------------------------------------------------------
def evaluate_stock_full_gates(
    symbol: str,
    is_financial: bool,
    gate0_outcome: GateOutcome,
    technicals: Dict[str, Optional[float]],
    quant_metrics: Dict[str, Optional[float]],
    promoter_pledge_pct: Optional[float],
    gov_judgment: Optional[Dict[str, Any]],
    moat_judgment: Optional[Dict[str, Any]],
    concall_judgment: Optional[Dict[str, Any]],
    valuation: Optional[ValuationResult],
    bear_judgment: Optional[Dict[str, Any]],
    broker_consensus_target: Optional[float],
    thresholds: Dict[str, Any],
    require_stage_b: bool = True,
) -> Dict[str, Any]:
    """Run Gates 0->9 in strict order. Binding vetoes immediately terminate evaluation."""
    results: List[GateOutcome] = [gate0_outcome]
    all_flags: List[str] = list(gate0_outcome.flags)

    def _finish(final_status: str, failed_gate: Optional[str], veto_reason: Optional[str]) -> Dict[str, Any]:
        return {
            "symbol": symbol,
            "final_status": final_status,
            "failed_gate": failed_gate,
            "veto_reason": veto_reason,
            "flags": all_flags,
            "gates": [g.to_dict() for g in results],
        }

    if gate0_outcome.status != "PASS":
        return _finish("BLOCKED_STALE", gate0_outcome.gate, "; ".join(gate0_outcome.reasons))

    g1 = evaluate_gate1_liquidity_size(technicals.get("close"), technicals.get("avg_traded_value_20d_cr"), thresholds)
    results.append(g1)
    all_flags.extend(g1.flags)
    if g1.status != "PASS":
        return _finish(g1.status, g1.gate, None)

    g2 = evaluate_gate2_quant_screen(is_financial, quant_metrics, thresholds, require_stage_b=require_stage_b)
    results.append(g2)
    all_flags.extend(g2.flags)
    if g2.status != "PASS":
        return _finish(g2.status, g2.gate, None)

    g2b = evaluate_gate2b_pledge(promoter_pledge_pct, thresholds)
    results.append(g2b)
    all_flags.extend(g2b.flags)
    if g2b.binding_veto:
        return _finish("VETO_PLEDGE", g2b.gate, "; ".join(g2b.reasons))
    if g2b.status != "PASS":
        return _finish(g2b.status, g2b.gate, None)

    g4 = evaluate_gate4_governance(gov_judgment, thresholds)
    results.append(g4)
    all_flags.extend(g4.flags)
    if g4.binding_veto:
        return _finish("VETO_GOVERNANCE", g4.gate, "; ".join(g4.reasons))
    if g4.status != "PASS":
        return _finish(g4.status, g4.gate, None)

    g5 = evaluate_gate5_business_quality(moat_judgment, concall_judgment, thresholds)
    results.append(g5)
    all_flags.extend(g5.flags)
    if g5.status != "PASS":
        return _finish(g5.status, g5.gate, None)

    g6 = evaluate_gate6_valuation(valuation)
    results.append(g6)
    all_flags.extend(g6.flags)
    if g6.status != "PASS":
        return _finish(g6.status, g6.gate, None)

    g7 = evaluate_gate7_bear_veto(valuation, bear_judgment, thresholds)
    results.append(g7)
    all_flags.extend(g7.flags)
    if g7.binding_veto:
        return _finish("VETO_BEAR_CASE", g7.gate, "; ".join(g7.reasons))
    if g7.status != "PASS":
        return _finish(g7.status, g7.gate, None)

    g8 = evaluate_gate8_expert_crosscheck(valuation.base_fv if valuation else None, broker_consensus_target, thresholds)
    results.append(g8)
    all_flags.extend(g8.flags)

    low_52w = technicals.get("low_52w_intraday") or technicals.get("low_52w_close")
    g9 = evaluate_gate9_entry_signal(
        cmp=float(technicals["close"]),  # type: ignore[arg-type]
        base_fv=valuation.base_fv,  # type: ignore[union-attr]
        sma20=technicals.get("sma20"),
        rsi14=technicals.get("rsi14"),
        ret_20d_pct=technicals.get("ret_20d_pct"),
        low_52w=low_52w,
        thresholds=thresholds,
    )
    results.append(g9)
    all_flags.extend(g9.flags)
    if g9.status != "PASS":
        return _finish("WAIT_ENTRY_TIMING" if g9.status == "FAIL" else g9.status, g9.gate, None)

    return _finish("QUALIFIED_BUY_CANDIDATE", None, None)
