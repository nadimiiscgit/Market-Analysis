"""Code-side quote verification and dual-run conservative combiner.

LLM Discipline Rules:
- Every quote claimed by the LLM is matched verbatim (whitespace-normalized)
  against the supplied document text. >20% unmatched => FAILED.
- Every module runs twice at temperature=0. Code keeps the more conservative
  score/flag; if score spread > 1.0 => status REVIEW.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from .schemas import validate_judgment


_AUDIT_SEVERITY_ORDER = {
    "UNQUALIFIED": 0,
    "UNKNOWN": 1,
    "QUALIFIED": 2,
    "DISCLAIMER": 3,
    "ADVERSE": 4,
}

_BEAR_SEVERITY_ORDER = {
    "LOW": 0,
    "MODERATE": 1,
    "HIGH": 2,
    "EXISTENTIAL": 3,
}


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def verify_quotes(
    quotes: List[Dict[str, Any]],
    source_text: str,
    max_unmatched_ratio: float = 0.20,
) -> Dict[str, Any]:
    """Verify every quote exists verbatim in source_text after whitespace normalization."""
    if not quotes:
        return {
            "status": "FAILED",
            "matched_count": 0,
            "total_count": 0,
            "match_rate": 0.0,
            "unmatched_quotes": ["NO_QUOTES_PROVIDED"],
        }

    norm_src = _normalize_text(source_text)
    matched = 0
    unmatched: List[str] = []
    for item in quotes:
        raw_q = str(item.get("quote") or "")
        norm_q = _normalize_text(raw_q)
        if norm_q and norm_q in norm_src:
            matched += 1
        else:
            unmatched.append(raw_q[:160])

    total = len(quotes)
    match_rate = matched / float(total)
    unmatched_ratio = 1.0 - match_rate
    status = "FAILED" if unmatched_ratio > max_unmatched_ratio else "VERIFIED"
    return {
        "status": status,
        "matched_count": matched,
        "total_count": total,
        "match_rate": round(match_rate, 4),
        "unmatched_quotes": unmatched,
    }


def _more_severe(val1: str, val2: str, order: Dict[str, int]) -> str:
    v1 = str(val1).upper()
    v2 = str(val2).upper()
    return v1 if order.get(v1, 99) >= order.get(v2, 99) else v2


def combine_dual_runs(
    module: str,
    run1: Dict[str, Any],
    run2: Dict[str, Any],
    source_text: str,
    thresholds: Dict[str, Any],
) -> Tuple[Dict[str, Any], float, str]:
    """Validate, quote-verify, and conservatively merge two temperature=0 LLM runs.

    Returns (combined_json, min_quote_match_rate, verification_status).
    verification_status is one of: VERIFIED, REVIEW, FAILED.
    """
    llm_cfg = thresholds["llm_discipline"]
    max_unmatched = float(llm_cfg["max_unmatched_quote_ratio"])
    review_diff = float(llm_cfg["dual_run_review_diff"])

    err1 = validate_judgment(module, run1)
    err2 = validate_judgment(module, run2)
    if err1 or err2:
        return (
            {
                "module": module,
                "verification_status": "FAILED",
                "schema_errors": {"run1": err1, "run2": err2},
            },
            0.0,
            "FAILED",
        )

    q1 = verify_quotes(run1.get("quotes") or [], source_text, max_unmatched_ratio=max_unmatched)
    q2 = verify_quotes(run2.get("quotes") or [], source_text, max_unmatched_ratio=max_unmatched)
    min_match_rate = min(q1["match_rate"], q2["match_rate"])

    if q1["status"] == "FAILED" or q2["status"] == "FAILED":
        return (
            {
                "module": module,
                "verification_status": "FAILED",
                "quote_verification": {"run1": q1, "run2": q2},
            },
            min_match_rate,
            "FAILED",
        )

    mod = module.lower()
    status = "VERIFIED"
    combined: Dict[str, Any] = {
        "module": mod,
        "quote_verification": {"run1": q1, "run2": q2},
        "quotes": (run1.get("quotes") or []) + (run2.get("quotes") or []),
    }

    if mod == "governance":
        s1, s2 = float(run1["governance_score"]), float(run2["governance_score"])
        if abs(s1 - s2) > review_diff:
            status = "REVIEW"
        combined.update({
            "governance_score": round(min(s1, s2), 2),
            "score_spread": round(abs(s1 - s2), 2),
            "audit_opinion": _more_severe(run1["audit_opinion"], run2["audit_opinion"], _AUDIT_SEVERITY_ORDER),
            "unscheduled_auditor_resignation_3y": bool(run1["unscheduled_auditor_resignation_3y"])
            or bool(run2["unscheduled_auditor_resignation_3y"]),
            "sebi_fraud_or_debarment": bool(run1["sebi_fraud_or_debarment"])
            or bool(run2["sebi_fraud_or_debarment"]),
            "rpt_flags": sorted(set((run1.get("rpt_flags") or []) + (run2.get("rpt_flags") or []))),
        })

    elif mod == "moat":
        s1, s2 = float(run1["moat_score"]), float(run2["moat_score"])
        if abs(s1 - s2) > review_diff:
            status = "REVIEW"
        combined.update({
            "moat_score": round(min(s1, s2), 2),
            "score_spread": round(abs(s1 - s2), 2),
            "moat_sources": sorted(set((run1.get("moat_sources") or []) + (run2.get("moat_sources") or []))),
            "key_threats": sorted(set((run1.get("key_threats") or []) + (run2.get("key_threats") or []))),
        })

    elif mod == "concall_credibility":
        s1 = float(run1["concall_credibility_score"])
        s2 = float(run2["concall_credibility_score"])
        if abs(s1 - s2) > review_diff:
            status = "REVIEW"
        combined.update({
            "concall_credibility_score": round(min(s1, s2), 2),
            "score_spread": round(abs(s1 - s2), 2),
            "quarters_analyzed": min(int(run1["quarters_analyzed"]), int(run2["quarters_analyzed"])),
            "guidance_hits": sorted(set((run1.get("guidance_hits") or []) + (run2.get("guidance_hits") or []))),
            "guidance_misses": sorted(set((run1.get("guidance_misses") or []) + (run2.get("guidance_misses") or []))),
        })

    elif mod == "bear_case":
        sev1, sev2 = str(run1["severity"]).upper(), str(run2["severity"]).upper()
        if abs(_BEAR_SEVERITY_ORDER.get(sev1, 0) - _BEAR_SEVERITY_ORDER.get(sev2, 0)) >= 2:
            status = "REVIEW"
        # Keep intersection or deduplicated union? Spec requires >=2 quantitative triggers:
        # Take conservative shorter list if one run failed to find triggers, else deduplicated union of run1/run2 triggers.
        t1 = [t.strip() for t in (run1.get("quantitative_exit_triggers") or []) if str(t).strip()]
        t2 = [t.strip() for t in (run2.get("quantitative_exit_triggers") or []) if str(t).strip()]
        triggers = t1 if len(t1) <= len(t2) else t2
        combined.update({
            "severity": _more_severe(sev1, sev2, _BEAR_SEVERITY_ORDER),
            "bear_risks": sorted(set((run1.get("bear_risks") or []) + (run2.get("bear_risks") or []))),
            "quantitative_exit_triggers": triggers,
        })

    combined["verification_status"] = status
    return combined, min_match_rate, status
