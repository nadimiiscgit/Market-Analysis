"""Deterministic Semi-Annual Sector Scoring Engine (April & October cadence).

Implements Execution Architecture v2 sector scoring formula:
  - 30% Sector Median ROCE (or ROE for Financial Services / Banks)
  - 25% 3-Year Sector Median Profit/Sales Growth
  - 25% Sector P/E Valuation relative to 5-Year Historical Median P/E (lower = better)
  - 20% Structural Tailwind Score (1.0 to 5.0; neutral 3.0 if no sourced LLM tailwind provided)

Output scale: 1.0 (structural headwind) to 5.0 (strong secular tailwind), neutral = 3.0.
Consumed directly by Gate 3 shortlist ranking (`rank_gate3_shortlist`).
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from statistics import median
from typing import Any, Dict, Iterable, List, Optional

import yaml

from .provenance import ist_today, utc_now_iso


def _clamp(value: float, lo: float = 1.0, hi: float = 5.0) -> float:
    return max(lo, min(hi, float(value)))


def score_roce_component(median_roce_or_roe_pct: Optional[float]) -> float:
    """Map sector median ROCE/ROE (%) onto 1.0-5.0 scale (8% -> 1.0, 28%+ -> 5.0)."""
    if median_roce_or_roe_pct is None:
        return 3.0
    return _clamp(1.0 + (float(median_roce_or_roe_pct) - 8.0) * (4.0 / 20.0))


def score_growth_component(median_growth_3y_pct: Optional[float]) -> float:
    """Map 3Y sector median growth (%) onto 1.0-5.0 scale (0% -> 1.0, 20%+ -> 5.0)."""
    if median_growth_3y_pct is None:
        return 3.0
    return _clamp(1.0 + float(median_growth_3y_pct) * (4.0 / 20.0))


def score_valuation_component(
    current_median_pe: Optional[float],
    hist_5y_median_pe: Optional[float],
) -> float:
    """Map current sector P/E vs 5Y median P/E onto 1.0-5.0 scale.

    Ratio 0.70 (30% discount) -> 5.0; Ratio 1.00 (at median) -> 3.0; Ratio 1.30+ (30% premium) -> 1.0.
    """
    if current_median_pe is None or hist_5y_median_pe is None or hist_5y_median_pe <= 0 or current_median_pe <= 0:
        return 3.0
    ratio = float(current_median_pe) / float(hist_5y_median_pe)
    return _clamp(3.0 + (1.0 - ratio) * (2.0 / 0.30))


def compute_sector_scores(
    stock_records: Iterable[Dict[str, Any]],
    hist_sector_pe_medians: Optional[Dict[str, float]] = None,
    tailwind_scores: Optional[Dict[str, float]] = None,
    min_stocks_per_sector: int = 1,
) -> Dict[str, Any]:
    """Compute deterministic 1.0-5.0 sector scores from universe stock metrics.

    Each item in `stock_records` may include:
      `sector`, `is_financial`, `roce_pct`, `roe_pct`, `growth_3y_pct`, `trailing_pe`.
    """
    hist_pe = hist_sector_pe_medians or {}
    tailwinds = tailwind_scores or {}

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for rec in stock_records:
        sec = str(rec.get("sector") or "Default").strip() or "Default"
        buckets.setdefault(sec, []).append(rec)

    scores: Dict[str, float] = {}
    breakdown: Dict[str, Dict[str, Any]] = {}

    for sec, rows in sorted(buckets.items()):
        if len(rows) < min_stocks_per_sector:
            continue

        quality_vals = [
            float(r["roe_pct"] if r.get("is_financial") else (r.get("roce_pct") or r.get("roe_pct")))
            for r in rows
            if (r.get("roe_pct") if r.get("is_financial") else (r.get("roce_pct") or r.get("roe_pct"))) is not None
        ]
        growth_vals = [float(r["growth_3y_pct"]) for r in rows if r.get("growth_3y_pct") is not None]
        pe_vals = [float(r["trailing_pe"]) for r in rows if r.get("trailing_pe") is not None and float(r["trailing_pe"]) > 0]

        med_q = round(median(quality_vals), 2) if quality_vals else None
        med_g = round(median(growth_vals), 2) if growth_vals else None
        med_pe = round(median(pe_vals), 2) if pe_vals else None
        hist_5y_pe = hist_pe.get(sec)

        s_q = score_roce_component(med_q)
        s_g = score_growth_component(med_g)
        s_v = score_valuation_component(med_pe, hist_5y_pe)
        s_t = _clamp(float(tailwinds.get(sec, 3.0)))

        composite = round(_clamp(0.30 * s_q + 0.25 * s_g + 0.25 * s_v + 0.20 * s_t), 2)
        scores[sec] = composite
        breakdown[sec] = {
            "stock_count": len(rows),
            "median_quality_pct": med_q,
            "median_growth_3y_pct": med_g,
            "median_trailing_pe": med_pe,
            "hist_5y_median_pe": hist_5y_pe,
            "components": {
                "quality_30pct": round(s_q, 2),
                "growth_25pct": round(s_g, 2),
                "valuation_25pct": round(s_v, 2),
                "tailwind_20pct": round(s_t, 2),
            },
            "score": composite,
        }

    scores.setdefault("Default", 3.0)
    return {"scores": scores, "breakdown": breakdown}


def next_semi_annual_review_date(ref_date: Optional[date] = None) -> str:
    """Return the next April 1 or October 1 review date strictly after `ref_date`."""
    d = ref_date or ist_today()
    if d < date(d.year, 4, 1):
        return date(d.year, 4, 1).isoformat()
    if d < date(d.year, 10, 1):
        return date(d.year, 10, 1).isoformat()
    return date(d.year + 1, 4, 1).isoformat()


def write_sectors_yaml(
    sectors_yaml_path: Path,
    result: Dict[str, Any],
    as_of_date: Optional[str] = None,
    source: str = "Computed deterministically by value_system.sectors from DB universe metrics",
) -> None:
    d_str = as_of_date or ist_today().isoformat()
    ref_d = date.fromisoformat(d_str)
    payload = {
        "as_of_date": d_str,
        "fetched_at": utc_now_iso(),
        "next_review_date": next_semi_annual_review_date(ref_d),
        "cadence": "semi-annual",
        "source": source,
        "formula": "0.30*quality(ROCE/ROE) + 0.25*growth_3y + 0.25*pe_vs_5y_median + 0.20*structural_tailwind",
        "scores": result["scores"],
        "breakdown": result["breakdown"],
    }
    Path(sectors_yaml_path).write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
