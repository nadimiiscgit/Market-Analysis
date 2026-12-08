"""Watch NSE Reg 30 corporate filings and download primary Annual Report / Concall PDFs."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.db import MarketDB
from value_system.ingest.filings import (
    download_document,
    fetch_nse_announcements,
    fetch_nse_annual_reports,
    fetch_screener_documents,
)
from value_system.ingest.universe import load_universe_csv


def main() -> None:
    parser = argparse.ArgumentParser(description="Watch NSE filings and optionally download AR/Concall PDFs.")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument("--docs-dir", default=str(ROOT / "inputs" / "docs"))
    parser.add_argument("--symbols", nargs="*", default=None, help="Symbols to watch (defaults to watchlist.csv)")
    parser.add_argument("--download-pdfs", action="store_true", help="Download latest Annual Report & Concall PDFs")
    parser.add_argument("--max-downloads-per-symbol", type=int, default=2)
    args = parser.parse_args()

    symbols: List[str]
    if args.symbols:
        symbols = [s.strip().upper() for s in args.symbols if s.strip()]
    else:
        symbols = [r["symbol"] for r in load_universe_csv(ROOT / "config" / "watchlist.csv")]

    sess = requests.Session()
    summary = {"symbols": {}, "red_flags": [], "downloads": [], "download_errors": []}

    with MarketDB(args.db) as db:
        for sym in symbols:
            ann_rows, ann_err = fetch_nse_announcements(sym, session=sess)
            ar_rows, ar_err = fetch_nse_annual_reports(sym, session=sess)
            all_rows = ann_rows + ar_rows

            # Multi-source fallback: if NSE lacks >=1 AR or >=4 concall transcripts, supplement from Screener #documents
            nse_ar = [r for r in all_rows if r["category"] == "ANNUAL_REPORT" and r.get("attachment_url")]
            nse_cc = [r for r in all_rows if r["category"] == "CONCALL_TRANSCRIPT" and r.get("attachment_url")]
            if len(nse_ar) < 1 or len(nse_cc) < 4:
                sc_rows, _ = fetch_screener_documents(sym, session=sess)
                existing_urls = {r.get("attachment_url") for r in all_rows if r.get("attachment_url")}
                for sr in sc_rows:
                    if sr.get("attachment_url") not in existing_urls:
                        all_rows.append(sr)
                        existing_urls.add(sr.get("attachment_url"))

            if args.download_pdfs:
                ar_sorted = sorted(
                    [r for r in all_rows if r["category"] == "ANNUAL_REPORT" and r.get("attachment_url")],
                    key=lambda r: r.get("filing_date", ""),
                    reverse=True,
                )
                cc_sorted = sorted(
                    [r for r in all_rows if r["category"] == "CONCALL_TRANSCRIPT" and r.get("attachment_url")],
                    key=lambda r: r.get("filing_date", ""),
                    reverse=True,
                )
                candidates = ar_sorted[:1] + cc_sorted[:max(1, args.max_downloads_per_symbol)]
                for row in candidates:
                    entry, dl_err = download_document(
                        url=row["attachment_url"],
                        docs_root=Path(args.docs_dir),
                        symbol=sym,
                        category=row["category"],
                        filing_date=row["filing_date"],
                        session=sess,
                        allow_corporate_pdf=True,
                    )
                    if entry:
                        row["local_path"] = entry["local_path"]
                        row["sha256"] = entry["sha256"]
                        summary["downloads"].append(entry)
                    elif dl_err:
                        summary["download_errors"].append({"symbol": sym, "url": row["attachment_url"], "error": dl_err})

            if all_rows:
                db.upsert_corporate_filings(all_rows)
            red = [r for r in all_rows if r.get("red_flag")]
            for r in red:
                summary["red_flags"].append({"symbol": sym, "date": r["filing_date"], "category": r["category"], "headline": r["headline"]})

            summary["symbols"][sym] = {
                "announcements": len(ann_rows),
                "annual_reports": len(ar_rows),
                "red_flags": len(red),
                "errors": [e for e in (ann_err, ar_err) if e],
            }

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
