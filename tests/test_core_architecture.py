"""Comprehensive stdlib-compatible unit & integration test suite for Execution Architecture v2.

Runs both via `python3 -m unittest discover -s tests -p "test_core_*.py" -v` (zero extra deps)
AND via `pytest -v` in CI / local virtualenv.
"""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.config import evaluate_go_no_go, load_system_config
from value_system.db import CORE_TABLES, MarketDB
from value_system.gates import (
    evaluate_gate0_freshness,
    evaluate_gate1_liquidity_size,
    evaluate_gate2_quant_screen,
    evaluate_gate2b_pledge,
    evaluate_gate4_governance,
    evaluate_gate5_business_quality,
    evaluate_gate7_bear_veto,
    evaluate_gate8_expert_crosscheck,
    evaluate_gate9_entry_signal,
    evaluate_stock_full_gates,
    rank_gate3_shortlist,
)
from value_system.ingest.prices import parse_nse_bhavcopy_csv
from value_system.ingest.screener import cross_check_stage_a_vs_b, load_stage_b_csv, summarize_stage_b_5y
from value_system.ingest.tri import parse_amfi_nav_all
from value_system.ingest.universe import load_universe_csv
from value_system.llm.schemas import validate_judgment
from value_system.llm.verifier import combine_dual_runs, verify_quotes
from value_system.performance import (
    buy_transaction_cost,
    cash_drag_summary,
    estimate_capital_gains_tax,
    sell_transaction_cost,
    twrr,
    xirr,
)
from value_system.pipeline import run_monthly_or_weekly_pipeline
from value_system.portfolio import build_portfolio_plan, evaluate_holding_monitor, evaluate_replacement
from value_system.provenance import trading_days_stale
from value_system.technicals import compute_technical_snapshot, mfi_series, wilder_atr_series, wilder_rsi_series
from value_system.valuation import compute_cost_of_equity, value_financial, value_non_financial


def _make_bars(n: int = 260, start_price: float = 1000.0, drift: float = 0.5, start_date: date = date(2025, 11, 1)):
    bars = []
    px = start_price
    d = start_date
    produced = 0
    while produced < n:
        if d.weekday() < 5:
            px = max(50.0, px + drift)
            bars.append({
                "symbol": "TESTCO",
                "trade_date": str(d),
                "open": px - 5.0,
                "high": px + 10.0,
                "low": px - 10.0,
                "close": px,
                "adj_close": px,
                "volume": 500000.0,
                "traded_value_cr": round((px * 500000.0) / 1e7, 2),
                "source": "synthetic_test",
                "fetched_at": "2026-12-06T09:00:00+00:00",
            })
            produced += 1
        d += timedelta(days=1)
    return bars


class TestExecutionArchitectureV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = load_system_config(ROOT / "config")

    # 1. Config & Go/No-Go Lock (Rule 6)
    def test_config_thresholds_match_spec(self):
        th = self.cfg.thresholds
        self.assertEqual(th["gate1_liquidity_size"]["min_adtv_20d_cr"], 2.0)
        self.assertEqual(th["gate1_liquidity_size"]["max_share_price_inr"], 12000)
        self.assertEqual(th["gate2_non_financial"]["min_roce_5y_median_pct"], 15.0)
        self.assertEqual(th["gate2_non_financial"]["max_debt_to_equity"], 0.50)
        self.assertEqual(th["gate2_non_financial"]["min_sales_cagr_5y_pct"], 8.0)
        self.assertEqual(th["gate2_non_financial"]["min_ocf_to_pat_5y"], 0.75)
        self.assertEqual(th["gate2_financial"]["min_roe_5y_median_pct"], 14.0)
        self.assertEqual(th["gate2b_pledge"]["pass_max_pct"], 5.0)
        self.assertEqual(th["gate2b_pledge"]["veto_above_pct"], 10.0)
        self.assertEqual(th["gate6_valuation"]["min_margin_of_safety"], 0.25)
        self.assertEqual(th["gate6_valuation"]["min_cost_of_equity"], 0.12)
        self.assertEqual(th["gate6_valuation"]["max_terminal_growth"], 0.05)
        self.assertEqual(th["gate7_bear_veto"]["min_bear_fv_to_cmp"], 0.55)

    def test_go_no_go_enforces_paper_only_by_default(self):
        status = evaluate_go_no_go(self.cfg.go_no_go)
        self.assertFalse(status["real_money_allowed"])
        self.assertEqual(status["execution_mode"], "PAPER_ONLY")
        self.assertEqual(status["passed_count"], 0)
        self.assertEqual(len(status["unmet_checks"]), 6)

    # 2. SQLite 8-Table Schema & Ingest Parsers
    def test_sqlite_8_tables_and_parsers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "market.db"
            with MarketDB(db_path) as db:
                tables = set(db.list_tables())
                for expected in CORE_TABLES:
                    self.assertIn(expected, tables)

                uni = load_universe_csv(ROOT / "config" / "watchlist.csv")
                self.assertEqual(len(uni), 4)
                icici = [u for u in uni if u["symbol"] == "ICICIBANK"][0]
                self.assertTrue(icici["is_financial"])
                db.upsert_universe(uni)
                self.assertEqual(len(db.get_active_universe()), 4)

        # NSE CM-UDiFF Bhavcopy parser
        bhav_csv = (
            "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol,TtlTrfVal\n"
            "2026-12-04,POLYCAB,EQ,7400,7450,7300,7349,400000,2940000000\n"
            "2026-12-04,SKIPME,N1,100,100,100,100,100,10000\n"
        )
        parsed_bhav = parse_nse_bhavcopy_csv(bhav_csv)
        self.assertEqual(len(parsed_bhav), 1)
        self.assertEqual(parsed_bhav[0]["symbol"], "POLYCAB")
        self.assertEqual(parsed_bhav[0]["close"], 7349.0)
        self.assertAlmostEqual(parsed_bhav[0]["traded_value_cr"], 294.0, places=2)

        # AMFI NAVAll.txt TRI proxy parser (8-col live format; excludes factor/momentum funds)
        amfi_txt = (
            "Scheme Code;ISIN Div Payout;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n"
            "153244;INF846KA1044;-;Axis Nifty500 Momentum 50 Index Fund;Direct Plan;Growth Option;11.4052;04-Dec-2026\n"
            "152731;INF846K019W9;-;Axis Nifty 500 Index Fund;Direct Plan;Growth Option;10.5913;04-Dec-2026\n"
        )
        tri = parse_amfi_nav_all(amfi_txt)
        self.assertIsNotNone(tri)
        self.assertEqual(tri["scheme_code"], "152731")
        self.assertEqual(tri["trade_date"], "2026-12-04")
        self.assertAlmostEqual(tri["tri_value"], 10.5913, places=4)

    # 3. Technicals (0/0 guards + exact math)
    def test_technicals_wilder_and_zero_guards(self):
        flat = [100.0] * 30
        self.assertEqual(wilder_rsi_series(flat)[-1], 50.0)
        self.assertEqual(mfi_series(flat, flat, flat, [0.0] * 30)[-1], 50.0)
        self.assertAlmostEqual(wilder_atr_series([102.0] * 30, [98.0] * 30, flat)[-1], 4.0, places=6)

        # Hand-calculated MFI(n=3)
        tp_prices = [10.0, 11.0, 10.5, 12.0]
        got_mfi = mfi_series(tp_prices, tp_prices, tp_prices, [100.0] * 4, n=3)[-1]
        expected = 100.0 - 100.0 / (1.0 + (1100.0 + 1200.0) / 1050.0)
        self.assertAlmostEqual(got_mfi, expected, places=6)

    # 4. Gate 0 Freshness (NSE Trading Days + Empty Universe Block)
    def test_gate0_trading_day_staleness_and_blocks(self):
        # Sunday Dec 6, 2026: Friday Dec 4 bar is 0 trading days stale -> PASS
        ref_sun = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(trading_days_stale("2026-12-04", reference_dt_utc=ref_sun, holidays=self.cfg.holidays), 0)

        g0_pass = evaluate_gate0_freshness(
            price_dates_by_symbol={"A": "2026-12-04", "B": "2026-12-04"},
            tri_as_of_date="2026-12-04",
            macro_as_of_date="2026-12-04",
            thresholds=self.cfg.thresholds,
            holidays=self.cfg.holidays,
            reference_dt_utc=ref_sun,
            reference_date=date(2026, 12, 6),
        )
        self.assertEqual(g0_pass.status, "PASS")

        # Empty universe MUST block
        g0_empty = evaluate_gate0_freshness({}, "2026-12-04", "2026-12-04", self.cfg.thresholds)
        self.assertEqual(g0_empty.status, "BLOCKED_STALE")
        self.assertTrue(g0_empty.binding_veto)

        # Mid-week 2 trading days stale MUST block (Thursday Dec 10 EOD vs Monday Dec 7 = 3 TD)
        ref_thu = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        g0_stale = evaluate_gate0_freshness(
            price_dates_by_symbol={"A": "2026-12-07"},
            tri_as_of_date="2026-12-10",
            macro_as_of_date="2026-12-04",
            thresholds=self.cfg.thresholds,
            holidays=self.cfg.holidays,
            reference_dt_utc=ref_thu,
            reference_date=date(2026, 12, 10),
        )
        self.assertEqual(g0_stale.status, "BLOCKED_STALE")

    # 5. Gates 1, 2, 2b, 3
    def test_gate1_gate2_gate2b_gate3(self):
        # Share price > ₹12,000 -> NOT_SIZEABLE
        g1 = evaluate_gate1_liquidity_size(cmp=15000.0, adtv_20d_cr=50.0, thresholds=self.cfg.thresholds)
        self.assertEqual(g1.status, "NOT_SIZEABLE")

        # Pledge 0% pass, 7% flag, 12% HARD VETO, None -> HOLD_PENDING_VERIFICATION
        self.assertEqual(evaluate_gate2b_pledge(0.0, self.cfg.thresholds).status, "PASS")
        g2b_flag = evaluate_gate2b_pledge(7.0, self.cfg.thresholds)
        self.assertEqual(g2b_flag.status, "PASS")
        self.assertIn("FLAG_PLEDGE_5_TO_10_PCT", g2b_flag.flags)
        g2b_veto = evaluate_gate2b_pledge(12.0, self.cfg.thresholds)
        self.assertEqual(g2b_veto.status, "VETO")
        self.assertTrue(g2b_veto.binding_veto)
        self.assertEqual(evaluate_gate2b_pledge(None, self.cfg.thresholds).status, "HOLD_PENDING_VERIFICATION")

        # Financial vs Non-Financial branches
        g2_fin = evaluate_gate2_quant_screen(
            True, {"roe_5y_median_pct": 16.0, "gnpa_pct": 1.2, "nnpa_pct": 0.3}, self.cfg.thresholds
        )
        self.assertEqual(g2_fin.status, "PASS")
        g2_nf_fail_ocf = evaluate_gate2_quant_screen(
            False, {"roce_5y_median_pct": 22.0, "debt_to_equity_x": 0.1, "sales_cagr_5y_pct": 15.0, "ocf_to_pat_5y": 0.50},
            self.cfg.thresholds,
        )
        self.assertEqual(g2_nf_fail_ocf.status, "FAIL")

        ranked = rank_gate3_shortlist(
            [
                {"symbol": "LOWQ", "sector": "Metals", "is_financial": False, "roce_5y_median_pct": 16.0, "earnings_yield_pct": 4.0},
                {"symbol": "HIGHQ", "sector": "Capital Goods", "is_financial": False, "roce_5y_median_pct": 30.0, "earnings_yield_pct": 8.0},
            ],
            gsec_10y_pct=6.85,
            sector_scores=self.cfg.sectors["scores"],
            thresholds=self.cfg.thresholds,
        )
        self.assertEqual(ranked[0]["symbol"], "HIGHQ")

    # 6. Historical Governance Failure Veto Test (Go/No-Go Item #3!)
    def test_historical_governance_failure_triggers_binding_veto(self):
        # Simulated DHFL / Vakrangee / Satyam-style audit qualification & auditor exit
        bad_gov = {
            "governance_score": 2.0,
            "audit_opinion": "QUALIFIED",
            "unscheduled_auditor_resignation_3y": True,
            "sebi_fraud_or_debarment": False,
            "verification_status": "VERIFIED",
        }
        g4 = evaluate_gate4_governance(bad_gov, self.cfg.thresholds)
        self.assertEqual(g4.status, "VETO")
        self.assertTrue(g4.binding_veto)

        # Even if valuation and entry are wildly attractive, Gate 4 veto MUST halt the pipeline
        val = value_non_financial(
            symbol="BADCO", cmp=100.0, revenue_cr=5000.0, ebit_margins_5y=[0.20] * 5,
            pat_cr=700.0, shares_cr=10.0, total_debt_cr=0.0, cash_cr=500.0,
            hist_sales_cagr=0.18, gsec_10y=0.0685, beta=1.0, conservative_pe=18.0,
            reinvestment_rate=0.25, thresholds=self.cfg.thresholds,
        )
        g0_ok = evaluate_gate0_freshness(
            {"BADCO": "2026-12-04"}, "2026-12-04", "2026-12-04", self.cfg.thresholds,
            reference_dt_utc=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
            reference_date=date(2026, 12, 6),
        )
        res = evaluate_stock_full_gates(
            symbol="BADCO", is_financial=False, gate0_outcome=g0_ok,
            technicals={"close": 100.0, "avg_traded_value_20d_cr": 20.0, "sma20": 95.0, "rsi14": 55.0, "ret_20d_pct": 2.0, "low_52w_intraday": 80.0},
            quant_metrics={"roce_5y_median_pct": 25.0, "debt_to_equity_x": 0.05, "sales_cagr_5y_pct": 18.0, "ocf_to_pat_5y": 0.95},
            promoter_pledge_pct=0.0,
            gov_judgment=bad_gov,
            moat_judgment={"moat_score": 4.5, "verification_status": "VERIFIED"},
            concall_judgment={"concall_credibility_score": 4.0, "quarters_analyzed": 6, "verification_status": "VERIFIED"},
            valuation=val,
            bear_judgment={"severity": "LOW", "quantitative_exit_triggers": ["ROCE < 12%", "D/E > 0.6"], "verification_status": "VERIFIED"},
            broker_consensus_target=900.0,
            thresholds=self.cfg.thresholds,
        )
        self.assertEqual(res["final_status"], "VETO_GOVERNANCE")
        self.assertEqual(res["failed_gate"], "GATE_4_GOVERNANCE")

    # 7. Gate 6 Valuation (Non-Financial DCF + Reverse DCF + Financial Excess Return) & Gate 7/8
    def test_gate6_valuation_gate7_bear_and_gate8_non_flip(self):
        # Cost of equity floor 12%
        self.assertEqual(compute_cost_of_equity(0.0685, beta=0.6, erp=0.055, floor=0.12), 0.12)

        val = value_non_financial(
            symbol="VALUECO", cmp=500.0, revenue_cr=10000.0, ebit_margins_5y=[0.16, 0.17, 0.18, 0.17, 0.18],
            pat_cr=1100.0, shares_cr=15.0, total_debt_cr=100.0, cash_cr=600.0,
            hist_sales_cagr=0.16, gsec_10y=0.0685, beta=1.0, conservative_pe=18.0,
            reinvestment_rate=0.30, thresholds=self.cfg.thresholds, terminal_growth_input=0.08,  # capped to 5%!
        )
        self.assertLessEqual(val.terminal_g, 0.05)
        self.assertGreaterEqual(val.ke, 0.12)
        self.assertTrue(val.passed_gate6)
        self.assertGreaterEqual(val.mos_base, 0.25)
        self.assertGreater(val.mos_wacc_shock, 0.0)
        self.assertIsNotNone(val.reverse_dcf_implied_growth)

        # Financials Excess-Return Fair P/B: ROE 18%, g 5%, Ke 12.35% -> Fair P/B = 0.13 / 0.0735 = 1.7687
        fval = value_financial(
            symbol="BANKCO", cmp=100.0, bvps=100.0, roe_5y_median=0.18,
            gsec_10y=0.0685, beta=1.0, thresholds=self.cfg.thresholds,
        )
        self.assertTrue(fval.passed_gate6)
        self.assertAlmostEqual(fval.base_fv, ((0.18 - 0.05) / (0.1235 - 0.05)) * 100.0, places=1)

        # Gate 7 Bear Veto on EXISTENTIAL severity
        g7_veto = evaluate_gate7_bear_veto(
            val, {"severity": "EXISTENTIAL", "quantitative_exit_triggers": ["A", "B"], "verification_status": "VERIFIED"},
            self.cfg.thresholds,
        )
        self.assertTrue(g7_veto.binding_veto)
        self.assertEqual(g7_veto.status, "VETO")

        # Gate 8 >25% consensus gap flags review ONLY, never flips PASS
        g8 = evaluate_gate8_expert_crosscheck(base_fv=1000.0, broker_consensus_target=600.0, thresholds=self.cfg.thresholds)
        self.assertEqual(g8.status, "PASS")
        self.assertIn("FLAG_HUMAN_REVIEW_CONSENSUS_GAP", g8.flags)

    # 8. Gate 9 Entry, Portfolio Sizing, Zero Stop-Loss Monitor, Replacement & XIRR
    def test_gate9_portfolio_monitor_replacement_and_xirr(self):
        # Free-fall block: CMP <= SMA20 AND RSI < 35
        g9_ff = evaluate_gate9_entry_signal(
            cmp=700.0, base_fv=1000.0, sma20=750.0, rsi14=28.0, ret_20d_pct=-8.0, low_52w=600.0,
            thresholds=self.cfg.thresholds,
        )
        self.assertEqual(g9_ff.status, "FAIL")

        # Cash default when 0 candidates
        go_no_go = evaluate_go_no_go(self.cfg.go_no_go)
        plan_empty = build_portfolio_plan([], [], 100000.0, 100000.0, self.cfg.thresholds, go_no_go)
        self.assertEqual(plan_empty["action"], "NO_BUY_CASH_DEFAULT")
        self.assertEqual(plan_empty["execution_mode"], "PAPER_ONLY")

        # 12% stock cap & 30% sector cap
        cands = [
            {"symbol": "A", "sector": "Auto", "cmp": 1000.0, "mos_base": 0.40},
            {"symbol": "B", "sector": "Auto", "cmp": 1000.0, "mos_base": 0.35},
            {"symbol": "C", "sector": "Auto", "cmp": 1000.0, "mos_base": 0.30},
        ]
        plan = build_portfolio_plan(cands, [], 100000.0, 100000.0, self.cfg.thresholds, go_no_go)
        self.assertEqual(plan["action"], "PAPER_BUY_PLAN")
        auto_total = sum(o["total_target_cost_inr"] for o in plan["orders"])
        self.assertLessEqual(auto_total, 30000.0)
        for o in plan["orders"]:
            self.assertLessEqual(o["total_target_cost_inr"], 12000.0)

        # Holding monitor: 18% drop triggers MANDATORY_THESIS_RECHECK (NO stop-loss exit!)
        mon = evaluate_holding_monitor("A", avg_cost=1000.0, peak_price=1050.0, cmp=820.0, base_fv=1200.0, thesis_break_triggered=False, thresholds=self.cfg.thresholds)
        self.assertIn("MANDATORY_THESIS_RECHECK_WITHIN_7D", mon["actions"])
        self.assertNotIn("EXIT_OVERVALUED", mon["actions"])

        # Holding monitor: 105% FV -> TRIM_HALF; 120% FV -> EXIT_OVERVALUED
        self.assertIn("TRIM_HALF_FAIR_VALUE", evaluate_holding_monitor("A", 700, 1050, 1050, 1000, False, self.cfg.thresholds)["actions"])
        self.assertIn("EXIT_OVERVALUED", evaluate_holding_monitor("A", 700, 1200, 1200, 1000, False, self.cfg.thresholds)["actions"])

        # Replacement net of Indian costs & STCG tax
        rep = evaluate_replacement(
            incumbent_value_inr=12000.0, incumbent_cost_inr=10000.0, incumbent_holding_days=180,
            incumbent_mos=0.20, candidate_mos=0.40, costs_cfg=self.cfg.costs, thresholds=self.cfg.thresholds,
        )
        self.assertEqual(rep["tax_type"], "STCG")
        self.assertGreater(rep["tax_inr"], 350.0)
        self.assertTrue(rep["replace"])  # gross +20pp minus ~3.6pp friction > 15pp

        # XIRR: -100 on 2025-01-01, +120 on 2026-01-01 => +20.0%
        rate = xirr([("2025-01-01", -100.0), ("2026-01-01", 120.0)])
        self.assertAlmostEqual(rate, 0.20, places=4)
        self.assertAlmostEqual(twrr([0.10, 0.10]), 0.21, places=4)
        cd = cash_drag_summary(0.20, 0.50, 0.06, 0.12)
        self.assertAlmostEqual(cd["total_portfolio_return"], 0.13, places=4)

    # 9. LLM Schema Rule 1, Quote Verification & Dual-Run Conservative Combiner
    def test_llm_rule1_quote_verifier_and_dual_run(self):
        # Rule 1 forbids fair_value / price keys
        bad_payload = {
            "governance_score": 4.0,
            "audit_opinion": "UNQUALIFIED",
            "unscheduled_auditor_resignation_3y": False,
            "sebi_fraud_or_debarment": False,
            "fair_value": 9999,
            "quotes": [{"quote": "In our opinion the financial statements give a true and fair view", "source_doc": "AR.pdf"}],
        }
        errs = validate_judgment("governance", bad_payload)
        self.assertTrue(any("Rule 1 violation" in e for e in errs))

        src = "In our opinion the consolidated financial statements give a true and fair view of the state of affairs."
        r1 = {
            "governance_score": 4.5,
            "audit_opinion": "UNQUALIFIED",
            "unscheduled_auditor_resignation_3y": False,
            "sebi_fraud_or_debarment": False,
            "quotes": [{"quote": "consolidated financial statements give a true and fair view", "source_doc": "AR.pdf"}],
        }
        r2 = {
            "governance_score": 3.2,
            "audit_opinion": "UNQUALIFIED",
            "unscheduled_auditor_resignation_3y": False,
            "sebi_fraud_or_debarment": False,
            "quotes": [{"quote": "true and fair view of the state of affairs", "source_doc": "AR.pdf"}],
        }
        combined, match_rate, status = combine_dual_runs("governance", r1, r2, src, self.cfg.thresholds)
        self.assertEqual(match_rate, 1.0)
        self.assertEqual(combined["governance_score"], 3.2)  # conservative min
        self.assertEqual(status, "REVIEW")  # spread 1.3 > 1.0

        # Hallucinated quote (>20% unmatched) => FAILED
        q_bad = verify_quotes([{"quote": "completely fabricated sentence not in document", "source_doc": "AR.pdf"}], src)
        self.assertEqual(q_bad["status"], "FAILED")

    # 10. Stage B CSV Importer, 3% Cross-Check & Full End-to-End Pipeline Snapshot
    def test_stage_b_crosscheck_and_end_to_end_pipeline(self):
        rows = load_stage_b_csv(ROOT / "inputs" / "screener" / "TEMPLATE_CONSOLIDATED.csv", symbol="POLYCAB")
        self.assertEqual(len(rows), 5)
        summary = summarize_stage_b_5y(rows)
        self.assertGreater(summary["roce_5y_median_pct"], 25.0)
        self.assertGreater(summary["ocf_to_pat_5y"], 0.75)

        cc = cross_check_stage_a_vs_b({"roe_pct": 26.77, "debt_to_equity_x": 0.02}, rows[-1], tolerance=0.03)
        self.assertEqual(cc["status"], "CROSS_CHECK_MISMATCH")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "market.db"
            snap_dir = Path(tmp) / "snapshots"
            with MarketDB(db_path) as db:
                db.upsert_universe([{
                    "symbol": "TESTCO", "name": "Test Co", "sector": "Capital Goods", "is_financial": False,
                    "active": True, "source": "test", "as_of_date": "2026-12-04", "fetched_at": "2026-12-06T09:00:00+00:00",
                }])
                bars = _make_bars(260, start_price=1200.0, drift=0.2, start_date=date(2025, 12, 1))
                last_dt = bars[-1]["trade_date"]
                db.upsert_prices(bars)
                db.upsert_benchmark_tri("NIFTY_500_TRI", last_dt, 25.1, "test_tri", "2026-12-06T09:00:00+00:00")
                db.upsert_fundamentals_stage_a({
                    "symbol": "TESTCO", "as_of_date": last_dt, "trailing_pe": 14.0, "earnings_yield_pct": 7.14,
                    "beta": 1.0, "source": "test", "fetched_at": "2026-12-06T09:00:00+00:00",
                })
                for r in rows:
                    r_copy = dict(r)
                    r_copy["symbol"] = "TESTCO"
                    db.upsert_fundamentals_stage_b([r_copy])

                ref_d = date.fromisoformat(last_dt)
                # Ensure macro is fresh relative to synthetic ref_d
                from copy import deepcopy
                cfg_copy = load_system_config(ROOT / "config")
                macro_fresh = deepcopy(cfg_copy.macro)
                macro_fresh["as_of_date"] = last_dt
                from value_system.config import SystemConfig
                test_cfg = SystemConfig(
                    thresholds=cfg_copy.thresholds, macro=macro_fresh, costs=cfg_copy.costs,
                    holidays=[], sectors=cfg_copy.sectors, go_no_go=cfg_copy.go_no_go,
                )

                llm_inputs = {
                    "TESTCO": {
                        "governance": {"governance_score": 4.2, "audit_opinion": "UNQUALIFIED", "unscheduled_auditor_resignation_3y": False, "sebi_fraud_or_debarment": False, "verification_status": "VERIFIED"},
                        "moat": {"moat_score": 4.0, "verification_status": "VERIFIED"},
                        "concall_credibility": {"concall_credibility_score": 3.8, "quarters_analyzed": 4, "verification_status": "VERIFIED"},
                        "bear_case": {"severity": "MODERATE", "quantitative_exit_triggers": ["ROCE < 14% for 2 FYs", "OCF/PAT < 0.65"], "verification_status": "VERIFIED"},
                    }
                }

                out = run_monthly_or_weekly_pipeline(
                    db=db,
                    run_type="monthly",
                    config=test_cfg,
                    llm_judgments_by_symbol=llm_inputs,
                    snapshots_dir=snap_dir,
                    repo_root=ROOT,
                    reference_date=ref_d,
                    reference_trading_day=ref_d,
                    run_id_override="test_run_001",
                )
                self.assertEqual(out["gate0"]["status"], "PASS")
                self.assertEqual(out["go_no_go"]["execution_mode"], "PAPER_ONLY")
                self.assertTrue(Path(out["snapshot"]["snapshot_path"]).exists())
                self.assertEqual(out["decisions"][0]["final_status"], "QUALIFIED_BUY_CANDIDATE")
                self.assertEqual(out["portfolio_plan"]["action"], "PAPER_BUY_PLAN")


if __name__ == "__main__":
    unittest.main()
