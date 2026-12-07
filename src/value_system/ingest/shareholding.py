"""Shareholding pattern & promoter pledge ingestion (NSE primary + CSV fallback).

Non-Negotiable Rules:
- Never fabricate or default missing promoter pledge % to 0.0.
- If live NSE endpoint is unreachable or blocks cloud runner IPs, return None cleanly
  so Gate 2b assigns `HOLD_PENDING_VERIFICATION` until verified filing data is loaded.
- Every returned record carries `source`, `as_of_date`, and `fetched_at`.
"""
from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from ..provenance import utc_now_iso

NSE_HOME_URL = "https://www.nseindia.com"
NSE_SHAREHOLDING_URL = "https://www.nseindia.com/api/corporate-share-holdings-master"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-shareholding-pattern",
}


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace("%", "").replace(",", "")
    if not s or s.lower() in ("-", "na", "n/a", "nil", "none", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_nse_date(raw: Any) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip()
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_nse_shareholding_json(
    payload: Any,
    symbol: str,
    fetched_at: Optional[str] = None,
    source: str = NSE_SHAREHOLDING_URL,
) -> Optional[Dict[str, Any]]:
    """Parse NSE corporate-share-holdings-master JSON response into canonical record.

    NSE returns a list of quarterly records (newest first or arbitrary order) with keys such as:
    `date`, `pr_and_prgrp` (promoter holding %), `public_val` (public %),
    `xbrl` / `pledged` / `per_of_shares_pledged` / `promoterPledged` depending on endpoint version.
    """
    if isinstance(payload, dict):
        rows = payload.get("data") or payload.get("shareholding") or [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        return None

    if not rows:
        return None

    parsed_rows: List[Tuple[str, Dict[str, Any]]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        dt = (
            _parse_nse_date(item.get("date"))
            or _parse_nse_date(item.get("broadcastDate"))
            or _parse_nse_date(item.get("as_of_date"))
        )
        if not dt:
            continue
        parsed_rows.append((dt, item))

    if not parsed_rows:
        return None

    # Sort descending by quarter date and pick latest
    parsed_rows.sort(key=lambda x: x[0], reverse=True)
    as_of_date, latest = parsed_rows[0]

    promoter_pct = (
        _to_float(latest.get("pr_and_prgrp"))
        if latest.get("pr_and_prgrp") is not None
        else _to_float(latest.get("promoter_holding_pct"))
    )
    public_pct = (
        _to_float(latest.get("public_val"))
        if latest.get("public_val") is not None
        else _to_float(latest.get("public_pct"))
    )
    fii_pct = _to_float(latest.get("fii_pct") or latest.get("fii"))
    dii_pct = _to_float(latest.get("dii_pct") or latest.get("dii"))

    # Pledge / encumbered % of promoter holding — NEVER default missing value to 0.0
    pledge_raw = None
    for key in (
        "promoter_pledge_pct",
        "per_of_shares_pledged",
        "pledged_percentage",
        "promoterPledged",
        "encumbered_pct",
    ):
        if key in latest and latest[key] is not None and str(latest[key]).strip() != "":
            pledge_raw = latest[key]
            break

    pledge_pct = _to_float(pledge_raw)
    # Explicit "0" or "0.00" is valid zero pledge; missing key remains None
    if pledge_pct is None and pledge_raw is not None and re.fullmatch(r"0+(\.0+)?%?", str(pledge_raw).strip()):
        pledge_pct = 0.0

    # If promoter holding is explicitly 0% (widely held bank like ICICI Bank / HDFC Bank),
    # encumbered promoter shares are structurally 0.0%
    if pledge_pct is None and promoter_pct is not None and promoter_pct == 0.0:
        pledge_pct = 0.0

    return {
        "symbol": symbol.strip().upper(),
        "as_of_date": as_of_date,
        "promoter_holding_pct": round(promoter_pct, 2) if promoter_pct is not None else None,
        "promoter_pledge_pct": round(pledge_pct, 2) if pledge_pct is not None else None,
        "fii_pct": round(fii_pct, 2) if fii_pct is not None else None,
        "dii_pct": round(dii_pct, 2) if dii_pct is not None else None,
        "public_pct": round(public_pct, 2) if public_pct is not None else None,
        "xbrl_url": str(latest.get("xbrl") or "").strip() or None,
        "source": source,
        "fetched_at": fetched_at or utc_now_iso(),
    }


def parse_nse_xbrl_pledge_xml(xml_text: str) -> Optional[float]:
    """Extract promoter pledged/encumbered % from official SEBI/NSE SHP XBRL XML.

    Returns 0.0 only when the XBRL explicitly declares `false` for all promoter
    pledge/encumbrance flags; returns exact % if pledged; returns None if unreadable.
    """
    import xml.etree.ElementTree as ET

    if not xml_text or "<" not in xml_text:
        return None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None

    pledge_flags: List[str] = []
    pct_candidates: List[float] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        txt = (elem.text or "").strip().lower()
        if not txt:
            continue
        if "whetheranysharesheldbypromotersareencumbered" in tag:
            pledge_flags.append(txt)
        elif ("pledg" in tag or "encumb" in tag) and ("percent" in tag or "asapercentage" in tag):
            val = _to_float(txt)
            if val is not None:
                pct_candidates.append(val)

    if pct_candidates:
        return round(max(pct_candidates), 2)
    if pledge_flags and all(f in ("false", "no", "0") for f in pledge_flags):
        return 0.0
    return None


def fetch_nse_shareholding(
    symbol: str,
    session: Optional[requests.Session] = None,
    timeout: int = 15,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Fetch latest NSE shareholding & promoter pledge for `symbol` (including XBRL pledge fallback).

    Returns `(record, None)` on success or `(None, error_message)` if NSE blocks or fails.
    """
    sym = symbol.strip().upper()
    sess = session or requests.Session()
    sess.headers.update(DEFAULT_HEADERS)
    try:
        if not sess.cookies:
            sess.get(NSE_HOME_URL, timeout=timeout)
        resp = sess.get(
            NSE_SHAREHOLDING_URL,
            params={"index": "equities", "symbol": sym},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None, f"NSE HTTP {resp.status_code}"
        payload = resp.json()
        rec = parse_nse_shareholding_json(
            payload,
            symbol=sym,
            source=f"{NSE_SHAREHOLDING_URL}?index=equities&symbol={sym}",
        )
        if rec is None:
            return None, "NSE shareholding payload empty or unparseable"
        xbrl_url = rec.pop("xbrl_url", None)
        if rec["promoter_pledge_pct"] is None and xbrl_url and xbrl_url.startswith("https://"):
            try:
                rx = sess.get(xbrl_url, timeout=timeout)
                if rx.status_code == 200:
                    xbrl_pledge = parse_nse_xbrl_pledge_xml(rx.text)
                    if xbrl_pledge is not None:
                        rec["promoter_pledge_pct"] = xbrl_pledge
                        rec["source"] = f"{rec['source']} + XBRL"
            except Exception:
                pass
        return rec, None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:140]}"


def load_shareholding_csv(csv_path: Path) -> List[Dict[str, Any]]:
    """Load manually exported shareholding/pledge CSV (offline fallback).

    Expected columns (case-insensitive):
    `symbol`, `as_of_date`, `promoter_holding_pct`, `promoter_pledge_pct`,
    optional `fii_pct`, `dii_pct`, `public_pct`, `source`.
    """
    now_iso = utc_now_iso()
    records: List[Dict[str, Any]] = []
    with Path(csv_path).open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            norm = {k.strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k}
            sym = (norm.get("symbol") or "").upper()
            dt = _parse_nse_date(norm.get("as_of_date") or norm.get("date"))
            if not sym or not dt:
                continue
            promoter_pct = _to_float(norm.get("promoter_holding_pct"))
            pledge_pct = _to_float(norm.get("promoter_pledge_pct"))
            if pledge_pct is None and promoter_pct == 0.0:
                pledge_pct = 0.0
            records.append({
                "symbol": sym,
                "as_of_date": dt,
                "promoter_holding_pct": round(promoter_pct, 2) if promoter_pct is not None else None,
                "promoter_pledge_pct": round(pledge_pct, 2) if pledge_pct is not None else None,
                "fii_pct": _to_float(norm.get("fii_pct")),
                "dii_pct": _to_float(norm.get("dii_pct")),
                "public_pct": _to_float(norm.get("public_pct")),
                "source": norm.get("source") or f"local_csv:{Path(csv_path).name}",
                "fetched_at": now_iso,
            })
    return records
