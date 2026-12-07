"""Automated primary RBI macro fetcher (Policy Repo Rate + 10Y Benchmark G-Sec Yield).

Parses official Reserve Bank of India Current Rates HTML (`m.rbi.org.in`), selecting
the GS bond whose maturity year is closest to `as_of_year + 10` (true 10Y benchmark).
Never overwrites config/macro.yaml with unparseable or out-of-range values.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..provenance import ist_today, utc_now_iso


RBI_RATES_URL = "https://m.rbi.org.in/Scripts/BS_NSDPDisplay.aspx?param=4"


def parse_rbi_rates_html(html_text: str, fetched_at: Optional[str] = None) -> Dict[str, Any]:
    """Extract Policy Repo Rate, true 10Y GS benchmark yield, and RBI last-updated date."""
    from bs4 import BeautifulSoup  # type: ignore

    soup = BeautifulSoup(html_text, "html.parser")
    ts = fetched_at or utc_now_iso()

    as_of_date = str(ist_today())
    m_dt = re.search(
        r"Website\s+last\s+updated\s+date\s*:\s*([A-Za-z]{3}\s+\d{1,2},\s*\d{4})",
        html_text,
        re.IGNORECASE,
    )
    if m_dt:
        try:
            as_of_date = datetime.strptime(
                re.sub(r"\s+", " ", m_dt.group(1).strip()), "%b %d, %Y"
            ).strftime("%Y-%m-%d")
        except ValueError:
            pass

    target_10y_year = int(as_of_date[:4]) + 10
    repo_rate: Optional[float] = None
    gs_candidates: List[Tuple[int, int, str, float]] = []

    for tr in soup.find_all("tr"):
        cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
        if len(cells) < 2:
            continue
        row_txt = " | ".join(cells)
        if len(row_txt) > 180:
            continue
        left, right = cells[0], " ".join(cells[1:])

        if repo_rate is None and re.search(r"policy\s+repo\s+rate", left, re.IGNORECASE):
            m = re.search(r"(\d+\.\d+)\s*%", right)
            if m:
                val = float(m.group(1))
                if 2.0 <= val <= 15.0:
                    repo_rate = round(val, 2)

        m_gs = re.search(r"\d+\.\d+%\s*GS\s*(20\d{2})", left, re.IGNORECASE)
        if m_gs:
            mat_year = int(m_gs.group(1))
            m_y = re.search(r"(\d+\.\d+)\s*%", right)
            if m_y:
                val = float(m_y.group(1))
                if 3.0 <= val <= 15.0:
                    dist = abs(mat_year - target_10y_year)
                    gs_candidates.append((dist, mat_year, left.strip(), round(val, 4)))

    gsec_yield: Optional[float] = None
    gsec_label: Optional[str] = None
    if gs_candidates:
        gs_candidates.sort(key=lambda item: (item[0], item[1]))
        _, _, gsec_label, gsec_yield = gs_candidates[0]

    return {
        "as_of_date": as_of_date,
        "fetched_at": ts,
        "rbi_repo_rate_pct": repo_rate,
        "india_10y_gsec_yield_pct": gsec_yield,
        "gsec_security_label": gsec_label,
        "source": RBI_RATES_URL,
    }


def fetch_rbi_live_rates(timeout: int = 20) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    try:
        import requests  # type: ignore
    except ImportError:
        return None, "requests package not installed"
    try:
        resp = requests.get(RBI_RATES_URL, timeout=timeout)
        if resp.status_code != 200:
            return None, f"RBI returned HTTP {resp.status_code}"
        parsed = parse_rbi_rates_html(resp.text)
        if parsed["india_10y_gsec_yield_pct"] is None and parsed["rbi_repo_rate_pct"] is None:
            return None, "Could not parse Policy Repo Rate or 10Y GS yield from RBI HTML"
        return parsed, None
    except Exception as exc:
        return None, f"RBI macro fetch failed: {exc}"
