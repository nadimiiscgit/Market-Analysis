"""Atomic JSON writers and immutable run snapshot persistence (Rule 5)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from .db import MarketDB
from .provenance import get_git_commit_hash, sha256_json, utc_now_iso


def atomic_write_text(path: Path, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, default=str) + "\n")


def write_immutable_snapshot(
    snapshots_dir: Path,
    repo_root: Path,
    run_id: str,
    run_type: str,
    as_of_date: str,
    gate0_status: str,
    execution_mode: str,
    inputs_payload: Dict[str, Any],
    outputs_payload: Dict[str, Any],
    db: Optional[MarketDB] = None,
) -> Dict[str, Any]:
    """Rule 5: Persist an immutable run snapshot containing inputs, outputs, and git commit hash."""
    snap_path = Path(snapshots_dir) / f"{run_id}.json"
    if snap_path.exists():
        raise FileExistsError(f"Immutable snapshot already exists for run_id={run_id}: {snap_path}")

    created_at = utc_now_iso()
    code_commit = get_git_commit_hash(repo_root)
    inputs_hash = sha256_json(inputs_payload)
    outputs_hash = sha256_json(outputs_payload)

    envelope = {
        "run_id": run_id,
        "run_type": run_type,
        "as_of_date": as_of_date,
        "created_at": created_at,
        "code_commit": code_commit,
        "gate0_status": gate0_status,
        "execution_mode": execution_mode,
        "inputs_hash": inputs_hash,
        "outputs_hash": outputs_hash,
        "inputs": inputs_payload,
        "outputs": outputs_payload,
    }
    atomic_write_json(snap_path, envelope)

    if db is not None:
        db.record_run_snapshot({
            "run_id": run_id,
            "run_type": run_type,
            "as_of_date": as_of_date,
            "created_at": created_at,
            "code_commit": code_commit,
            "gate0_status": gate0_status,
            "execution_mode": execution_mode,
            "inputs_hash": inputs_hash,
            "outputs_hash": outputs_hash,
            "snapshot_path": str(snap_path),
            "summary_json": json.dumps({
                "qualified_count": len(outputs_payload.get("qualified_candidates") or []),
                "portfolio_action": (outputs_payload.get("portfolio_plan") or {}).get("action"),
            }),
        })

    return {
        "run_id": run_id,
        "snapshot_path": str(snap_path),
        "code_commit": code_commit,
        "inputs_hash": inputs_hash,
        "outputs_hash": outputs_hash,
    }
