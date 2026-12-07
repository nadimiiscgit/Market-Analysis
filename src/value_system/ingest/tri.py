"""Benchmark Total Return Index ingestion (Nifty 500 TRI + AMFI NAVAll.txt fallback).

Supports both the legacy 6-column AMFI NAVAll.txt layout and the current 8-column
layout (`Code;ISIN1;ISIN2;Scheme Name;Plan;Option;NAV;Date`), strictly filtering
for broad-market Nifty 500 Index Direct Growth funds (excluding factor/thematic ETFs).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..provenance import utc_now_iso


AMFI_NAV_ALL_URL = "https://www.amfiindia.com/spages/NAVAll.txt"

PREFERRED_BROAD_NIFTY500_FUNDS = (
    "motilal oswal nifty 500 index fund",
    "icici prudential nifty 500 index fund",
    "hdfc nifty 500 index fund",
    "sbi nifty 500 index fund",
    "axis nifty 500 index fund",
    "kotak nifty 500 index fund",
    "dsp nifty 500 index fund",
    "nifty 500 index fund",
)

EXCLUDED_SUBSTRINGS = (
    "value 50",
    "momentum 50",
    "quality 50",
    "low volatility",
    "multicap",
    "shariah",
    "healthcare",
    "growth 50",
    "equal weight",
    "flexicap",
    "fof",
    "etf",
    "idcw",
    "dividend",
    "payout",
    "reinvestment",
)


def _parse_amfi_date(raw_date: str) -> Optional[str]:
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw_date.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_amfi_nav_all(
    nav_text: str,
    patterns: Tuple[str, ...] = PREFERRED_BROAD_NIFTY500_FUNDS,
    fetched_at: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Parse AMFI NAVAll.txt (6-col or 8-col) for a pure Direct Growth Nifty 500 TRI proxy."""
    ts = fetched_at or utc_now_iso()
    matches: List[Tuple[int, Dict[str, Any]]] = []

    for line in nav_text.splitlines():
        if ";" not in line:
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 6:
            continue

        scheme_code = parts[0]
        scheme_name = parts[3]
        # 8-column layout has Plan (parts[4]) and Option (parts[5]); NAV & Date are last 2 columns
        if len(parts) >= 8:
            plan = parts[4]
            option = parts[5]
            nav_str = parts[-2]
            date_str = parts[-1]
            full_label = f"{scheme_name} - {plan} - {option}".strip(" -")
        else:
            plan = ""
            option = ""
            nav_str = parts[4]
            date_str = parts[5]
            full_label = scheme_name

        low_name = scheme_name.lower()
        low_full = full_label.lower()

        if "direct" not in low_full or "growth" not in low_full:
            continue
        if any(bad in low_full for bad in EXCLUDED_SUBSTRINGS):
            continue

        for prio, pat in enumerate(patterns):
            if pat in low_name or pat in low_full:
                iso_date = _parse_amfi_date(date_str)
                try:
                    nav_val = float(nav_str)
                except ValueError:
                    continue
                if iso_date and nav_val > 0:
                    matches.append((
                        prio,
                        {
                            "index_name": "NIFTY_500_TRI",
                            "trade_date": iso_date,
                            "tri_value": nav_val,
                            "scheme_code": scheme_code,
                            "scheme_name": full_label,
                            "source": f"AMFI NAVAll.txt proxy ({full_label}, code {scheme_code})",
                            "fetched_at": ts,
                        },
                    ))
                break

    if not matches:
        return None
    matches.sort(key=lambda x: x[0])
    return matches[0][1]


def fetch_amfi_nifty500_tri_proxy(timeout: int = 20) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    try:
        import requests  # type: ignore
    except ImportError:
        return None, "requests package not installed"
    try:
        resp = requests.get(AMFI_NAV_ALL_URL, timeout=timeout)
        if resp.status_code != 200:
            return None, f"AMFI returned HTTP {resp.status_code}"
        parsed = parse_amfi_nav_all(resp.text)
        if not parsed:
            return None, "No broad-market Direct Growth Nifty 500 Index fund matched in AMFI NAVAll.txt"
        return parsed, None
    except Exception as exc:
        return None, f"AMFI NAVAll.txt fetch failed: {exc}"
