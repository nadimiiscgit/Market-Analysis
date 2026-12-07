"""CLI runner for Indian Equity Value System v2 (Gates 0-9 + immutable snapshot)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.config import load_system_config
from value_system.db import MarketDB
from value_system.pipeline import run_monthly_or_weekly_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Value System v2 deterministic pipeline.")
    parser.add_argument("--mode", choices=["weekly", "monthly"], default="monthly")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    parser.add_argument(
        "--private-holdings",
        default=None,
        help="Optional path OUTSIDE public repo to private holdings JSON (Rule 7)",
    )
    parser.add_argument("--cash-inr", type=float, default=None, help="Available cash in INR")
    args = parser.parse_args()

    holdings = []
    if args.private_holdings:
        hp = Path(args.private_holdings).resolve()
        if ROOT.resolve() in hp.parents:
            raise ValueError("Rule 7 violation: private holdings file MUST NOT live inside the public repo!")
        holdings = json.loads(hp.read_text(encoding="utf-8"))

    cfg = load_system_config(ROOT / "config")
    with MarketDB(args.db) as db:
        result = run_monthly_or_weekly_pipeline(
            db=db,
            run_type=args.mode,
            config=cfg,
            private_holdings=holdings,
            cash_available_inr=args.cash_inr,
            repo_root=ROOT,
        )

    print(json.dumps({
        "run_id": result["run_id"],
        "gate0_status": result["gate0"]["status"],
        "execution_mode": result["go_no_go"]["execution_mode"],
        "qualified_count": len(result["qualified_candidates"]),
        "portfolio_action": result["portfolio_plan"]["action"],
        "snapshot_path": result["snapshot"]["snapshot_path"],
    }, indent=2))
    if result["gate0"]["status"] != "PASS":
        sys.exit(1)


if __name__ == "__main__":
    main()
