"""Fetch and parse Screener.in consolidated financial tables into Stage B CSV format.

Outputs `inputs/screener/<SYMBOL>.csv` matching `TEMPLATE_CONSOLIDATED.csv`
(CONSOLIDATED only, 5Y-10Y fiscal years) so Gate 2/6 deterministic DCF and
ratios run without manual CSV exports.
"""
from __future__ import annotations

import csv
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

from .prices import fetch_yfinance_annual_stage_b

SCREENER_BASE = "https://www.screener.in/company/{symbol}/consolidated/"
SCREENER_SCHEDULES = (
    "https://www.screener.in/api/company/{company_id}/schedules/"
    "?parent=Other+Assets&section=balance-sheet&consolidated="
)
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

CSV_COLUMNS = [
    "fiscal_year",
    "consolidation_type",
    "revenue_cr",
    "ebit_cr",
    "pat_cr",
    "ocf_cr",
    "capex_cr",
    "total_debt_cr",
    "cash_cr",
    "equity_cr",
    "shares_cr",
    "roce_pct",
    "roe_pct",
    "gnpa_pct",
    "nnpa_pct",
    "car_pct",
    "promoter_pledge_pct",
]


def _clean_num(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "--", "N/A", "NA"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _col_to_fy(col_header: str) -> Optional[str]:
    """Convert 'Mar 2026' -> 'FY26'. Returns None for TTM or non-March periods."""
    m = re.match(r"^Mar\s+(\d{4})$", col_header.strip())
    if not m:
        return None
    return f"FY{m.group(1)[-2:]}"


def _extract_table(soup: BeautifulSoup, section_id: str) -> Tuple[List[str], Dict[str, Dict[str, Optional[float]]]]:
    sec = soup.find("section", id=section_id)
    if not sec:
        return [], {}
    tbl = sec.find("table")
    if not tbl:
        return [], {}
    headers = [th.get_text(strip=True) for th in tbl.find_all("th")]
    col_names = headers[1:]
    data: Dict[str, Dict[str, Optional[float]]] = {}
    tbody = tbl.find("tbody")
    if not tbody:
        return col_names, data
    for tr in tbody.find_all("tr"):
        cells = [td.get_text(strip=True) for td in tr.find_all("td")]
        if not cells:
            continue
        label = cells[0].rstrip("+").strip()
        row_map: Dict[str, Optional[float]] = {}
        for idx, col in enumerate(col_names):
            if idx + 1 < len(cells):
                row_map[col] = _clean_num(cells[idx + 1])
        data[label] = row_map
    return col_names, data


def _find_row(table: Dict[str, Dict[str, Optional[float]]], *prefixes: str) -> Dict[str, Optional[float]]:
    for pref in prefixes:
        if pref in table:
            return table[pref]
    for k, v in table.items():
        kl = k.lower()
        for pref in prefixes:
            if kl.startswith(pref.lower()):
                return v
    return {}


def parse_screener_consolidated_html(
    html: str,
    cash_equivalents_by_col: Optional[Dict[str, Any]] = None,
    max_years: int = 10,
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """Parse Screener consolidated HTML into (company_id, list of Stage B rows)."""
    soup = BeautifulSoup(html, "html.parser")
    m = re.search(r'data-company-id="(\d+)"', html)
    company_id = m.group(1) if m else None

    pl_cols, pl = _extract_table(soup, "profit-loss")
    bs_cols, bs = _extract_table(soup, "balance-sheet")
    cf_cols, cf = _extract_table(soup, "cash-flow")
    rat_cols, rat = _extract_table(soup, "ratios")

    if not pl_cols or not bs_cols:
        return company_id, []

    # Common annual March columns present in P&L and Balance Sheet
    bs_set = set(bs_cols)
    mar_cols = [c for c in pl_cols if _col_to_fy(c) and c in bs_set]
    if max_years > 0:
        mar_cols = mar_cols[-max_years:]

    sales_row = _find_row(pl, "Sales", "Revenue")
    op_row = _find_row(pl, "Operating Profit", "Financing Profit")
    dep_row = _find_row(pl, "Depreciation")
    pat_row = _find_row(pl, "Net Profit")
    eps_row = _find_row(pl, "EPS in Rs")

    eq_cap_row = _find_row(bs, "Equity Capital")
    res_row = _find_row(bs, "Reserves")
    debt_row = _find_row(bs, "Borrowings")

    ocf_row = _find_row(cf, "Cash from Operating Activity")
    fcf_row = _find_row(cf, "Free Cash Flow")

    roce_row = _find_row(rat, "ROCE %", "ROCE")
    roe_row = _find_row(rat, "ROE %", "ROE")

    cash_map = cash_equivalents_by_col or {}
    rows: List[Dict[str, Any]] = []

    for col in mar_cols:
        fy = _col_to_fy(col)
        rev = sales_row.get(col)
        pat = pat_row.get(col)
        eq_cap = eq_cap_row.get(col)
        res = res_row.get(col)
        if rev is None or pat is None or eq_cap is None or res is None:
            continue

        equity_cr = round(eq_cap + res, 2)
        op_prof = op_row.get(col)
        dep = dep_row.get(col) or 0.0
        ebit_cr = round(op_prof - dep, 2) if op_prof is not None else None

        ocf_cr = ocf_row.get(col)
        fcf_cr = fcf_row.get(col)
        if ocf_cr is not None and fcf_cr is not None:
            capex_cr: Optional[float] = round(max(0.0, ocf_cr - fcf_cr), 2)
        else:
            capex_cr = 0.0 if ocf_cr is not None else None

        debt_cr = debt_row.get(col)
        cash_cr = _clean_num(cash_map.get(col))
        if cash_cr is None:
            cash_cr = 0.0

        eps = eps_row.get(col)
        shares_cr = round(pat / eps, 4) if (eps is not None and eps != 0) else None
        roce_pct = roce_row.get(col)
        roe_pct = roe_row.get(col)
        if roe_pct is None and equity_cr > 0:
            roe_pct = round((pat / equity_cr) * 100.0, 2)

        rows.append({
            "fiscal_year": fy,
            "consolidation_type": "CONSOLIDATED",
            "revenue_cr": rev,
            "ebit_cr": ebit_cr if ebit_cr is not None else "",
            "pat_cr": pat,
            "ocf_cr": ocf_cr if ocf_cr is not None else "",
            "capex_cr": capex_cr if capex_cr is not None else "",
            "total_debt_cr": debt_cr if debt_cr is not None else 0.0,
            "cash_cr": cash_cr,
            "equity_cr": equity_cr,
            "shares_cr": shares_cr if shares_cr is not None else "",
            "roce_pct": roce_pct if roce_pct is not None else "",
            "roe_pct": roe_pct if roe_pct is not None else "",
            "gnpa_pct": "",
            "nnpa_pct": "",
            "car_pct": "",
            "promoter_pledge_pct": "",
        })

    return company_id, rows


def fetch_screener_consolidated_csv(
    symbol: str,
    out_dir: Path,
    session: Optional[requests.Session] = None,
    max_years: int = 10,
) -> Tuple[Optional[Path], int, Optional[str]]:
    """Fetch Screener consolidated page + cash schedule and write `<SYMBOL>.csv`."""
    from urllib.parse import quote

    sym = symbol.strip().upper()
    qsym = quote(sym, safe="")
    sess = session or requests.Session()
    urls = [
        SCREENER_BASE.format(symbol=qsym),
        f"https://www.screener.in/company/{qsym}/",
    ]
    try:
        html_text = ""
        company_id = None
        rows: List[Dict[str, Any]] = []
        used_consolidated = True
        last_err = ""
        for idx, url in enumerate(urls):
            resp = None
            for attempt in range(3):
                try:
                    r = sess.get(url, headers=HEADERS, timeout=20)
                except requests.RequestException as exc:
                    last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                    resp = None
                    break
                if r.status_code == 429:
                    time.sleep(2.0 * (2 ** attempt))
                    continue
                resp = r
                break
            if resp is None:
                if not last_err:
                    last_err = f"HTTP 429 rate-limited from {url}"
                continue
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code} from {url}"
                continue
            cid, parsed = parse_screener_consolidated_html(resp.text, max_years=max_years)
            if parsed:
                html_text = resp.text
                company_id = cid
                rows = parsed
                used_consolidated = (idx == 0)
                break
            last_err = f"No annual rows parsed from {url}"

        # Multi-source fallback: if Screener failed or returned < 4 annual rows, supplement from yfinance
        if len(rows) < 4:
            try:
                yf_rows = fetch_yfinance_annual_stage_b(sym)
                if len(yf_rows) > len(rows):
                    rows = [
                        {
                            "fiscal_year": yr["fiscal_year"],
                            "consolidation_type": "CONSOLIDATED",
                            "revenue_cr": yr["revenue_cr"] if yr["revenue_cr"] is not None else "",
                            "ebit_cr": yr["ebit_cr"] if yr["ebit_cr"] is not None else "",
                            "pat_cr": yr["pat_cr"] if yr["pat_cr"] is not None else "",
                            "ocf_cr": yr["ocf_cr"] if yr["ocf_cr"] is not None else "",
                            "capex_cr": yr["capex_cr"] if yr["capex_cr"] is not None else "",
                            "total_debt_cr": yr["total_debt_cr"] if yr["total_debt_cr"] is not None else 0.0,
                            "cash_cr": yr["cash_cr"] if yr["cash_cr"] is not None else 0.0,
                            "equity_cr": yr["equity_cr"] if yr["equity_cr"] is not None else "",
                            "shares_cr": yr["shares_cr"] if yr["shares_cr"] is not None else "",
                            "roce_pct": yr["roce_pct"] if yr["roce_pct"] is not None else "",
                            "roe_pct": yr["roe_pct"] if yr["roe_pct"] is not None else "",
                            "gnpa_pct": "",
                            "nnpa_pct": "",
                            "car_pct": "",
                            "promoter_pledge_pct": "",
                        }
                        for yr in yf_rows
                        if yr.get("revenue_cr") is not None and yr.get("pat_cr") is not None and yr.get("equity_cr") is not None
                    ]
                    if rows:
                        html_text = ""
            except Exception:
                pass

        if not rows:
            return None, 0, last_err or f"No consolidated annual rows parsed for {sym}"

        cash_map: Dict[str, Any] = {}
        if html_text and company_id:
            try:
                sched_url = SCREENER_SCHEDULES.format(company_id=company_id)
                if not used_consolidated:
                    sched_url = sched_url.replace("&consolidated=", "")
                sr = sess.get(sched_url, headers=HEADERS, timeout=15)
                if sr.status_code == 200:
                    sdata = sr.json()
                    cash_map = sdata.get("Cash Equivalents") or sdata.get("Cash & Bank") or {}
            except Exception:
                pass

        if html_text:
            _, rows = parse_screener_consolidated_html(html_text, cash_equivalents_by_col=cash_map, max_years=max_years)
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_sym = re.sub(r"[^A-Z0-9_-]", "", sym)
        out_path = out_dir / f"{safe_sym}.csv"
        with out_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        return out_path, len(rows), None
    except Exception as exc:
        return None, 0, f"{type(exc).__name__}: {exc}"
