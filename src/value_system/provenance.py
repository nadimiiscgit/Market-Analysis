"""Provenance, NSE trading-day calendar, commit hash, and hashing utilities."""
from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Set


IST = timezone(timedelta(hours=5, minutes=30))


@dataclass(frozen=True)
class Datum:
    """Rule 2: Every stored datum carries source, as_of_date, and fetched_at."""
    value: Any
    source: str
    as_of_date: str
    fetched_at: str
    verified: bool = True

    def is_valid(self) -> bool:
        return (
            self.value is not None
            and bool(self.source.strip())
            and bool(self.as_of_date.strip())
            and bool(self.fetched_at.strip())
        )

    def to_dict(self) -> dict:
        return {
            "value": self.value,
            "source": self.source,
            "as_of_date": self.as_of_date,
            "fetched_at": self.fetched_at,
            "verified": self.verified,
        }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ist_today(now_utc: Optional[datetime] = None) -> date:
    dt = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).date()


def parse_iso_date(value: str | date) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value)[:10])


def _holiday_set(holidays: Optional[Iterable[str | date]]) -> Set[date]:
    out: Set[date] = set()
    if not holidays:
        return out
    for h in holidays:
        out.add(parse_iso_date(h))
    return out


def is_nse_trading_day(d: date, holidays: Optional[Iterable[str | date]] = None) -> bool:
    if d.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    return d not in _holiday_set(holidays)


def last_completed_nse_trading_day(
    reference_dt_utc: Optional[datetime] = None,
    holidays: Optional[Iterable[str | date]] = None,
    eod_cutoff_hour_ist: int = 16,
) -> date:
    """Return the most recent NSE trading date whose EOD close should exist."""
    dt = reference_dt_utc if reference_dt_utc is not None else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_ist = dt.astimezone(IST)
    candidate = dt_ist.date()
    hset = _holiday_set(holidays)
    # Before market close (16:00 IST) on a trading day, the latest completed EOD bar is prior trading day
    if is_nse_trading_day(candidate, hset) and dt_ist.hour < eod_cutoff_hour_ist:
        candidate = candidate - timedelta(days=1)
    while not is_nse_trading_day(candidate, hset):
        candidate = candidate - timedelta(days=1)
    return candidate


def trading_days_stale(
    as_of: str | date,
    reference_dt_utc: Optional[datetime] = None,
    holidays: Optional[Iterable[str | date]] = None,
    reference_trading_day: Optional[date] = None,
) -> int:
    """Count completed NSE trading days elapsed AFTER `as_of` up to expected latest trading day.

    Returns 0 if `as_of` equals (or is ahead of) the latest completed trading day.
    """
    bar_date = parse_iso_date(as_of)
    hset = _holiday_set(holidays)
    expected = (
        reference_trading_day
        if reference_trading_day is not None
        else last_completed_nse_trading_day(reference_dt_utc, hset)
    )
    if bar_date >= expected:
        return 0
    count = 0
    cursor = bar_date + timedelta(days=1)
    while cursor <= expected:
        if is_nse_trading_day(cursor, hset):
            count += 1
        cursor += timedelta(days=1)
    return count


def calendar_days_stale(as_of: str | date, reference_date: Optional[date] = None) -> int:
    ref = reference_date if reference_date is not None else ist_today()
    return max(0, (ref - parse_iso_date(as_of)).days)


def sha256_json(obj: Any) -> str:
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def get_git_commit_hash(repo_root: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "UNKNOWN"
    except Exception:
        return "UNKNOWN"
