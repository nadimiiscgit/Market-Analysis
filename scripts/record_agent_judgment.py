"""Verify and store interactive Gemini Agent document judgments into market.db (no API key needed).

Allows the interactive Gemini agent (in chat or scheduled review) to evaluate
archived PDFs in `inputs/docs/<SYMBOL>/` directly, pipe the resulting JSON
through the exact same Rule 1 schema + >=80% verbatim quote verification as
`run_llm_review.py`, and persist verified `llm_judgments` rows in `market.db`.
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
from value_system.llm.pdf_extract import extract_pdf
from value_system.llm.verifier import combine_dual_runs
from value_system.provenance import utc_now_iso

MODULES = ("governance", "moat", "concall_credibility", "bear_case")


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify & save Gemini Agent PDF judgments into market.db.")
    parser.add_argument("--symbol", required=True, help="NSE symbol (matches inputs/docs/<SYMBOL>/)")
    parser.add_argument("--run-id", required=True, help="Run ID to associate with stored judgments")
    parser.add_argument(
        "--json-file",
        required=True,
        help="Path to JSON dict mapping module names (governance/moat/concall_credibility/bear_case) -> judgment payload",
    )
    parser.add_argument("--db", default=str(ROOT / "data" / "market.db"))
    args = parser.parse_args()

    sym = args.symbol.strip().upper()
    docs_dir = ROOT / "inputs" / "docs" / sym
    pdfs = sorted(docs_dir.glob("*.pdf")) if docs_dir.exists() else []
    if not pdfs:
        raise FileNotFoundError(f"No archived PDFs found under {docs_dir}")

    cfg = load_system_config(ROOT / "config")
    min_chars = int(cfg.thresholds["llm_discipline"]["min_pdf_chars_per_page"])

    source_chunks = []
    doc_hashes = {}
    for p in pdfs:
        doc = extract_pdf(p, min_chars_per_page=min_chars)
        doc_hashes[p.name] = {"sha256": doc.sha256, "status": doc.status, "chars_per_page": doc.chars_per_page}
        if doc.status == "OK":
            source_chunks.append(doc.full_text)

    if not source_chunks:
        raise RuntimeError(f"All PDFs for {sym} failed readability check (<{min_chars} chars/page)")

    source_text = "\n\n".join(source_chunks)
    payloads = json.loads(Path(args.json_file).read_text(encoding="utf-8"))

    results = {}
    with MarketDB(args.db) as db:
        for mod in MODULES:
            if mod not in payloads:
                continue
            item = payloads[mod]
            # Accept either {"run1": ..., "run2": ...} or a single agent judgment dict
            if isinstance(item, dict) and "run1" in item and "run2" in item:
                r1, r2 = item["run1"], item["run2"]
            else:
                r1, r2 = item, item

            combined, match_rate, status = combine_dual_runs(mod, r1, r2, source_text, cfg.thresholds)
            db.record_llm_judgment({
                "run_id": args.run_id,
                "symbol": sym,
                "module": mod,
                "model_name": "gemini-interactive-agent",
                "prompt_version": "agent_v1",
                "run1_json": json.dumps(r1),
                "run2_json": json.dumps(r2),
                "combined_json": json.dumps(combined),
                "quote_match_rate": match_rate,
                "status": status,
                "source_doc_hashes": json.dumps(doc_hashes),
                "created_at": utc_now_iso(),
            })
            results[mod] = {
                "verification_status": status,
                "quote_match_rate": match_rate,
            }

    print(json.dumps({"symbol": sym, "pdfs_verified": len(source_chunks), "results": results}, indent=2))


if __name__ == "__main__":
    main()
