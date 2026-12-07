"""Universe loader (Nifty 500 CSV primary, watchlist.csv fallback)."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List

from ..provenance import ist_today, utc_now_iso


FINANCIAL_SECTOR_KEYWORDS = (
    "bank",
    "financial",
    "nbfc",
    "insurance",
    "housing finance",
    "microfinance",
    "capital markets",
    "asset management",
)


def infer_is_financial(sector: str, industry: str = "", explicit: str = "") -> bool:
    exp = str(explicit or "").strip().lower()
    if exp in ("true", "1", "yes", "y"):
        return True
    if exp in ("false", "0", "no", "n"):
        return False
    combined = f"{sector} {industry}".lower()
    return any(kw in combined for kw in FINANCIAL_SECTOR_KEYWORDS)


def load_universe_csv(path: Path) -> List[Dict[str, Any]]:
    """Load NSE symbol universe from either standard Nifty 500 CSV or watchlist.csv."""
    csv_path = Path(path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Universe CSV not found: {csv_path}")

    now = utc_now_iso()
    today = str(ist_today())
    rows: List[Dict[str, Any]] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            # Support both watchlist.csv ('symbol','name') and official NSE Nifty 500 CSV ('Symbol','Company Name','Industry','ISIN Code')
            norm = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
            symbol = (norm.get("symbol") or "").upper()
            if not symbol:
                continue
            name = norm.get("name") or norm.get("company name") or symbol
            sector = norm.get("sector") or norm.get("industry") or "Default"
            industry = norm.get("industry") or ""
            isin = norm.get("isin") or norm.get("isin code") or None
            is_fin = infer_is_financial(sector, industry, norm.get("is_financial", ""))
            rows.append({
                "symbol": symbol,
                "name": name,
                "isin": isin,
                "sector": sector,
                "industry": industry or None,
                "is_financial": is_fin,
                "active": True,
                "source": f"local_csv:{csv_path.name}",
                "as_of_date": today,
                "fetched_at": now,
            })
    return rows
