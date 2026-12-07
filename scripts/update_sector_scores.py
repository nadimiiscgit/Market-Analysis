"""Recompute semi-annual sector scores from SQLite DB metrics and update config/sectors.yaml."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.db import MarketDB
from value_system.ingest.screener import summarize_stage_b_5y
from value_system.sectors import compute_sector_scores, write_sectors_yaml


def main() -> None:
    parser = argparse.ArgumentParser(description="Compute deterministic semi-annual sector scores.")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument("--out", default=str(ROOT / "config" / "sectors.yaml"))
    parser.add_argument("--tailwinds", default=None, help="Optional YAML/JSON file with sourced LLM tailwind scores (1-5)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    tailwinds = {}
    if args.tailwinds and Path(args.tailwinds).exists():
        raw = yaml.safe_load(Path(args.tailwinds).read_text(encoding="utf-8")) or {}
        tailwinds = raw.get("tailwinds", raw)

    records = []
    with MarketDB(args.db) as db:
        for u in db.get_active_universe():
            sym = u["symbol"]
            sb = db.get_stage_b_history(sym)
            sb_sum = summarize_stage_b_5y(sb) if sb else {}
            sa_row = db.conn.execute(
                "SELECT * FROM fundamentals_stage_a WHERE symbol = ? ORDER BY as_of_date DESC LIMIT 1",
                (sym,),
            ).fetchone()
            sa = dict(sa_row) if sa_row else {}
            records.append({
                "symbol": sym,
                "sector": u.get("sector") or "Default",
                "is_financial": bool(u.get("is_financial")),
                "roce_pct": sb_sum.get("roce_5y_median_pct") or sa.get("roce_pct"),
                "roe_pct": sb_sum.get("roe_5y_median_pct") or sa.get("roe_pct"),
                "growth_3y_pct": sb_sum.get("sales_cagr_5y_pct") or sa.get("sales_cagr_5y_pct"),
                "trailing_pe": sa.get("trailing_pe"),
            })

    res = compute_sector_scores(records, tailwind_scores=tailwinds)
    if not args.dry_run:
        write_sectors_yaml(Path(args.out), res)
    print(json.dumps(res["scores"], indent=2))


if __name__ == "__main__":
    main()
