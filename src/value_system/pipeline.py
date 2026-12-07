"""End-to-end deterministic Value System v2 Pipeline Orchestrator."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import REPO_ROOT, SystemConfig, evaluate_go_no_go, load_system_config
from .db import MarketDB
from .gates import (
    evaluate_gate0_freshness,
    evaluate_stock_full_gates,
    rank_gate3_shortlist,
)
from .ingest.screener import summarize_stage_b_5y
from .portfolio import build_portfolio_plan
from .provenance import ist_today, utc_now_iso
from .snapshot import write_immutable_snapshot
from .technicals import compute_technical_snapshot
from .valuation import ValuationResult, value_financial, value_non_financial


def run_monthly_or_weekly_pipeline(
    db: MarketDB,
    run_type: str = "monthly",
    config: Optional[SystemConfig] = None,
    llm_judgments_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    consensus_targets_by_symbol: Optional[Dict[str, float]] = None,
    private_holdings: Optional[List[Dict[str, Any]]] = None,
    cash_available_inr: Optional[float] = None,
    snapshots_dir: Optional[Path] = None,
    repo_root: Optional[Path] = None,
    reference_dt_utc: Optional[datetime] = None,
    reference_date: Optional[date] = None,
    reference_trading_day: Optional[date] = None,
    run_id_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute Gates 0->9 across the active DB universe and persist an immutable snapshot."""
    cfg = config or load_system_config()
    root = repo_root or REPO_ROOT
    snap_dir = snapshots_dir or (root / "data" / "snapshots")
    go_no_go = evaluate_go_no_go(cfg.go_no_go)

    now_dt = reference_dt_utc or datetime.now(timezone.utc)
    today = reference_date or ist_today(now_dt)
    run_id = run_id_override or f"{run_type}_{now_dt.strftime('%Y%m%dT%H%M%SZ')}"
    created_at = utc_now_iso()

    universe = db.get_active_universe()
    price_dates: Dict[str, Optional[str]] = {}
    technicals_by_sym: Dict[str, Dict[str, Optional[float]]] = {}
    tech_errors: Dict[str, str] = {}

    for row in universe:
        sym = row["symbol"]
        bars = db.get_prices(sym)
        if not bars:
            price_dates[sym] = None
            tech_errors[sym] = "no_price_bars"
            continue
        price_dates[sym] = bars[-1]["trade_date"]
        try:
            technicals_by_sym[sym] = compute_technical_snapshot(bars)
        except Exception as exc:
            tech_errors[sym] = str(exc)

    tri_row = db.get_latest_tri()
    tri_date = tri_row["trade_date"] if tri_row else None
    macro_date = cfg.macro.get("as_of_date")

    gate0 = evaluate_gate0_freshness(
        price_dates_by_symbol=price_dates,
        tri_as_of_date=tri_date,
        macro_as_of_date=macro_date,
        thresholds=cfg.thresholds,
        holidays=cfg.holidays,
        reference_dt_utc=now_dt,
        reference_date=today,
        reference_trading_day=reference_trading_day,
    )

    gsec_10y_pct = float(cfg.macro.get("india_10y_gsec_yield_pct", 7.0))
    gsec_10y_dec = gsec_10y_pct / 100.0
    sector_scores = cfg.sectors.get("scores") or {"Default": 3.0}

    llm_map = llm_judgments_by_symbol if llm_judgments_by_symbol is not None else db.get_verified_llm_judgments()
    consensus_map = consensus_targets_by_symbol or {}

    decisions: List[Dict[str, Any]] = []
    gate1_pass_count = 0
    stage_a_pool: List[Dict[str, Any]] = []
    qualified_candidates: List[Dict[str, Any]] = []

    for row in universe:
        sym = row["symbol"]
        is_fin = bool(row["is_financial"])
        sector = row.get("sector") or "Default"
        tech = technicals_by_sym.get(sym) or {}

        stage_b_rows = db.get_stage_b_history(sym)
        stage_b_summary = summarize_stage_b_5y(stage_b_rows) if stage_b_rows else {}

        # Latest Stage A fallback for ranking/beta/EY
        sa_row = db.conn.execute(
            "SELECT * FROM fundamentals_stage_a WHERE symbol = ? ORDER BY as_of_date DESC LIMIT 1",
            (sym,),
        ).fetchone()
        stage_a = dict(sa_row) if sa_row else {}

        quant_metrics = {
            "roce_5y_median_pct": stage_b_summary.get("roce_5y_median_pct") or stage_a.get("roce_pct"),
            "roe_5y_median_pct": stage_b_summary.get("roe_5y_median_pct") or stage_a.get("roe_pct"),
            "debt_to_equity_x": stage_b_summary.get("debt_to_equity_x") if stage_b_summary.get("debt_to_equity_x") is not None else stage_a.get("debt_to_equity_x"),
            "sales_cagr_5y_pct": stage_b_summary.get("sales_cagr_5y_pct") or stage_a.get("sales_cagr_5y_pct"),
            "ocf_to_pat_5y": stage_b_summary.get("ocf_to_pat_5y"),
            "gnpa_pct": stage_b_summary.get("gnpa_pct"),
            "nnpa_pct": stage_b_summary.get("nnpa_pct"),
        }
        sh_row = db.get_latest_shareholding(sym)
        pledge = stage_b_summary.get("promoter_pledge_pct")
        if pledge is None and sh_row is not None:
            pledge = sh_row.get("promoter_pledge_pct")
        if pledge is None:
            pledge = stage_a.get("promoter_pledge_pct")

        g1_cfg = cfg.thresholds["gate1_liquidity_size"]
        g1_cmp = tech.get("close")
        g1_adtv = tech.get("avg_traded_value_20d_cr")
        passes_g1_for_shortlist = (
            g1_cmp is not None
            and g1_adtv is not None
            and float(g1_cmp) <= float(g1_cfg["max_share_price_inr"])
            and float(g1_adtv) >= float(g1_cfg["min_adtv_20d_cr"])
        )
        if passes_g1_for_shortlist:
            gate1_pass_count += 1

        # Compute Gate 6 Valuation deterministically if Stage B audited data exists
        val_res: Optional[ValuationResult] = None
        cmp = tech.get("close")
        beta = float(stage_a.get("beta") or 1.0)

        if cmp is not None and stage_b_summary:
            if is_fin:
                bvps = stage_b_summary.get("bvps")
                roe_med = stage_b_summary.get("roe_5y_median_pct")
                if bvps and roe_med:
                    val_res = value_financial(
                        symbol=sym,
                        cmp=float(cmp),
                        bvps=float(bvps),
                        roe_5y_median=float(roe_med) / 100.0,
                        gsec_10y=gsec_10y_dec,
                        beta=beta,
                        thresholds=cfg.thresholds,
                    )
            else:
                req_nf = ("revenue_cr", "pat_cr", "shares_cr", "total_debt_cr", "cash_cr")
                if all(stage_b_summary.get(k) is not None for k in req_nf) and stage_b_summary.get("ebit_margins_5y"):
                    cagr_dec = float(stage_b_summary.get("sales_cagr_5y_pct") or 8.0) / 100.0
                    # Conservative P/E cap: min(25, 10 + 0.5*ROCE_5Y_med) bounded [10, 25]
                    roce_med = float(stage_b_summary.get("roce_5y_median_pct") or 15.0)
                    cons_pe = max(10.0, min(25.0, 10.0 + 0.4 * roce_med))
                    val_res = value_non_financial(
                        symbol=sym,
                        cmp=float(cmp),
                        revenue_cr=float(stage_b_summary["revenue_cr"]),
                        ebit_margins_5y=stage_b_summary["ebit_margins_5y"],
                        pat_cr=float(stage_b_summary["pat_cr"]),
                        shares_cr=float(stage_b_summary["shares_cr"]),
                        total_debt_cr=float(stage_b_summary["total_debt_cr"]),
                        cash_cr=float(stage_b_summary["cash_cr"]),
                        hist_sales_cagr=cagr_dec,
                        gsec_10y=gsec_10y_dec,
                        beta=beta,
                        conservative_pe=cons_pe,
                        reinvestment_rate=float(stage_b_summary.get("reinvestment_rate", 0.35)),
                        thresholds=cfg.thresholds,
                    )

        if val_res is not None:
            db.record_valuation({
                "run_id": run_id,
                "symbol": sym,
                "method": val_res.method,
                "cmp": val_res.cmp,
                "bear_fv": val_res.bear_fv,
                "base_fv": val_res.base_fv,
                "bull_fv": val_res.bull_fv,
                "dcf_fv": val_res.dcf_fv,
                "pe_fv": val_res.pe_fv,
                "reverse_dcf_implied_growth": val_res.reverse_dcf_implied_growth,
                "mos_base": val_res.mos_base,
                "mos_wacc_shock": val_res.mos_wacc_shock,
                "pe_dcf_divergence": val_res.pe_dcf_divergence,
                "bear_ratio_to_cmp": val_res.bear_ratio_to_cmp,
                "wacc": val_res.wacc,
                "ke": val_res.ke,
                "terminal_g": val_res.terminal_g,
                "inputs_json": json.dumps(val_res.inputs),
                "created_at": created_at,
            })

        sym_llm = llm_map.get(sym) or {}
        decision = evaluate_stock_full_gates(
            symbol=sym,
            is_financial=is_fin,
            gate0_outcome=gate0,
            technicals=tech,
            quant_metrics=quant_metrics,
            promoter_pledge_pct=pledge,
            gov_judgment=sym_llm.get("governance"),
            moat_judgment=sym_llm.get("moat"),
            concall_judgment=sym_llm.get("concall_credibility"),
            valuation=val_res,
            bear_judgment=sym_llm.get("bear_case"),
            broker_consensus_target=consensus_map.get(sym),
            thresholds=cfg.thresholds,
            require_stage_b=True,
        )
        decisions.append(decision)
        db.record_decision(
            run_id=run_id,
            symbol=sym,
            final_status=decision["final_status"],
            failed_gate=decision["failed_gate"],
            veto_reason=decision["veto_reason"],
            flags=decision["flags"],
            gate_results={"gates": decision["gates"]},
            created_at=created_at,
        )

        # Gate 3 shortlist eligibility: must pass Gate 1, must NOT have failed/vetoed any gate,
        # and must satisfy Stage A/B quality & leverage hygiene (blocks distorted/distressed names like IDEA/CHENNPETRO)
        hard_excluded = {"FAIL", "NOT_SIZEABLE", "VETO_PLEDGE", "VETO_GOVERNANCE", "VETO_BEAR_CASE", "BLOCKED_STALE"}
        if passes_g1_for_shortlist and decision["final_status"] not in hard_excluded:
            ey_val = stage_a.get("earnings_yield_pct")
            if is_fin:
                q_val = quant_metrics.get("roe_5y_median_pct")
                min_q = float(cfg.thresholds["gate2_financial"]["min_roe_5y_median_pct"])
                hygiene_ok = (q_val is not None and float(q_val) >= min_q and ey_val is not None and float(ey_val) > 0)
            else:
                q_val = quant_metrics.get("roce_5y_median_pct")
                if q_val is None:
                    q_val = quant_metrics.get("roe_5y_median_pct")
                min_q = float(cfg.thresholds["gate2_non_financial"]["min_roce_5y_median_pct"])
                max_de = float(cfg.thresholds["gate2_non_financial"]["max_debt_to_equity"])
                de_val = quant_metrics.get("debt_to_equity_x")
                de_ok = (de_val is None) or (float(de_val) <= max_de)
                hygiene_ok = (q_val is not None and float(q_val) >= min_q and de_ok and ey_val is not None and float(ey_val) > 0)
            if hygiene_ok:
                stage_a_pool.append({
                    "symbol": sym,
                    "sector": sector,
                    "is_financial": is_fin,
                    "roce_5y_median_pct": quant_metrics["roce_5y_median_pct"],
                    "roe_5y_median_pct": quant_metrics["roe_5y_median_pct"],
                    "debt_to_equity_x": quant_metrics["debt_to_equity_x"],
                    "earnings_yield_pct": ey_val,
                })

        if decision["final_status"] == "QUALIFIED_BUY_CANDIDATE" and val_res is not None:
            qualified_candidates.append({
                "symbol": sym,
                "sector": sector,
                "cmp": val_res.cmp,
                "base_fv": val_res.base_fv,
                "bear_fv": val_res.bear_fv,
                "mos_base": val_res.mos_base,
            })

    shortlist = rank_gate3_shortlist(stage_a_pool, gsec_10y_pct, sector_scores, cfg.thresholds)

    # Build explicit Gate 0-9 funnel summary across the full evaluated universe
    status_counts: Dict[str, int] = {}
    failed_gate_counts: Dict[str, int] = {}
    for d in decisions:
        st = d["final_status"]
        status_counts[st] = status_counts.get(st, 0) + 1
        fg = d.get("failed_gate") or "NONE"
        failed_gate_counts[fg] = failed_gate_counts.get(fg, 0) + 1

    gate_funnel = {
        "universe_total": len(universe),
        "gate0_status": gate0.status,
        "gate1_sizeable_liquid_count": gate1_pass_count,
        "gate3_eligible_pool_count": len(stage_a_pool),
        "gate3_shortlist_count": sum(1 for s in shortlist if s.get("shortlisted")),
        "qualified_buy_candidates": len(qualified_candidates),
        "by_final_status": dict(sorted(status_counts.items())),
        "by_failed_gate": dict(sorted(failed_gate_counts.items())),
    }

    total_cap = float(cfg.thresholds["gate1_liquidity_size"]["capital_inr"])
    cash_avail = total_cap if cash_available_inr is None else float(cash_available_inr)
    portfolio_plan = build_portfolio_plan(
        qualified_candidates=qualified_candidates if gate0.status == "PASS" else [],
        current_holdings=private_holdings or [],
        total_capital_inr=total_cap,
        cash_available_inr=cash_avail,
        thresholds=cfg.thresholds,
        go_no_go_status=go_no_go,
    )

    inputs_payload = {
        "universe_count": len(universe),
        "price_dates": price_dates,
        "tri_date": tri_date,
        "macro": cfg.macro,
        "thresholds_version": cfg.thresholds.get("version"),
        "go_no_go": go_no_go,
    }
    outputs_payload = {
        "gate0": gate0.to_dict(),
        "gate_funnel": gate_funnel,
        "shortlist": shortlist,
        "decisions": decisions,
        "qualified_candidates": qualified_candidates,
        "portfolio_plan": portfolio_plan,
        "technical_errors": tech_errors,
    }

    snap_meta = write_immutable_snapshot(
        snapshots_dir=snap_dir,
        repo_root=root,
        run_id=run_id,
        run_type=run_type,
        as_of_date=str(today),
        gate0_status=gate0.status,
        execution_mode=go_no_go["execution_mode"],
        inputs_payload=inputs_payload,
        outputs_payload=outputs_payload,
        db=db,
    )

    return {
        "run_id": run_id,
        "gate0": gate0.to_dict(),
        "go_no_go": go_no_go,
        "snapshot": snap_meta,
        "shortlist": shortlist,
        "decisions": decisions,
        "qualified_candidates": qualified_candidates,
        "portfolio_plan": portfolio_plan,
    }
