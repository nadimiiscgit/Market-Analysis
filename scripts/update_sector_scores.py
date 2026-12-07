"""Recompute semi-annual sector scores from SQLite DB metrics and update config/sectors.yaml."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.db import MarketDB
from value_system.ingest.screener import summarize_stage_b_5y
from value_system.provenance import ist_today
from value_system.sectors import compute_sector_scores, write_sectors_yaml


def main() -> None:
    parser = argparse.ArgumentParser(description="Compute deterministic semi-annual sector scores.")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument("--out", default=str(ROOT / "config" / "sectors.yaml"))
    parser.add_argument("--tailwinds", default=None, help="Optional YAML/JSON file with sourced LLM tailwind scores (1-5)")
    parser.add_argument(
        "--if-due",
        action="store_true",
        help="Only rewrite sectors.yaml if next_review_date <= today or an active DB sector is missing",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    out_path = Path(args.out)
    existing = yaml.safe_load(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}
    existing_scores = (existing or {}).get("scores") or {}

    tailwinds = {}
    if args.tailwinds and Path(args.tailwinds).exists():
        raw = yaml.safe_load(Path(args.tailwinds).read_text(encoding="utf-8")) or {}
        tailwinds = raw.get("tailwinds", raw)

    records = []
    active_sectors = set()
    with MarketDB(args.db) as db:
        for u in db.get_active_universe():
            sym = u["symbol"]
            sec = u.get("sector") or "Default"
            active_sectors.add(sec)
            sb = db.get_stage_b_history(sym)
            sb_sum = summarize_stage_b_5y(sb) if sb else {}
            sa_row = db.conn.execute(
                "SELECT * FROM fundamentals_stage_a WHERE symbol = ? ORDER BY as_of_date DESC LIMIT 1",
                (sym,),
            ).fetchone()
            sa = dict(sa_row) if sa_row else {}
            records.append({
                "symbol": sym,
                "sector": sec,
                "is_financial": bool(u.get("is_financial")),
                "roce_pct": sb_sum.get("roce_5y_median_pct") or sa.get("roce_pct"),
                "roe_pct": sb_sum.get("roe_5y_median_pct") or sa.get("roe_pct"),
                "growth_3y_pct": sb_sum.get("sales_cagr_5y_pct") or sa.get("sales_cagr_5y_pct"),
                "trailing_pe": sa.get("trailing_pe"),
            })

    if args.if_due and existing:
        next_rev = existing.get("next_review_date")
        due_by_date = bool(next_rev and date.fromisoformat(str(next_rev)) <= ist_today())
        missing_sectors = sorted(s for s in active_sectors if s not in existing_scores)
        if not due_by_date and not missing_sectors:
            print(json.dumps({
                "status": "SKIPPED_NOT_DUE",
                "next_review_date": next_rev,
                "sectors_covered": len(active_sectors),
            }, indent=2))
            return

    res = compute_sector_scores(records, tailwind_scores=tailwinds)
    # Preserve backward-compatible alias keys from existing sectors.yaml if not directly in DB
    for k, v in existing_scores.items():
        res["scores"].setdefault(k, v)

    if not args.dry_run:
        write_sectors_yaml(out_path, res)
    print(json.dumps(res["scores"], indent=2))


if __name__ == "__main__":
    main()
