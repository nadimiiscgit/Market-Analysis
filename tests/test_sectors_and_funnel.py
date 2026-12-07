"""Unit & integration tests for semi-annual sector scoring, shareholding Gate 2b wiring, and Gate 0-9 funnel."""
from __future__ import annotations

import sys
import tempfile
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from ingest_stage_a import _select_top_candidates_for_auto_financials
from value_system.config import SystemConfig, load_system_config
from value_system.db import MarketDB
from value_system.gates import rank_gate3_shortlist
from value_system.pipeline import run_monthly_or_weekly_pipeline
from value_system.sectors import (
    compute_sector_scores,
    next_semi_annual_review_date,
    score_growth_component,
    score_roce_component,
    score_valuation_component,
    write_sectors_yaml,
)


def _synth_bars(sym: str, price: float, volume: float = 500000.0, n: int = 230):
    bars = []
    d = date(2025, 12, 1)
    while len(bars) < n:
        if d.weekday() < 5:
            bars.append({
                "symbol": sym,
                "trade_date": d.isoformat(),
                "open": price,
                "high": price * 1.01,
                "low": price * 0.99,
                "close": price,
                "adj_close": price,
                "volume": volume,
                "traded_value_cr": round((price * volume) / 1e7, 2),
                "source": "test",
                "fetched_at": "2026-12-07T09:00:00+00:00",
            })
        d += timedelta(days=1)
    return bars


def test_sector_scoring_components_and_yaml_writer():
    assert score_roce_component(28.0) == 5.0
    assert score_roce_component(8.0) == 1.0
    assert score_growth_component(20.0) == 5.0
    assert score_valuation_component(14.0, 20.0) == 5.0  # 30% discount to 5Y median
    assert score_valuation_component(20.0, 20.0) == 3.0
    assert score_valuation_component(26.0, 20.0) == 1.0  # 30% premium to 5Y median

    res = compute_sector_scores(
        [
            {"sector": "Capital Goods", "is_financial": False, "roce_pct": 28.0, "growth_3y_pct": 18.0, "trailing_pe": 18.0},
            {"sector": "Metals & Mining", "is_financial": False, "roce_pct": 10.0, "growth_3y_pct": 4.0, "trailing_pe": 24.0},
            {"sector": "Financial Services", "is_financial": True, "roe_pct": 17.0, "growth_3y_pct": 15.0, "trailing_pe": 16.0},
        ],
        hist_sector_pe_medians={"Capital Goods": 22.0, "Metals & Mining": 16.0, "Financial Services": 18.0},
        tailwind_scores={"Capital Goods": 4.5, "Metals & Mining": 2.0},
    )
    assert res["scores"]["Capital Goods"] > res["scores"]["Metals & Mining"]
    assert 1.0 <= res["scores"]["Financial Services"] <= 5.0
    assert res["scores"]["Default"] == 3.0

    assert next_semi_annual_review_date(date(2026, 12, 7)) == "2027-04-01"
    assert next_semi_annual_review_date(date(2027, 4, 15)) == "2027-10-01"

    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "sectors.yaml"
        write_sectors_yaml(out_path, res, as_of_date="2026-12-07")
        loaded = yaml.safe_load(out_path.read_text(encoding="utf-8"))
        assert loaded["as_of_date"] == "2026-12-07"
        assert loaded["next_review_date"] == "2027-04-01"
        assert loaded["scores"]["Capital Goods"] == res["scores"]["Capital Goods"]


def test_top_candidate_selector_ranks_gate1_passers_not_alphabetically():
    bars = {
        "AAA_EXPENSIVE": _synth_bars("AAA_EXPENSIVE", price=25000.0),  # > 12000 fails Gate 1
        "BBB_ILLIQUID": _synth_bars("BBB_ILLIQUID", price=500.0, volume=1000.0),  # ADTV < 2 Cr fails Gate 1
        "CCC_HIGHDEBT": _synth_bars("CCC_HIGHDEBT", price=500.0),  # D/E > 0.50 excluded
        "DDD_DISTRESSED": _synth_bars("DDD_DISTRESSED", price=12.0),  # ROE=None excluded
        "MMM_LOWQ": _synth_bars("MMM_LOWQ", price=500.0),  # ROE 12% < 15% excluded
        "ZZZ_HIGHQ": _synth_bars("ZZZ_HIGHQ", price=500.0),
        "WATCH1": _synth_bars("WATCH1", price=1000.0),
    }
    sa = {
        "AAA_EXPENSIVE": {"roe_pct": 40.0, "earnings_yield_pct": 8.0, "debt_to_equity_x": 0.1},
        "BBB_ILLIQUID": {"roe_pct": 40.0, "earnings_yield_pct": 8.0, "debt_to_equity_x": 0.1},
        "CCC_HIGHDEBT": {"roe_pct": 35.0, "earnings_yield_pct": 12.0, "debt_to_equity_x": 1.8},
        "DDD_DISTRESSED": {"roe_pct": None, "earnings_yield_pct": 28.0, "debt_to_equity_x": None},
        "MMM_LOWQ": {"roe_pct": 12.0, "earnings_yield_pct": 4.0, "debt_to_equity_x": 0.1},
        "ZZZ_HIGHQ": {"roe_pct": 30.0, "earnings_yield_pct": 9.0, "debt_to_equity_x": 0.1},
        "WATCH1": {"roe_pct": 10.0, "earnings_yield_pct": 3.0, "debt_to_equity_x": 0.1},
    }
    picked = _select_top_candidates_for_auto_financials(
        bars_by_sym=bars,
        stage_a_by_sym=sa,
        watchlist_syms={"WATCH1"},
        max_share_price=12000.0,
        min_adtv_cr=2.0,
        limit=5,
    )
    assert picked == ["WATCH1", "ZZZ_HIGHQ"]


def test_pipeline_wires_shareholding_pledge_veto_and_emits_gate_funnel():
    cfg_base = load_system_config(ROOT / "config")
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "market.db"
        snap_dir = Path(tmp) / "snapshots"
        with MarketDB(db_path) as db:
            uni = [
                {"symbol": "BIGPX", "name": "Too Expensive", "sector": "Automobile and Auto Components", "is_financial": False, "active": True, "source": "test", "as_of_date": "2026-12-07", "fetched_at": "2026-12-07T09:00:00+00:00"},
                {"symbol": "PLEDGED", "name": "High Pledge Co", "sector": "Capital Goods", "is_financial": False, "active": True, "source": "test", "as_of_date": "2026-12-07", "fetched_at": "2026-12-07T09:00:00+00:00"},
                {"symbol": "DISTRESSED", "name": "Distressed Telecom", "sector": "Telecommunication", "is_financial": False, "active": True, "source": "test", "as_of_date": "2026-12-07", "fetched_at": "2026-12-07T09:00:00+00:00"},
                {"symbol": "CLEANCO", "name": "Clean Compounder", "sector": "Capital Goods", "is_financial": False, "active": True, "source": "test", "as_of_date": "2026-12-07", "fetched_at": "2026-12-07T09:00:00+00:00"},
            ]
            db.upsert_universe(uni)
            b1 = _synth_bars("BIGPX", price=20000.0)
            b2 = _synth_bars("PLEDGED", price=1000.0)
            b3 = _synth_bars("DISTRESSED", price=12.0, volume=5000000.0)
            b4 = _synth_bars("CLEANCO", price=900.0)
            last_dt = b1[-1]["trade_date"]
            db.upsert_prices(b1 + b2 + b3 + b4)
            db.upsert_benchmark_tri("NIFTY_500_TRI", last_dt, 28.16, "test", "2026-12-07T09:00:00+00:00")
            db.upsert_fundamentals_stage_a({"symbol": "PLEDGED", "as_of_date": last_dt, "roe_pct": 21.0, "debt_to_equity_x": 0.07, "earnings_yield_pct": 8.0, "source": "test", "fetched_at": "2026-12-07T09:00:00+00:00"})
            db.upsert_fundamentals_stage_a({"symbol": "DISTRESSED", "as_of_date": last_dt, "roe_pct": None, "earnings_yield_pct": 28.35, "source": "test", "fetched_at": "2026-12-07T09:00:00+00:00"})
            db.upsert_fundamentals_stage_a({"symbol": "CLEANCO", "as_of_date": last_dt, "roe_pct": 24.0, "debt_to_equity_x": 0.10, "earnings_yield_pct": 7.5, "source": "test", "fetched_at": "2026-12-07T09:00:00+00:00"})
            # Add passing 5Y Stage B quant metrics for PLEDGED so it reaches Gate 2b!
            db.upsert_fundamentals_stage_b([
                {
                    "symbol": "PLEDGED", "fiscal_year": f"FY{22+i}", "consolidation_type": "CONSOLIDATED",
                    "revenue_cr": 1000.0 * (1.15 ** i), "ebit_cr": 220.0 * (1.15 ** i), "pat_cr": 150.0 * (1.15 ** i),
                    "ocf_cr": 140.0 * (1.15 ** i), "capex_cr": 20.0, "fcf_cr": 120.0, "total_debt_cr": 50.0,
                    "cash_cr": 100.0, "equity_cr": 700.0, "shares_cr": 10.0, "roce_pct": 24.0, "roe_pct": 21.0,
                    "source": "test", "as_of_date": last_dt, "fetched_at": "2026-12-07T09:00:00+00:00",
                }
                for i in range(5)
            ])
            # Store 18% promoter pledge in new shareholding_pledge table -> MUST trigger Gate 2b VETO_PLEDGE
            db.upsert_shareholding([{
                "symbol": "PLEDGED", "as_of_date": last_dt, "promoter_holding_pct": 55.0,
                "promoter_pledge_pct": 18.0, "source": "nse_test", "fetched_at": "2026-12-07T09:00:00+00:00",
            }])

            macro = deepcopy(cfg_base.macro)
            macro["as_of_date"] = last_dt
            test_cfg = SystemConfig(
                thresholds=cfg_base.thresholds, macro=macro, costs=cfg_base.costs,
                holidays=[], sectors=cfg_base.sectors, go_no_go=cfg_base.go_no_go,
            )
            out = run_monthly_or_weekly_pipeline(
                db=db, run_type="monthly", config=test_cfg, snapshots_dir=snap_dir,
                repo_root=ROOT, reference_date=date.fromisoformat(last_dt),
                reference_trading_day=date.fromisoformat(last_dt), run_id_override="test_funnel_001",
            )
            by_sym = {d["symbol"]: d for d in out["decisions"]}
            assert by_sym["BIGPX"]["final_status"] == "NOT_SIZEABLE"
            assert by_sym["PLEDGED"]["final_status"] == "VETO_PLEDGE"
            assert by_sym["PLEDGED"]["failed_gate"] == "GATE_2B_PLEDGE"
            # Gate 3 shortlist excludes BIGPX (NOT_SIZEABLE), PLEDGED (VETO_PLEDGE), and DISTRESSED (missing ROE)
            shortlist_syms = [s["symbol"] for s in out["shortlist"]]
            assert shortlist_syms == ["CLEANCO"]
            # Check explicit gate_funnel in snapshot JSON
            snap_data = yaml.safe_load(Path(out["snapshot"]["snapshot_path"]).read_text(encoding="utf-8"))
            funnel = snap_data["outputs"]["gate_funnel"]
            assert funnel["universe_total"] == 4
            assert funnel["gate1_sizeable_liquid_count"] == 3
            assert funnel["gate3_eligible_pool_count"] == 1
            assert funnel["by_final_status"]["NOT_SIZEABLE"] == 1
            assert funnel["by_final_status"]["VETO_PLEDGE"] == 1


def test_rank_gate3_shortlist_handles_missing_financial_roe_and_caps_ey_spikes():
    cfg = load_system_config(ROOT / "config")
    pool = [
        {"symbol": "FIN_NONE", "sector": "Financial Services", "is_financial": True, "roe_5y_median_pct": None, "roce_5y_median_pct": None, "earnings_yield_pct": None},
        {"symbol": "CYCLICAL_SPIKE", "sector": "Oil Gas & Consumable Fuels", "is_financial": False, "roe_5y_median_pct": 16.0, "roce_5y_median_pct": 16.0, "earnings_yield_pct": 30.0},
        {"symbol": "COMPOUNDER", "sector": "Capital Goods", "is_financial": False, "roe_5y_median_pct": 32.0, "roce_5y_median_pct": 32.0, "earnings_yield_pct": 11.0},
    ]
    ranked = rank_gate3_shortlist(pool, gsec_10y_pct=7.3, sector_scores=cfg.sectors["scores"], thresholds=cfg.thresholds)
    assert len(ranked) == 3
    assert ranked[0]["symbol"] == "COMPOUNDER"
    assert ranked[-1]["symbol"] == "FIN_NONE"


def test_record_agent_judgment_verifies_quotes_and_writes_db(monkeypatch):
    import json
    import record_agent_judgment
    from value_system.llm.pdf_extract import ExtractedDocument

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        docs_dir = tmp_path / "inputs" / "docs" / "TESTCO"
        docs_dir.mkdir(parents=True)
        pdf_path = docs_dir / "annual_report.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n%fake\n")

        db_path = tmp_path / "market.db"
        json_path = tmp_path / "judgments.json"
        exact_quote = "Independent directors comprise 60 percent of the board and zero related party loans exist."
        json_path.write_text(
            json.dumps({
                "governance": {
                    "governance_score": 4.5,
                    "audit_opinion": "UNQUALIFIED",
                    "unscheduled_auditor_resignation_3y": False,
                    "sebi_fraud_or_debarment": False,
                    "rpt_flags": [],
                    "quotes": [{"quote": exact_quote, "source_doc": "annual_report.pdf", "page": 1}],
                }
            }),
            encoding="utf-8",
        )

        monkeypatch.setattr(record_agent_judgment, "ROOT", tmp_path)
        real_cfg = load_system_config(ROOT / "config")
        monkeypatch.setattr(record_agent_judgment, "load_system_config", lambda _p: real_cfg)
        monkeypatch.setattr(
            record_agent_judgment,
            "extract_pdf",
            lambda p, min_chars_per_page=100: ExtractedDocument(
                path=str(p),
                sha256="deadbeef",
                page_count=10,
                total_chars=len(exact_quote) * 10,
                chars_per_page=200.0,
                status="OK",
                extractor="pymupdf",
                sections={},
                full_text=f"Corporate Governance Report\n{exact_quote}\nEnd of section.",
            ),
        )
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "record_agent_judgment.py",
                "--symbol",
                "TESTCO",
                "--run-id",
                "agent_test_001",
                "--json-file",
                str(json_path),
                "--db",
                str(db_path),
            ],
        )

        record_agent_judgment.main()

        with MarketDB(db_path) as db:
            rows = db.conn.execute(
                "SELECT symbol, module, model_name, status, quote_match_rate FROM llm_judgments WHERE run_id = ?",
                ("agent_test_001",),
            ).fetchall()
            assert len(rows) == 1
            assert rows[0]["symbol"] == "TESTCO"
            assert rows[0]["module"] == "governance"
            assert rows[0]["model_name"] == "gemini-interactive-agent"
            assert rows[0]["status"] == "VERIFIED"
            assert rows[0]["quote_match_rate"] == 1.0
