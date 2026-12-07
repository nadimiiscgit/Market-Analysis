"""Configuration loader and Go/No-Go real-money readiness guard.

Uses PyYAML when available and falls back to a strict indentation-based YAML
parser for simple mappings/lists so core tests run even in stdlib-only Python.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import yaml as _yaml  # type: ignore
except ImportError:  # pragma: no cover - stdlib fallback path
    _yaml = None


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_DIR = REPO_ROOT / "config"


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if val == "":
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none", "~"):
        return None
    try:
        if "." in val or "e" in low:
            return float(val)
        return int(val)
    except ValueError:
        return val


def _strip_inline_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _fallback_yaml_load(text: str) -> Dict[str, Any]:
    """Minimal safe parser supporting nested dicts and string/scalar lists."""
    lines: List[Tuple[int, str]] = []
    for raw in text.splitlines():
        cleaned = _strip_inline_comment(raw)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))

    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Any]] = [(-1, root)]

    for i, (indent, content) in enumerate(lines):
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]

        if content.startswith("- "):
            item = _parse_scalar(content[2:])
            if not isinstance(parent, list):
                raise ValueError(f"Unexpected list item under non-list parent: {content}")
            parent.append(item)
            continue

        if ":" not in content:
            raise ValueError(f"Invalid YAML line: {content}")

        key, rest = content.split(":", 1)
        key = key.strip()
        rest = rest.strip()

        if rest == "":
            # Peek next line to decide dict vs list
            next_is_list = False
            if i + 1 < len(lines) and lines[i + 1][0] > indent and lines[i + 1][1].startswith("- "):
                next_is_list = True
            container: Any = [] if next_is_list else {}
            parent[key] = container
            stack.append((indent, container))
        else:
            parent[key] = _parse_scalar(rest)

    return root


def load_yaml(path: Path) -> Dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8")
    if _yaml is not None:
        data = _yaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    return _fallback_yaml_load(text)


@dataclass(frozen=True)
class SystemConfig:
    thresholds: Dict[str, Any]
    macro: Dict[str, Any]
    costs: Dict[str, Any]
    holidays: List[str]
    sectors: Dict[str, Any]
    go_no_go: Dict[str, Any]


def load_system_config(config_dir: Optional[Path] = None) -> SystemConfig:
    base = Path(config_dir) if config_dir else CONFIG_DIR
    thresholds = load_yaml(base / "thresholds.yaml")
    macro = load_yaml(base / "macro.yaml")
    costs = load_yaml(base / "costs.yaml")
    holidays_doc = load_yaml(base / "nse_holidays.yaml")
    sectors = load_yaml(base / "sectors.yaml")
    go_no_go = load_yaml(base / "go_no_go.yaml")
    holidays = list(holidays_doc.get("holidays") or [])
    return SystemConfig(
        thresholds=thresholds,
        macro=macro,
        costs=costs,
        holidays=holidays,
        sectors=sectors,
        go_no_go=go_no_go,
    )


def evaluate_go_no_go(go_no_go_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Rule 6: Real money is locked until ALL 6 checklist items pass with non-empty evidence."""
    checks = go_no_go_cfg.get("checks") or {}
    required = [
        "two_paper_cycles_no_overrides",
        "manual_recheck_two_reports",
        "historical_governance_veto_test",
        "freshness_gate_block_test",
        "full_decision_log_maintained",
        "written_lockin_and_max_loss_tolerance",
    ]
    missing: List[str] = []
    for name in required:
        entry = checks.get(name) or {}
        passed = bool(entry.get("passed"))
        evidence = str(entry.get("evidence") or "").strip()
        if not (passed and evidence):
            missing.append(name)
    ready = len(missing) == 0
    return {
        "real_money_allowed": ready,
        "execution_mode": "LIVE_READY" if ready else "PAPER_ONLY",
        "passed_count": len(required) - len(missing),
        "total_checks": len(required),
        "unmet_checks": missing,
    }
