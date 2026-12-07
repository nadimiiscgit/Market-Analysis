"""Unit tests for autonomous macro refresh and Gmail bridge formatting."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from value_system.ingest.macro import parse_rbi_rates_html
import send_digest_email as sde


def test_parse_rbi_rates_html_extracts_repo_gsec_and_date():
    html = """
    <html><body>
      <table>
        <tr><td>Policy Repo Rate</td><td>: 6.00%</td></tr>
        <tr><td>Fixed Reverse Repo Rate</td><td>: 3.35%</td></tr>
        <tr><td>6.20% GS 2029</td><td>: 7.0014% #</td></tr>
        <tr><td>6.53% GS 2031</td><td>: 7.1720% #</td></tr>
        <tr><td>6.94% GS 2036</td><td>: 7.3019% #</td></tr>
        <tr><td>7.06% GS 2041</td><td>: 7.4865% #</td></tr>
      </table>
      <div>Website last updated date: Dec 07, 2026</div>
    </body></html>
    """
    parsed = parse_rbi_rates_html(html, fetched_at="2026-12-07T14:00:00+00:00")
    assert parsed["rbi_repo_rate_pct"] == 6.0
    assert parsed["india_10y_gsec_yield_pct"] == 7.3019
    assert parsed["gsec_security_label"] == "6.94% GS 2036"
    assert parsed["as_of_date"] == "2026-12-07"


def test_digest_email_builders_format_cleanly():
    weekly = sde.build_weekly_body(
        {
            "generated_at": "2026-12-07T12:00:00+00:00",
            "code_commit": "abcdef1234567890",
            "benchmark_tri": {"tri_value": 28.16, "trade_date": "2026-12-04", "source": "AMFI"},
            "stocks": [{"symbol": "POLYCAB", "status": "OK", "last_bar_date": "2026-12-04", "close": 7349.0}],
        },
        {"run": "OK"},
    )
    assert "POLYCAB" in weekly
    assert "28.16" in weekly

    monthly = sde.build_monthly_body({
        "run_id": "monthly_20261207T120000Z",
        "as_of_date": "2026-12-07",
        "gate0_status": "PASS",
        "execution_mode": "PAPER_ONLY",
        "code_commit": "abcdef1234",
        "outputs": {
            "gate0": {"reasons": []},
            "portfolio_plan": {"action": "NO_BUY_CASH_DEFAULT"},
            "shortlist": [{"gate3_rank": 1, "symbol": "POLYCAB", "sector": "Electrical Equipment", "gate3_rank_score": 2.5, "ey_minus_gsec_pct": -4.0}],
            "decisions": [{"symbol": "POLYCAB", "final_status": "HOLD_PENDING_VERIFICATION", "failed_gate": "GATE_2B_PLEDGE", "veto_reason": None, "flags": []}],
            "qualified_candidates": [],
        },
    })
    assert "NO_BUY_CASH_DEFAULT" in monthly
    assert "HOLD_PENDING_VERIFICATION" in monthly


def test_gate0_tri_uses_trading_days_over_weekend():
    from datetime import date, datetime, timezone
    from value_system.config import load_system_config
    from value_system.gates import evaluate_gate0_freshness

    cfg = load_system_config(ROOT / "config")
    # Monday Dec 7, 2026 19:27 IST (13:57 UTC): Friday Dec 4 AMFI NAV is 1 trading day old -> PASS
    ref_mon_eve = datetime(2026, 12, 7, 13, 57, tzinfo=timezone.utc)
    ok = evaluate_gate0_freshness(
        price_dates_by_symbol={"POLYCAB": "2026-12-07"},
        tri_as_of_date="2026-12-04",
        macro_as_of_date="2026-12-07",
        thresholds=cfg.thresholds,
        holidays=cfg.holidays,
        reference_dt_utc=ref_mon_eve,
        reference_date=date(2026, 12, 7),
    )
    assert ok.status == "PASS"
    assert ok.metrics["tri_age_trading_days"] == 1

    # 3 trading days stale (Tuesday Dec 2 -> Monday Dec 7 = 3 TD) -> BLOCKED_STALE
    stale = evaluate_gate0_freshness(
        price_dates_by_symbol={"POLYCAB": "2026-12-07"},
        tri_as_of_date="2026-12-02",
        macro_as_of_date="2026-12-07",
        thresholds=cfg.thresholds,
        holidays=cfg.holidays,
        reference_dt_utc=ref_mon_eve,
        reference_date=date(2026, 12, 7),
    )
    assert stale.status == "BLOCKED_STALE"
    assert stale.binding_veto is True

