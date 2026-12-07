"""Strict JSON judgment schemas for LLM modules (Rule 1 enforcement).

Rule 1: LLMs NEVER output prices, ratios, or fair values. They return ONLY
structured judgments from supplied documents with verbatim quotes.
"""
from __future__ import annotations

from typing import Any, Dict, List, Set


FORBIDDEN_NUMERIC_KEYS: Set[str] = {
    "fair_value",
    "base_fv",
    "bear_fv",
    "bull_fv",
    "target_price",
    "buy_zone",
    "stop_loss",
    "cmp",
    "price",
    "pe_ratio",
    "trailing_pe",
    "roce",
    "roe",
    "wacc",
    "margin_of_safety",
    "mos",
}

VALID_AUDIT_OPINIONS = {"UNQUALIFIED", "QUALIFIED", "ADVERSE", "DISCLAIMER", "UNKNOWN"}
VALID_SEVERITIES = {"LOW", "MODERATE", "HIGH", "EXISTENTIAL"}


def _check_no_forbidden_keys(obj: Any, path: str = "") -> List[str]:
    errors: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in FORBIDDEN_NUMERIC_KEYS:
                errors.append(f"Rule 1 violation: forbidden key '{path}{k}' in LLM output")
            errors.extend(_check_no_forbidden_keys(v, f"{path}{k}."))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            errors.extend(_check_no_forbidden_keys(item, f"{path}[{idx}]."))
    return errors


def _validate_quotes(quotes: Any) -> List[str]:
    errors: List[str] = []
    if not isinstance(quotes, list) or len(quotes) == 0:
        return ["quotes must be a non-empty list of verbatim excerpts"]
    for i, q in enumerate(quotes):
        if not isinstance(q, dict):
            errors.append(f"quotes[{i}] must be an object")
            continue
        text = str(q.get("quote") or "").strip()
        if len(text) < 12:
            errors.append(f"quotes[{i}].quote must be at least 12 characters")
        if not str(q.get("source_doc") or "").strip():
            errors.append(f"quotes[{i}].source_doc is required")
    return errors


def _validate_score_1_to_5(val: Any, field_name: str) -> List[str]:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return [f"{field_name} must be a number between 1.0 and 5.0"]
    if not (1.0 <= float(val) <= 5.0):
        return [f"{field_name}={val} out of range [1.0, 5.0]"]
    return []


def validate_judgment(module: str, payload: Dict[str, Any]) -> List[str]:
    """Validate an LLM JSON output against module-specific rules + Rule 1."""
    if not isinstance(payload, dict):
        return ["LLM payload must be a JSON object"]

    errors = _check_no_forbidden_keys(payload)
    errors.extend(_validate_quotes(payload.get("quotes")))

    mod = module.lower()
    if mod == "governance":
        errors.extend(_validate_score_1_to_5(payload.get("governance_score"), "governance_score"))
        op = str(payload.get("audit_opinion") or "").upper()
        if op not in VALID_AUDIT_OPINIONS:
            errors.append(f"audit_opinion must be one of {sorted(VALID_AUDIT_OPINIONS)}")
        for bkey in ("unscheduled_auditor_resignation_3y", "sebi_fraud_or_debarment"):
            if not isinstance(payload.get(bkey), bool):
                errors.append(f"{bkey} must be a boolean")

    elif mod == "moat":
        errors.extend(_validate_score_1_to_5(payload.get("moat_score"), "moat_score"))
        if not isinstance(payload.get("moat_sources"), list):
            errors.append("moat_sources must be a list of strings")

    elif mod == "concall_credibility":
        errors.extend(_validate_score_1_to_5(payload.get("concall_credibility_score"), "concall_credibility_score"))
        q = payload.get("quarters_analyzed")
        if not isinstance(q, int) or isinstance(q, bool) or q < 0:
            errors.append("quarters_analyzed must be a non-negative integer")

    elif mod == "bear_case":
        sev = str(payload.get("severity") or "").upper()
        if sev not in VALID_SEVERITIES:
            errors.append(f"severity must be one of {sorted(VALID_SEVERITIES)}")
        triggers = payload.get("quantitative_exit_triggers")
        if not isinstance(triggers, list):
            errors.append("quantitative_exit_triggers must be a list of strings")
    else:
        errors.append(f"Unknown LLM module '{module}'")

    return errors


def json_schema_for_module(module: str) -> Dict[str, Any]:
    """Return Gemini response_schema compatible JSON schema per module."""
    quote_schema = {
        "type": "ARRAY",
        "items": {
            "type": "OBJECT",
            "properties": {
                "quote": {"type": "STRING"},
                "source_doc": {"type": "STRING"},
                "page": {"type": "INTEGER"},
                "claim": {"type": "STRING"},
            },
            "required": ["quote", "source_doc"],
        },
    }
    mod = module.lower()
    if mod == "governance":
        return {
            "type": "OBJECT",
            "properties": {
                "governance_score": {"type": "NUMBER"},
                "audit_opinion": {"type": "STRING", "enum": sorted(VALID_AUDIT_OPINIONS)},
                "unscheduled_auditor_resignation_3y": {"type": "BOOLEAN"},
                "sebi_fraud_or_debarment": {"type": "BOOLEAN"},
                "rpt_flags": {"type": "ARRAY", "items": {"type": "STRING"}},
                "summary": {"type": "STRING"},
                "quotes": quote_schema,
            },
            "required": [
                "governance_score",
                "audit_opinion",
                "unscheduled_auditor_resignation_3y",
                "sebi_fraud_or_debarment",
                "quotes",
            ],
        }
    if mod == "moat":
        return {
            "type": "OBJECT",
            "properties": {
                "moat_score": {"type": "NUMBER"},
                "moat_sources": {"type": "ARRAY", "items": {"type": "STRING"}},
                "key_threats": {"type": "ARRAY", "items": {"type": "STRING"}},
                "summary": {"type": "STRING"},
                "quotes": quote_schema,
            },
            "required": ["moat_score", "moat_sources", "quotes"],
        }
    if mod == "concall_credibility":
        return {
            "type": "OBJECT",
            "properties": {
                "concall_credibility_score": {"type": "NUMBER"},
                "quarters_analyzed": {"type": "INTEGER"},
                "guidance_hits": {"type": "ARRAY", "items": {"type": "STRING"}},
                "guidance_misses": {"type": "ARRAY", "items": {"type": "STRING"}},
                "summary": {"type": "STRING"},
                "quotes": quote_schema,
            },
            "required": ["concall_credibility_score", "quarters_analyzed", "quotes"],
        }
    if mod == "bear_case":
        return {
            "type": "OBJECT",
            "properties": {
                "severity": {"type": "STRING", "enum": sorted(VALID_SEVERITIES)},
                "bear_risks": {"type": "ARRAY", "items": {"type": "STRING"}},
                "quantitative_exit_triggers": {"type": "ARRAY", "items": {"type": "STRING"}},
                "summary": {"type": "STRING"},
                "quotes": quote_schema,
            },
            "required": ["severity", "bear_risks", "quantitative_exit_triggers", "quotes"],
        }
    raise ValueError(f"Unsupported module: {module}")
