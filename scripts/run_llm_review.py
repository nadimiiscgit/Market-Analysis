"""Run dual-pass temperature=0 Gemini document review on Stage B PDFs and store in market.db.

Requires:
- GEMINI_API_KEY in environment (never committed to repo)
- PDFs dropped in inputs/docs/<SYMBOL>/
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.config import load_system_config
from value_system.db import MarketDB
from value_system.llm.gemini_client import run_llm_module_on_pdfs
from value_system.provenance import utc_now_iso


MODULES = ("governance", "moat", "concall_credibility", "bear_case")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Stage B LLM document judgments with quote verification.")
    parser.add_argument("--symbol", required=True, help="NSE symbol (matches inputs/docs/<SYMBOL>/)")
    parser.add_argument("--run-id", required=True, help="Run ID to associate with stored judgments")
    parser.add_argument("--module", choices=["all", *MODULES], default="all")
    parser.add_argument("--model", default="gemini-2.5-flash")
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    args = parser.parse_args()

    sym = args.symbol.upper()
    docs_dir = ROOT / "inputs" / "docs" / sym
    pdfs = sorted(docs_dir.glob("*.pdf")) if docs_dir.exists() else []
    cfg = load_system_config(ROOT / "config")
    target_mods = MODULES if args.module == "all" else (args.module,)

    summary = {}
    with MarketDB(args.db) as db:
        for mod in target_mods:
            combined, meta = run_llm_module_on_pdfs(
                symbol=sym,
                module=mod,
                pdf_paths=pdfs,
                thresholds=cfg.thresholds,
                model_name=args.model,
            )
            if combined is None:
                summary[mod] = meta
                continue
            db.record_llm_judgment({
                "run_id": args.run_id,
                "symbol": sym,
                "module": mod,
                "model_name": meta["model_name"],
                "prompt_version": meta["prompt_version"],
                "run1_json": meta["run1_json"],
                "run2_json": meta["run2_json"],
                "combined_json": json.dumps(combined),
                "quote_match_rate": meta["quote_match_rate"],
                "status": meta["verification_status"],
                "source_doc_hashes": meta["source_doc_hashes"],
                "created_at": utc_now_iso(),
            })
            summary[mod] = {
                "verification_status": meta["verification_status"],
                "quote_match_rate": meta["quote_match_rate"],
            }

    print(json.dumps({"symbol": sym, "pdfs_found": len(pdfs), "results": summary}, indent=2))


if __name__ == "__main__":
    main()
