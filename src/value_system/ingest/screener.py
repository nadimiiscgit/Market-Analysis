"""Stage B manual Screener.in Excel/CSV importer & 3% cross-check vs Stage A.

Enforces:
- Consolidated statements only (flags standalone).
- Cross-checks key overlapping metrics (e.g., ROE, D/E) against Stage A within 3% tolerance.
"""
from __future__ import annotations

import csv
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..provenance import ist_today, utc_now_iso


def cross_check_stage_a_vs_b(
    stage_a: Optional[Dict[str, Any]],
    latest_stage_b: Dict[str, Any],
    tolerance: float = 0.03,
) -> Dict[str, Any]:
    """Compare overlapping Stage A (yfinance) vs Stage B (Screener/audited) metrics."""
    if not stage_a:
        return {"status": "NO_STAGE_A_BASELINE", "discrepancies": []}

    discrepancies: List[Dict[str, Any]] = []
    for key in ("roe_pct", "debt_to_equity_x"):
        va = stage_a.get(key)
        vb = latest_stage_b.get(key)
        if va is None or vb is None:
            continue
        va_f, vb_f = float(va), float(vb)
        denom = max(abs(vb_f), 1e-6)
        rel_diff = abs(va_f - vb_f) / denom
        if rel_diff > tolerance:
            discrepancies.append({
                "metric": key,
                "stage_a": va_f,
                "stage_b": vb_f,
                "rel_diff": round(rel_diff, 4),
            })

    return {
        "status": "CROSS_CHECK_MISMATCH" if discrepancies else "CROSS_CHECK_OK",
        "discrepancies": discrepancies,
    }


def load_stage_b_csv(
    csv_path: Path,
    symbol: str,
    as_of_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Load normalized multi-year consolidated Stage B CSV for a single stock.

    Expected columns: fiscal_year, consolidation_type, revenue_cr, ebit_cr, pat_cr,
    ocf_cr, capex_cr, total_debt_cr, cash_cr, equity_cr, shares_cr, roce_pct, roe_pct,
    gnpa_pct, nnpa_pct, car_pct, promoter_pledge_pct.
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Stage B CSV not found: {path}")

    ts = utc_now_iso()
    as_of = as_of_date or str(ist_today())
    rows: List[Dict[str, Any]] = []

    def _f(val: Optional[str]) -> Optional[float]:
        s = (val or "").strip()
        if not s or s.lower() in ("null", "none", "na", "n/a", "-"):
            return None
        return float(s.replace(",", ""))

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for raw in csv.DictReader(f):
            norm = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
            fy = norm.get("fiscal_year")
            if not fy:
                continue
            consol = (norm.get("consolidation_type") or "CONSOLIDATED").upper()
            if consol != "CONSOLIDATED":
                raise ValueError(
                    f"Rule violation for {symbol} {fy}: consolidation_type='{consol}'. Consolidated data required."
                )
            ocf = _f(norm.get("ocf_cr"))
            capex = _f(norm.get("capex_cr"))
            fcf = _f(norm.get("fcf_cr"))
            if fcf is None and ocf is not None and capex is not None:
                fcf = round(ocf - abs(capex), 2)

            rows.append({
                "symbol": symbol.upper(),
                "fiscal_year": fy,
                "consolidation_type": consol,
                "revenue_cr": _f(norm.get("revenue_cr")),
                "ebit_cr": _f(norm.get("ebit_cr")),
                "pat_cr": _f(norm.get("pat_cr")),
                "ocf_cr": ocf,
                "capex_cr": capex,
                "fcf_cr": fcf,
                "total_debt_cr": _f(norm.get("total_debt_cr")),
                "cash_cr": _f(norm.get("cash_cr")),
                "equity_cr": _f(norm.get("equity_cr")),
                "shares_cr": _f(norm.get("shares_cr")),
                "roce_pct": _f(norm.get("roce_pct")),
                "roe_pct": _f(norm.get("roe_pct")),
                "gnpa_pct": _f(norm.get("gnpa_pct")),
                "nnpa_pct": _f(norm.get("nnpa_pct")),
                "car_pct": _f(norm.get("car_pct")),
                "promoter_pledge_pct": _f(norm.get("promoter_pledge_pct")),
                "cross_check_status": "UNCHECKED",
                "source": f"Stage B Screener/Filing CSV ({path.name})",
                "as_of_date": as_of,
                "fetched_at": ts,
            })
    return rows


def summarize_stage_b_5y(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Derive 5-year median ROCE/ROE, 5Y Sales CAGR, 5Y OCF/PAT, EBIT margins & balance sheet."""
    ordered = sorted(rows, key=lambda r: str(r["fiscal_year"]))
    last5 = ordered[-5:] if len(ordered) >= 5 else ordered
    if not last5:
        return {}

    latest = ordered[-1]
    roces = [float(r["roce_pct"]) for r in last5 if r.get("roce_pct") is not None]
    roes = [float(r["roe_pct"]) for r in last5 if r.get("roe_pct") is not None]
    ebit_margins = [
        float(r["ebit_cr"]) / float(r["revenue_cr"])
        for r in last5
        if r.get("ebit_cr") is not None and r.get("revenue_cr") and float(r["revenue_cr"]) > 0
    ]

    sales_cagr_5y_pct: Optional[float] = None
    revs = [float(r["revenue_cr"]) for r in ordered if r.get("revenue_cr") and float(r["revenue_cr"]) > 0]
    if len(revs) >= 6:
        sales_cagr_5y_pct = round(((revs[-1] / revs[-6]) ** (1.0 / 5.0) - 1.0) * 100.0, 2)
    elif len(revs) >= 2:
        span = len(revs) - 1
        sales_cagr_5y_pct = round(((revs[-1] / revs[0]) ** (1.0 / span) - 1.0) * 100.0, 2)

    ocf_vals = [float(r["ocf_cr"]) for r in last5 if r.get("ocf_cr") is not None]
    pat_vals = [float(r["pat_cr"]) for r in last5 if r.get("pat_cr") is not None]
    ocf_to_pat_5y: Optional[float] = None
    if len(ocf_vals) == len(last5) and len(pat_vals) == len(last5) and sum(pat_vals) > 0:
        ocf_to_pat_5y = round(sum(ocf_vals) / sum(pat_vals), 3)

    de_x: Optional[float] = None
    if latest.get("total_debt_cr") is not None and latest.get("equity_cr") and float(latest["equity_cr"]) > 0:
        de_x = round(float(latest["total_debt_cr"]) / float(latest["equity_cr"]), 4)

    bvps: Optional[float] = None
    if latest.get("equity_cr") is not None and latest.get("shares_cr") and float(latest["shares_cr"]) > 0:
        bvps = round(float(latest["equity_cr"]) / float(latest["shares_cr"]), 2)

    # Reinvestment rate proxy: 5Y sum(capex) / sum(NOPAT approx 0.75*EBIT)
    reinv_rate = 0.35
    capex_vals = [abs(float(r["capex_cr"])) for r in last5 if r.get("capex_cr") is not None]
    ebit_vals = [float(r["ebit_cr"]) for r in last5 if r.get("ebit_cr") is not None]
    if capex_vals and ebit_vals and sum(ebit_vals) > 0:
        nopat_sum = sum(ebit_vals) * 0.7483
        reinv_rate = max(0.05, min(0.85, sum(capex_vals) / nopat_sum))

    return {
        "latest_fy": latest["fiscal_year"],
        "roce_5y_median_pct": round(statistics.median(roces), 2) if roces else None,
        "roe_5y_median_pct": round(statistics.median(roes), 2) if roes else None,
        "debt_to_equity_x": de_x,
        "sales_cagr_5y_pct": sales_cagr_5y_pct,
        "ocf_to_pat_5y": ocf_to_pat_5y,
        "ebit_margins_5y": ebit_margins,
        "revenue_cr": latest.get("revenue_cr"),
        "pat_cr": latest.get("pat_cr"),
        "total_debt_cr": latest.get("total_debt_cr"),
        "cash_cr": latest.get("cash_cr"),
        "equity_cr": latest.get("equity_cr"),
        "shares_cr": latest.get("shares_cr"),
        "bvps": bvps,
        "reinvestment_rate": round(reinv_rate, 3),
        "gnpa_pct": latest.get("gnpa_pct"),
        "nnpa_pct": latest.get("nnpa_pct"),
        "car_pct": latest.get("car_pct"),
        "promoter_pledge_pct": latest.get("promoter_pledge_pct"),
    }
