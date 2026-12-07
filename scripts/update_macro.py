"""Auto-refresh config/macro.yaml from RBI's official Current Rates page.

Safe failure design: if RBI is unreachable or changes HTML layout, existing
verified values are preserved untouched (never overwritten with invalid data).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from value_system.config import load_yaml
from value_system.ingest.macro import fetch_rbi_live_rates
from value_system.snapshot import atomic_write_text


def render_macro_yaml(data: dict) -> str:
    lines = [
        "# Verified Macro Inputs (must be <= 35 calendar days old for Gate 0 freshness)",
        "# Auto-refreshed from RBI Current Rates via scripts/update_macro.py.",
        f'as_of_date: "{data["as_of_date"]}"',
        f'fetched_at: "{data["fetched_at"]}"',
        "",
        f'rbi_repo_rate_pct: {data["rbi_repo_rate_pct"]}',
        f'rbi_repo_source: "{data["rbi_repo_source"]}"',
        "",
        f'india_10y_gsec_yield_pct: {data["india_10y_gsec_yield_pct"]}',
        f'india_10y_gsec_source: "{data["india_10y_gsec_source"]}"',
        f'india_10y_gsec_verified: {"true" if data.get("india_10y_gsec_verified") else "false"}',
        "",
        f'liquid_fund_proxy_yield_pct: {data.get("liquid_fund_proxy_yield_pct", 6.5)}',
        f'liquid_fund_source: "{data.get("liquid_fund_source", "Approximate overnight/liquid fund yield")}"',
        "",
        f'cpi_yoy_pct: {data.get("cpi_yoy_pct", 6.1)}',
        f'gdp_fy27_projection_pct: {data.get("gdp_fy27_projection_pct", 7.5)}',
        f'macro_notes: "{data.get("macro_notes", "")}"',
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    macro_path = ROOT / "config" / "macro.yaml"
    existing = load_yaml(macro_path)
    live, err = fetch_rbi_live_rates()
    if err or not live:
        print(f"WARNING: RBI macro refresh skipped (preserving existing macro.yaml): {err}")
        return

    updated = dict(existing)
    changed = False
    if live.get("rbi_repo_rate_pct") is not None:
        updated["rbi_repo_rate_pct"] = live["rbi_repo_rate_pct"]
        updated["rbi_repo_source"] = live["source"]
        changed = True
    if live.get("india_10y_gsec_yield_pct") is not None:
        updated["india_10y_gsec_yield_pct"] = round(float(live["india_10y_gsec_yield_pct"]), 4)
        updated["india_10y_gsec_source"] = live["source"]
        updated["india_10y_gsec_verified"] = True
        label = live.get("gsec_security_label") or "10Y Benchmark G-Sec"
        updated["macro_notes"] = (
            f"Auto-refreshed from RBI Current Rates ({live['as_of_date']}): "
            f"Repo {updated['rbi_repo_rate_pct']}%, {label} yield {updated['india_10y_gsec_yield_pct']}%."
        )
        changed = True

    if changed:
        material_keys = (
            "as_of_date",
            "rbi_repo_rate_pct",
            "india_10y_gsec_yield_pct",
            "india_10y_gsec_verified",
            "macro_notes",
        )
        updated["as_of_date"] = live["as_of_date"]
        materially_changed = any(updated.get(k) != existing.get(k) for k in material_keys)
        if not materially_changed:
            print(json.dumps({
                "status": "UNCHANGED",
                "as_of_date": existing.get("as_of_date"),
                "rbi_repo_rate_pct": existing.get("rbi_repo_rate_pct"),
                "india_10y_gsec_yield_pct": existing.get("india_10y_gsec_yield_pct"),
            }, indent=2))
            return
        updated["fetched_at"] = live["fetched_at"]
        atomic_write_text(macro_path, render_macro_yaml(updated))
        print(json.dumps({
            "status": "UPDATED",
            "as_of_date": updated["as_of_date"],
            "rbi_repo_rate_pct": updated["rbi_repo_rate_pct"],
            "india_10y_gsec_yield_pct": updated["india_10y_gsec_yield_pct"],
        }, indent=2))
    else:
        print("WARNING: No usable rates found in RBI response; macro.yaml unchanged.")


if __name__ == "__main__":
    main()
