"""Send automated Weekly/Monthly Market-Analysis digests + JSON attachments via Gmail SMTP.

Bridges GitHub Actions -> Gmail -> Gemini Cloud Schedules so scheduled Gemini runs
can read the exact Python-computed `latest.json` and immutable snapshots directly
via Gmail tools without needing GitHub web access.

Required GitHub Actions Secrets (or local env vars):
- SMTP_USER: Gmail address (e.g., nadimsk786@gmail.com)
- SMTP_APP_PASSWORD: 16-char Google App Password (never your account password)
- SMTP_TO (optional): recipient email (defaults to SMTP_USER)
"""
from __future__ import annotations

import argparse
import json
import os
import smtplib
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional


ROOT = Path(__file__).resolve().parent.parent


def _latest_snapshot(snapshots_dir: Path) -> Optional[Path]:
    if not snapshots_dir.exists():
        return None
    snaps = sorted(snapshots_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return snaps[0] if snaps else None


def build_weekly_body(latest: Dict[str, Any], status: Dict[str, Any]) -> str:
    tri = latest.get("benchmark_tri") or {}
    stocks = latest.get("stocks") or []
    lines = [
        f"Market-Analysis Weekly Automated Data Refresh ({latest.get('generated_at', 'UNKNOWN')})",
        f"Run Status: {status.get('run', 'UNKNOWN')} | Code Commit: {latest.get('code_commit', 'UNKNOWN')[:10]}",
        f"Benchmark TRI: {tri.get('tri_value')} as of {tri.get('trade_date')} ({tri.get('source', 'N/A')})",
        "",
        "Watchlist Summary (Split/Dividend Adjusted EOD):",
    ]
    for s in stocks:
        lines.append(
            f"- {s.get('symbol')}: Status={s.get('status')} | Date={s.get('last_bar_date')} | "
            f"Close={s.get('close')} | SMA20={s.get('sma20')} | SMA200={s.get('sma200')} | "
            f"RSI14={s.get('rsi14')} | 20D_Ret={s.get('ret_20d_pct')}% | ADTV20D=Rs {s.get('avg_traded_value_20d_cr')} Cr"
        )
    lines.append("")
    lines.append("Full machine-readable JSON is attached as latest.json.")
    return "\n".join(lines)


def build_monthly_body(snap: Dict[str, Any]) -> str:
    outputs = snap.get("outputs") or {}
    gate0 = outputs.get("gate0") or {}
    plan = outputs.get("portfolio_plan") or {}
    shortlist = outputs.get("shortlist") or []
    decisions = outputs.get("decisions") or []
    qualified = outputs.get("qualified_candidates") or []
    funnel = outputs.get("gate_funnel") or {}

    lines = [
        f"Market-Analysis Monthly Value Pipeline Snapshot ({snap.get('run_id')})",
        f"As Of: {snap.get('as_of_date')} | Gate 0: {snap.get('gate0_status')} | Mode: {snap.get('execution_mode')}",
        f"Code Commit: {str(snap.get('code_commit', 'UNKNOWN'))[:10]} | Portfolio Action: {plan.get('action')}",
        f"Qualified Candidates: {len(qualified)} | Universe Evaluated: {len(decisions)}",
    ]
    if funnel:
        lines.append(
            f"Gate Funnel: Universe={funnel.get('universe_total')} -> Gate1_Pass={funnel.get('gate1_sizeable_liquid_count')} "
            f"-> Gate3_Shortlist={funnel.get('gate3_shortlist_count')} -> Qualified={funnel.get('qualified_buy_candidates')}"
        )
        lines.append(f"By Status: {funnel.get('by_final_status')}")
        lines.append(f"By Failed Gate: {funnel.get('by_failed_gate')}")

    lines.extend(["", "Top Shortlist (Gate 3):"])
    for item in shortlist[:15]:
        lines.append(
            f"- #{item.get('gate3_rank')} {item.get('symbol')} ({item.get('sector')}): "
            f"Score={item.get('gate3_rank_score')} | EY-GSec={item.get('ey_minus_gsec_pct')}%"
        )

    lines.append("")
    lines.append("Gate Decisions (first 30):")
    for d in decisions[:30]:
        lines.append(
            f"- {d.get('symbol')}: {d.get('final_status')} "
            f"(failed_gate={d.get('failed_gate')}, veto={d.get('veto_reason')}, flags={d.get('flags')})"
        )

    if gate0.get("reasons"):
        lines.append("")
        lines.append("Gate 0 Reasons: " + "; ".join(gate0["reasons"]))

    lines.append("")
    lines.append("Full immutable snapshot JSON is attached.")
    return "\n".join(lines)


import ssl
import time


def send_email(
    subject: str,
    body: str,
    attachments: List[Path],
    smtp_user: str,
    smtp_pass: str,
    smtp_to: str,
    smtp_host: str = "smtp.gmail.com",
    smtp_port: int = 465,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = smtp_to
    msg.set_content(body)

    for path in attachments:
        if path.exists():
            data = path.read_bytes()
            msg.add_attachment(data, maintype="application", subtype="json", filename=path.name)

    ctx = ssl.create_default_context()
    errors: List[str] = []

    # 1) Try implicit TLS on port 465 first (most reliable on GitHub Actions -> Gmail)
    try:
        with smtplib.SMTP_SSL(smtp_host, 465, timeout=30, context=ctx) as server:
            server.ehlo()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
            return
    except Exception as exc:
        errors.append(f"SSL:465 -> {type(exc).__name__}: {exc}")
        time.sleep(2)

    # 2) Fallback to STARTTLS on port 587 with explicit EHLO before & after TLS upgrade
    try:
        with smtplib.SMTP(smtp_host, 587, timeout=30) as server:
            server.ehlo()
            server.starttls(context=ctx)
            server.ehlo()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
            return
    except Exception as exc:
        errors.append(f"STARTTLS:587 -> {type(exc).__name__}: {exc}")

    # Safe non-secret diagnostics so misconfigured secrets are immediately obvious
    diag = (
        f"user_has_at={'@' in smtp_user}, user_len={len(smtp_user)}, "
        f"app_pass_len={len(smtp_pass)} (expected 16 for Google App Password)"
    )
    raise RuntimeError(f"Gmail SMTP send failed ({diag}): {' | '.join(errors)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Email Market-Analysis JSON outputs to Gmail for Gemini schedules.")
    parser.add_argument("--kind", choices=["weekly", "monthly"], required=True)
    parser.add_argument("--dry-run", action="store_true", help="Print email subject/body without sending")
    args = parser.parse_args()

    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    attachments: List[Path] = []

    if args.kind == "weekly":
        latest_path = ROOT / "data" / "latest.json"
        status_path = ROOT / "data" / "last_run_status.json"
        latest = json.loads(latest_path.read_text(encoding="utf-8")) if latest_path.exists() else {}
        status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
        subject = f"[Market-Analysis] Weekly Data Refresh ({today_utc}) - {status.get('run', 'UNKNOWN')}"
        body = build_weekly_body(latest, status)
        attachments = [p for p in (latest_path, status_path) if p.exists()]
    else:
        snap_path = _latest_snapshot(ROOT / "data" / "snapshots")
        if not snap_path:
            print("No snapshot JSON found in data/snapshots; skipping email.")
            return
        snap = json.loads(snap_path.read_text(encoding="utf-8"))
        subject = (
            f"[Market-Analysis] Monthly Value Pipeline Snapshot ({today_utc}) - "
            f"{snap.get('gate0_status', 'UNKNOWN')}"
        )
        body = build_monthly_body(snap)
        attachments = [snap_path]

    if args.dry_run:
        print(f"SUBJECT: {subject}\nATTACHMENTS: {[p.name for p in attachments]}\n\n{body}")
        return

    smtp_user = "".join(os.environ.get("SMTP_USER", "").split())
    smtp_pass = "".join(os.environ.get("SMTP_APP_PASSWORD", "").split())
    smtp_to = "".join(os.environ.get("SMTP_TO", "").split()) or smtp_user

    if not smtp_user or not smtp_pass:
        print("SMTP_USER / SMTP_APP_PASSWORD not set; skipping Gmail digest bridge.")
        return

    send_email(
        subject=subject,
        body=body,
        attachments=attachments,
        smtp_user=smtp_user,
        smtp_pass=smtp_pass,
        smtp_to=smtp_to,
    )
    print(f"Sent '{subject}' to {smtp_to} with {[p.name for p in attachments]}")


if __name__ == "__main__":
    main()
