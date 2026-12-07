"""Corporate filings watcher (SEBI Reg 30 announcements) and exchange PDF archiver.

Fetches structured announcement and annual-report metadata from NSE India,
classifies governance / operational red flags deterministically, and archives
verified exchange PDFs into `inputs/docs/<SYMBOL>/` with a SHA-256 manifest.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from ..provenance import utc_now_iso
from .shareholding import DEFAULT_HEADERS, NSE_HOME_URL

NSE_ANNOUNCEMENTS_URL = f"{NSE_HOME_URL}/api/corporate-announcements"
NSE_ANNUAL_REPORTS_URL = f"{NSE_HOME_URL}/api/annual-reports"

EXCHANGE_ROOT_DOMAINS = (
    "nseindia.com",
    "nseindia.in",
)

GOVERNANCE_ALERT_TERMS = (
    "auditor resignation",
    "resignation of auditor",
    "resignation of statutory auditor",
    "sebi order",
    "sebi notice",
    "show cause",
    "forensic audit",
    "rating downgrade",
    "default on",
    "insolvency",
    "nclt",
    "cirp",
    "cfo resignation",
    "resignation of cfo",
    "ceo resignation",
    "pledge invocation",
)


def is_allowed_exchange_url(url: str) -> bool:
    """Allow HTTPS URLs hosted on official NSE exchange domains only."""
    if not url:
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in EXCHANGE_ROOT_DOMAINS)


def _parse_date(raw: Any) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y", "%d-%B-%Y", "%Y-%m-%d", "%d/%m/%Y", "%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    m_yr = re.search(r"(20\d{2})", s)
    if m_yr:
        return f"{m_yr.group(1)}-03-31"
    return None


def classify_filing(headline: str, description: str = "") -> Tuple[str, bool]:
    """Classify a filing category and deterministic governance red_flag boolean."""
    text = f"{headline} {description}".strip().lower()
    is_alert = any(term in text for term in GOVERNANCE_ALERT_TERMS)
    if "annual report" in text or "integrated report" in text:
        return "ANNUAL_REPORT", is_alert
    if "transcript" in text or "earnings call" in text or "conference call" in text or "concall" in text:
        return "CONCALL_TRANSCRIPT", is_alert
    if is_alert:
        return "GOVERNANCE_ALERT", True
    if "financial result" in text or "outcome of board meeting" in text:
        return "FINANCIAL_RESULT", False
    return "REG30_ANNOUNCEMENT", False


def parse_nse_announcements_json(
    payload: Any,
    symbol: str,
    fetched_at: Optional[str] = None,
    source: str = NSE_ANNOUNCEMENTS_URL,
) -> List[Dict[str, Any]]:
    """Parse NSE corporate-announcements JSON into canonical corporate_filings rows."""
    rows_raw = payload if isinstance(payload, list) else (payload.get("data", []) if isinstance(payload, dict) else [])
    now_iso = fetched_at or utc_now_iso()
    sym = symbol.strip().upper()
    out: List[Dict[str, Any]] = []
    for item in rows_raw:
        if not isinstance(item, dict):
            continue
        headline = str(item.get("desc") or item.get("subject") or item.get("attchmntText") or "").strip()
        detail = str(item.get("attchmntText") or "").strip()
        if not headline:
            continue
        filing_date = (
            _parse_date(item.get("an_dt"))
            or _parse_date(item.get("sort_date"))
            or _parse_date(item.get("dt"))
            or now_iso[:10]
        )
        attachment = str(item.get("attchmntFile") or "").strip() or None
        category, is_red = classify_filing(headline, detail)
        out.append({
            "symbol": sym,
            "filing_date": filing_date,
            "category": category,
            "headline": headline[:300],
            "attachment_url": attachment,
            "local_path": None,
            "sha256": None,
            "red_flag": 1 if is_red else 0,
            "source": source,
            "fetched_at": now_iso,
        })
    return out


def parse_nse_annual_reports_json(
    payload: Any,
    symbol: str,
    fetched_at: Optional[str] = None,
    source: str = NSE_ANNUAL_REPORTS_URL,
) -> List[Dict[str, Any]]:
    """Parse NSE annual-reports JSON into canonical corporate_filings rows."""
    rows_raw = payload.get("data", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    now_iso = fetched_at or utc_now_iso()
    sym = symbol.strip().upper()
    out: List[Dict[str, Any]] = []
    for item in rows_raw:
        if not isinstance(item, dict):
            continue
        from_yr = str(item.get("fromYr") or "").strip()
        to_yr = str(item.get("toYr") or "").strip()
        label = f"Annual Report FY{from_yr}-{to_yr}" if (from_yr and to_yr) else "Annual Report"
        filing_date = _parse_date(item.get("broadcast_dttm")) or _parse_date(to_yr) or now_iso[:10]
        file_url = str(item.get("fileName") or "").strip() or None
        out.append({
            "symbol": sym,
            "filing_date": filing_date,
            "category": "ANNUAL_REPORT",
            "headline": label,
            "attachment_url": file_url,
            "local_path": None,
            "sha256": None,
            "red_flag": 0,
            "source": source,
            "fetched_at": now_iso,
        })
    return out


def fetch_nse_announcements(
    symbol: str,
    session: Optional[requests.Session] = None,
    timeout: int = 15,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Fetch recent Reg 30 corporate announcements for `symbol` from NSE."""
    sym = symbol.strip().upper()
    sess = session or requests.Session()
    sess.headers.update(DEFAULT_HEADERS)
    try:
        if not sess.cookies:
            sess.get(NSE_HOME_URL, timeout=timeout)
        resp = sess.get(
            NSE_ANNOUNCEMENTS_URL,
            params={"index": "equities", "symbol": sym},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return [], f"NSE announcements HTTP {resp.status_code}"
        return parse_nse_announcements_json(
            resp.json(),
            symbol=sym,
            source=f"{NSE_ANNOUNCEMENTS_URL}?index=equities&symbol={sym}",
        ), None
    except Exception as exc:
        return [], f"{type(exc).__name__}: {str(exc)[:140]}"


def fetch_nse_annual_reports(
    symbol: str,
    session: Optional[requests.Session] = None,
    timeout: int = 15,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Fetch annual report metadata and links for `symbol` from NSE."""
    sym = symbol.strip().upper()
    sess = session or requests.Session()
    sess.headers.update(DEFAULT_HEADERS)
    try:
        if not sess.cookies:
            sess.get(NSE_HOME_URL, timeout=timeout)
        resp = sess.get(
            NSE_ANNUAL_REPORTS_URL,
            params={"index": "equities", "symbol": sym},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return [], f"NSE annual-reports HTTP {resp.status_code}"
        return parse_nse_annual_reports_json(
            resp.json(),
            symbol=sym,
            source=f"{NSE_ANNUAL_REPORTS_URL}?index=equities&symbol={sym}",
        ), None
    except Exception as exc:
        return [], f"{type(exc).__name__}: {str(exc)[:140]}"


def _update_manifest(symbol_dir: Path, entry: Dict[str, Any]) -> Path:
    manifest_path = symbol_dir / "manifest.json"
    entries: List[Dict[str, Any]] = []
    if manifest_path.exists():
        try:
            entries = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            entries = []
    entries = [e for e in entries if e.get("local_path") != entry.get("local_path")]
    entries.append(entry)
    manifest_path.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    return manifest_path


def download_document(
    url: str,
    docs_root: Path,
    symbol: str,
    category: str,
    filing_date: str,
    session: Optional[requests.Session] = None,
    timeout: int = 30,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Archive an official NSE PDF under `docs_root/<SYMBOL>/` and record its SHA-256."""
    if not is_allowed_exchange_url(url):
        return None, f"Disallowed document host: {url}"

    sym = re.sub(r"[^A-Z0-9_-]", "", symbol.strip().upper())
    cat_slug = re.sub(r"[^a-z0-9_-]", "_", category.strip().lower())
    date_slug = re.sub(r"[^0-9-]", "", filing_date.strip()) or "undated"

    symbol_dir = Path(docs_root) / sym
    symbol_dir.mkdir(parents=True, exist_ok=True)

    sess = session or requests.Session()
    sess.headers.update(DEFAULT_HEADERS)
    try:
        resp = sess.get(url, timeout=timeout)
        if resp.status_code != 200:
            return None, f"HTTP {resp.status_code} fetching filing"
        data = resp.content
        if not data or not data.startswith(b"%PDF-"):
            return None, "Response is not a valid PDF document"
        digest = hashlib.sha256(data).hexdigest()
        filename = f"{date_slug}_{cat_slug}_{digest[:10]}.pdf"
        dest = symbol_dir / filename
        dest.write_bytes(data)
        entry = {
            "symbol": sym,
            "category": category,
            "filing_date": filing_date,
            "source_url": url,
            "local_path": str(dest),
            "sha256": digest,
            "bytes": len(data),
            "downloaded_at": utc_now_iso(),
        }
        _update_manifest(symbol_dir, entry)
        return entry, None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:140]}"
