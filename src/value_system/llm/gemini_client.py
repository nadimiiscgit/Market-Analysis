"""Gemini structured-JSON document reviewer (dual-run temperature=0).

Reads GEMINI_API_KEY strictly from environment variables. Degrades honestly
when API key, google-genai package, or Stage B PDFs are missing.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .pdf_extract import chunk_text, extract_pdf
from .schemas import json_schema_for_module
from .verifier import combine_dual_runs


PROMPT_VERSION = "v2.0"

MODULE_SYSTEM_PROMPTS = {
    "governance": (
        "You are an Indian equity governance auditor. Read ONLY the supplied Annual Report / RPT excerpts. "
        "NEVER output stock prices, valuation multiples, or fair values. "
        "Identify audit opinion (UNQUALIFIED/QUALIFIED/ADVERSE/DISCLAIMER/UNKNOWN), any unscheduled auditor "
        "resignation in the last 3 years, SEBI fraud/debarment orders, RPT red flags, and a 1-5 governance_score "
        "(5 = spotless, <3 = serious red flags). Every claim MUST include a verbatim quote copied word-for-word."
    ),
    "moat": (
        "You are an Indian equity competitive-moat analyst. Read ONLY the supplied MD&A and Annual Report excerpts. "
        "NEVER output prices, ratios, or fair values. Score durable competitive advantage (moat_score 1-5) and list "
        "moat_sources and key_threats supported strictly by verbatim quotes."
    ),
    "concall_credibility": (
        "You are a management-credibility auditor. Read ONLY the supplied quarterly concall transcripts. "
        "NEVER output prices, ratios, or fair values. Count distinct quarters_analyzed, list guidance_hits and "
        "guidance_misses across quarters, assign concall_credibility_score (1-5), and back every point with verbatim quotes."
    ),
    "bear_case": (
        "You are a devil's-advocate risk analyst. Read ONLY the supplied filings/transcripts. "
        "NEVER output prices, ratios, or fair values. Assess structural bear severity (LOW/MODERATE/HIGH/EXISTENTIAL), "
        "list bear_risks, and write at least 2 measurable quantitative_exit_triggers (e.g., 'ROCE < 12% for 2 consecutive FYs') "
        "backed by verbatim quotes."
    ),
}


def _call_gemini_once(
    module: str,
    symbol: str,
    context_text: str,
    model_name: str,
    api_key: str,
) -> Dict[str, Any]:
    from google import genai  # type: ignore
    from google.genai import types  # type: ignore

    client = genai.Client(api_key=api_key)
    prompt = (
        f"{MODULE_SYSTEM_PROMPTS[module]}\n\n"
        f"Company Symbol: {symbol}\n"
        f"Return STRICT JSON matching the response schema.\n\n"
        f"--- SUPPLIED DOCUMENT EXCERPTS START ---\n{context_text}\n--- SUPPLIED DOCUMENT EXCERPTS END ---"
    )
    resp = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=json_schema_for_module(module),
        ),
    )
    return json.loads(resp.text)


def run_llm_module_on_pdfs(
    symbol: str,
    module: str,
    pdf_paths: List[Path],
    thresholds: Dict[str, Any],
    model_name: str = "gemini-2.5-flash",
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """Extract PDFs, run Gemini twice at temperature=0, verify quotes, and conservatively merge.

    Returns (combined_judgment_or_None, audit_meta).
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not pdf_paths:
        return None, {"status": "MISSING_DOCS", "reason": f"No PDFs provided for {symbol}/{module}"}
    if not api_key:
        return None, {"status": "MISSING_API_KEY", "reason": "GEMINI_API_KEY environment variable not set"}

    min_cpp = int(thresholds["llm_discipline"]["min_pdf_chars_per_page"])
    chunk_tokens = int(thresholds["llm_discipline"]["chunk_target_tokens"])

    extracted_texts: List[str] = []
    doc_hashes: Dict[str, str] = {}
    unreadable: List[str] = []

    for p in pdf_paths:
        doc = extract_pdf(p, min_chars_per_page=min_cpp)
        doc_hashes[Path(p).name] = doc.sha256
        if doc.status != "OK":
            unreadable.append(f"{Path(p).name} ({doc.chars_per_page} chars/page)")
            continue
        # Prefer targeted sections if found for Annual Reports; else full text
        if module == "governance":
            targeted = "\n\n".join(
                doc.sections[k] for k in ("auditor_report", "related_party", "contingent_liabilities") if k in doc.sections
            )
            extracted_texts.append(targeted or doc.full_text)
        elif module == "moat":
            extracted_texts.append(doc.sections.get("mda") or doc.full_text)
        elif module == "concall_credibility":
            extracted_texts.append(doc.sections.get("concall_qa") or doc.full_text)
        else:
            extracted_texts.append(doc.full_text)

    if unreadable and not extracted_texts:
        return None, {"status": "UNREADABLE_DOCS", "unreadable": unreadable, "doc_hashes": doc_hashes}

    combined_source = "\n\n".join(extracted_texts)
    chunks = chunk_text(combined_source, target_tokens=chunk_tokens)
    context_text = chunks[0] if chunks else ""

    run1 = _call_gemini_once(module, symbol, context_text, model_name, api_key)
    run2 = _call_gemini_once(module, symbol, context_text, model_name, api_key)

    combined, match_rate, ver_status = combine_dual_runs(
        module=module,
        run1=run1,
        run2=run2,
        source_text=combined_source,
        thresholds=thresholds,
    )
    audit_meta = {
        "model_name": model_name,
        "prompt_version": PROMPT_VERSION,
        "run1_json": json.dumps(run1),
        "run2_json": json.dumps(run2),
        "quote_match_rate": match_rate,
        "verification_status": ver_status,
        "source_doc_hashes": json.dumps(doc_hashes),
        "unreadable_skipped": unreadable,
    }
    return combined, audit_meta
