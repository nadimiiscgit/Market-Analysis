"""Unit tests covering all 7 ingest modules (universe, prices, tri, macro, screener, shareholding, filings)."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from value_system.ingest.filings import (
    classify_filing,
    download_document,
    is_allowed_exchange_url,
    parse_nse_announcements_json,
    parse_nse_annual_reports_json,
)
from value_system.ingest.macro import parse_rbi_rates_html
from value_system.ingest.prices import parse_nse_bhavcopy_csv
from value_system.ingest.screener import cross_check_stage_a_vs_b, load_stage_b_csv, summarize_stage_b_5y
from value_system.ingest.shareholding import load_shareholding_csv, parse_nse_shareholding_json
from value_system.ingest.tri import parse_amfi_nav_all
from value_system.ingest.universe import infer_is_financial, load_universe_csv


def test_universe_loader_and_financial_inference(tmp_path: Path):
    csv_file = tmp_path / "sample_universe.csv"
    csv_file.write_text(
        "Symbol,Company Name,Industry,ISIN Code\n"
        "ICICIBANK,ICICI Bank Ltd.,Financial Services,INE090A01021\n"
        "POLYCAB,Polycab India Ltd.,Capital Goods,INE455K01017\n",
        encoding="utf-8",
    )
    rows = load_universe_csv(csv_file)
    assert len(rows) == 2
    by_sym = {r["symbol"]: r for r in rows}
    assert by_sym["ICICIBANK"]["is_financial"] is True
    assert by_sym["POLYCAB"]["is_financial"] is False
    assert infer_is_financial("Banking") is True
    assert infer_is_financial("Capital Goods") is False
    assert infer_is_financial("Capital Goods", explicit="true") is True


def test_parse_nse_bhavcopy_csv():
    csv_text = (
        "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol,TtlTrfVal\n"
        "2026-12-07,POLYCAB,EQ,7250,7350,7200,7309.0,500000,3654500000\n"
        "2026-12-07,BOND1,N1,1000,1000,1000,1000,100,100000\n"
    )
    rows = parse_nse_bhavcopy_csv(csv_text, symbols_filter={"POLYCAB"})
    assert len(rows) == 1
    assert rows[0]["symbol"] == "POLYCAB"
    assert rows[0]["close"] == 7309.0
    assert rows[0]["traded_value_cr"] == 365.45


def test_parse_amfi_nav_all_excludes_factor_funds():
    sample = (
        "147625;INF247L01999;;Motilal Oswal Nifty 500 Index Fund;Direct Plan;Growth;28.1655;04-Dec-2026\n"
        "151111;INF000000001;;Axis Nifty 500 Momentum 50 Index Fund;Direct Plan;Growth;14.50;04-Dec-2026\n"
        "147626;INF247L01998;;Motilal Oswal Nifty 500 Index Fund;Regular Plan;Growth;26.10;04-Dec-2026\n"
    )
    parsed = parse_amfi_nav_all(sample)
    assert parsed is not None
    assert parsed["scheme_code"] == "147625"
    assert parsed["tri_value"] == 28.1655
    assert parsed["trade_date"] == "2026-12-04"


def test_parse_rbi_rates_html_selects_closest_10y_gsec():
    html = """
    <html><body>
      <p>Website last updated date: Dec 07, 2026</p>
      <table>
        <tr><td>Policy Repo Rate</td><td>6.00%</td></tr>
        <tr><td>7.10% GS 2029</td><td>6.8500%</td></tr>
        <tr><td>6.94% GS 2036</td><td>7.3019%</td></tr>
        <tr><td>7.30% GS 2053</td><td>7.4500%</td></tr>
      </table>
    </body></html>
    """
    parsed = parse_rbi_rates_html(html)
    assert parsed["as_of_date"] == "2026-12-07"
    assert parsed["rbi_repo_rate_pct"] == 6.0
    assert parsed["india_10y_gsec_yield_pct"] == 7.3019
    assert "2036" in (parsed["gsec_security_label"] or "")


def test_screener_stage_b_loader_and_cross_check(tmp_path: Path):
    csv_path = tmp_path / "POLYCAB.csv"
    csv_path.write_text(
        "fiscal_year,consolidation_type,revenue_cr,ebit_cr,pat_cr,ocf_cr,capex_cr,total_debt_cr,cash_cr,equity_cr,shares_cr,roce_pct,roe_pct,promoter_pledge_pct\n"
        "FY21,CONSOLIDATED,8926,1100,886,1200,200,200,500,4700,14.9,22.0,19.0,0.0\n"
        "FY22,CONSOLIDATED,12204,1250,917,512,500,83,400,5544,14.9,21.0,17.5,0.0\n"
        "FY23,CONSOLIDATED,14108,1760,1282,1428,458,155,700,6631,15.0,26.0,21.0,0.0\n"
        "FY24,CONSOLIDATED,18039,2400,1803,1296,858,90,900,8187,15.0,29.0,24.0,0.0\n"
        "FY25,CONSOLIDATED,22408,2950,2046,1900,950,100,1100,9800,15.0,30.0,22.5,0.0\n"
        "FY26,CONSOLIDATED,25000,3300,2300,2200,900,110,1300,11500,15.0,29.5,21.5,0.0\n",
        encoding="utf-8",
    )
    rows = load_stage_b_csv(csv_path, symbol="POLYCAB")
    assert len(rows) == 6
    summary = summarize_stage_b_5y(rows)
    assert summary["latest_fy"] == "FY26"
    assert summary["roce_5y_median_pct"] == 29.0
    assert summary["sales_cagr_5y_pct"] > 20.0
    assert summary["ocf_to_pat_5y"] > 0.85

    ok = cross_check_stage_a_vs_b({"roe_pct": 21.8}, rows[-1], tolerance=0.03)
    assert ok["status"] == "CROSS_CHECK_OK"
    mismatch = cross_check_stage_a_vs_b({"roe_pct": 30.0}, rows[-1], tolerance=0.03)
    assert mismatch["status"] == "CROSS_CHECK_MISMATCH"


def test_screener_rejects_standalone(tmp_path: Path):
    csv_path = tmp_path / "BAD.csv"
    csv_path.write_text(
        "fiscal_year,consolidation_type,revenue_cr\nFY26,STANDALONE,1000\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Consolidated data required"):
        load_stage_b_csv(csv_path, symbol="BAD")


def test_shareholding_parser_never_fabricates_zero_pledge():
    # Missing pledge field for promoter-led company must remain None
    rec_missing = parse_nse_shareholding_json(
        [{"date": "30-Sep-2026", "pr_and_prgrp": "63.15", "public_val": "36.85"}],
        symbol="POLYCAB",
    )
    assert rec_missing is not None
    assert rec_missing["promoter_holding_pct"] == 63.15
    assert rec_missing["promoter_pledge_pct"] is None

    # Widely held bank with 0% promoter holding structurally has 0.0% promoter pledge
    rec_bank = parse_nse_shareholding_json(
        [{"date": "30-Sep-2026", "pr_and_prgrp": "0.00", "public_val": "100.00"}],
        symbol="ICICIBANK",
    )
    assert rec_bank is not None
    assert rec_bank["promoter_pledge_pct"] == 0.0

    # Explicit pledge % picks newest quarter
    rec_pledged = parse_nse_shareholding_json(
        [
            {"date": "30-Jun-2026", "pr_and_prgrp": "50.0", "per_of_shares_pledged": "5.0"},
            {"date": "30-Sep-2026", "pr_and_prgrp": "50.0", "per_of_shares_pledged": "14.5"},
        ],
        symbol="TESTCO",
    )
    assert rec_pledged is not None
    assert rec_pledged["as_of_date"] == "2026-09-30"
    assert rec_pledged["promoter_pledge_pct"] == 14.5


def test_shareholding_csv_fallback(tmp_path: Path):
    csv_file = tmp_path / "shareholding.csv"
    csv_file.write_text(
        "symbol,as_of_date,promoter_holding_pct,promoter_pledge_pct,fii_pct,dii_pct\n"
        "POLYCAB,2026-09-30,63.15,0.0,12.1,8.5\n",
        encoding="utf-8",
    )
    rows = load_shareholding_csv(csv_file)
    assert len(rows) == 1
    assert rows[0]["symbol"] == "POLYCAB"
    assert rows[0]["promoter_pledge_pct"] == 0.0


def test_filings_classification_and_parsing():
    from value_system.ingest.shareholding import NSE_HOME_URL

    cat_ar, rf_ar = classify_filing("Annual Report FY25-26")
    assert cat_ar == "ANNUAL_REPORT" and rf_ar is False

    cat_cc, rf_cc = classify_filing("Earnings Call Transcript Q2 FY27")
    assert cat_cc == "CONCALL_TRANSCRIPT" and rf_cc is False

    cat_gov, rf_gov = classify_filing("Resignation of Statutory Auditor under Reg 30")
    assert cat_gov == "GOVERNANCE_ALERT" and rf_gov is True

    ann_rows = parse_nse_announcements_json(
        [
            {
                "desc": "Earnings Call Transcript Q2 FY27",
                "an_dt": "05-Nov-2026 17:30:00",
                "attchmntFile": f"{NSE_HOME_URL}/corporate/POLYCAB_concall.pdf",
            },
            {
                "desc": "SEBI Show Cause Notice Received",
                "an_dt": "06-Nov-2026 10:00:00",
                "attchmntFile": f"{NSE_HOME_URL}/corporate/POLYCAB_notice.pdf",
            },
        ],
        symbol="POLYCAB",
    )
    assert len(ann_rows) == 2
    assert ann_rows[0]["category"] == "CONCALL_TRANSCRIPT"
    assert ann_rows[0]["red_flag"] == 0
    assert ann_rows[1]["category"] == "GOVERNANCE_ALERT"
    assert ann_rows[1]["red_flag"] == 1

    ar_rows = parse_nse_annual_reports_json(
        {
            "data": [
                {
                    "fromYr": "2025",
                    "toYr": "2026",
                    "broadcast_dttm": "15-Jul-2026 12:00:00",
                    "fileName": f"{NSE_HOME_URL}/annual_reports/AR_2026.pdf",
                }
            ]
        },
        symbol="POLYCAB",
    )
    assert len(ar_rows) == 1
    assert ar_rows[0]["category"] == "ANNUAL_REPORT"
    assert ar_rows[0]["filing_date"] == "2026-07-15"


def test_filings_exchange_url_guard_and_pdf_archiver(tmp_path: Path):
    from value_system.ingest.shareholding import NSE_HOME_URL

    valid_pdf_url = f"{NSE_HOME_URL}/annual_reports/AR_2026.pdf"
    http_pdf_url = valid_pdf_url.replace("https://", "http://")

    assert is_allowed_exchange_url(valid_pdf_url) is True
    assert is_allowed_exchange_url(http_pdf_url) is False
    assert is_allowed_exchange_url("https://example.com/file.pdf") is False

    # Disallowed host rejected without making any request
    entry_bad, err_bad = download_document(
        url="https://example.com/file.pdf",
        docs_root=tmp_path,
        symbol="POLYCAB",
        category="ANNUAL_REPORT",
        filing_date="2026-07-15",
    )
    assert entry_bad is None
    assert "Disallowed document host" in (err_bad or "")

    # Valid NSE PDF archived with SHA-256 and manifest.json
    mock_sess = MagicMock()
    mock_sess.headers = {}
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
    mock_sess.get.return_value = mock_resp

    entry, err = download_document(
        url=valid_pdf_url,
        docs_root=tmp_path,
        symbol="POLYCAB",
        category="ANNUAL_REPORT",
        filing_date="2026-07-15",
        session=mock_sess,
    )
    assert err is None
    assert entry is not None
    saved = Path(entry["local_path"])
    assert saved.exists()
    assert saved.suffix == ".pdf"
    manifest = json.loads((tmp_path / "POLYCAB" / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) == 1
    assert manifest[0]["sha256"] == entry["sha256"]

    # Non-PDF response rejected cleanly
    mock_resp.content = b"<html>Access Denied</html>"
    entry_html, err_html = download_document(
        url=valid_pdf_url,
        docs_root=tmp_path,
        symbol="POLYCAB",
        category="ANNUAL_REPORT",
        filing_date="2026-07-15",
        session=mock_sess,
    )
    assert entry_html is None
    assert "valid PDF" in (err_html or "")


def test_shareholding_xbrl_pledge_xml_parser():
    from value_system.ingest.shareholding import parse_nse_xbrl_pledge_xml

    xml_zero = (
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance">'
        '<WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged>false</WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged>'
        '<WhetherAnySharesHeldByPromotersAreEncumberedUnderPledgedForPromoterAndPromoterGroup>false</WhetherAnySharesHeldByPromotersAreEncumberedUnderPledgedForPromoterAndPromoterGroup>'
        '</xbrli:xbrl>'
    )
    assert parse_nse_xbrl_pledge_xml(xml_zero) == 0.0

    xml_pledged = (
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance">'
        '<WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged>true</WhetherAnySharesHeldByPromotersAreEncumberedUnderPledged>'
        '<ShareholdingAsAPercentageOfPromoterSharesPledgedOrEncumbered>12.45</ShareholdingAsAPercentageOfPromoterSharesPledgedOrEncumbered>'
        '</xbrli:xbrl>'
    )
    assert parse_nse_xbrl_pledge_xml(xml_pledged) == 12.45
    assert parse_nse_xbrl_pledge_xml("not xml") is None

