# Market-Analysis — Indian Equity Value System (Execution Architecture v2)

Deterministic, code-backed value-investing architecture for Indian equities (Nifty 500 universe, ₹1,00,000 experiment, 3–5 year horizon).

## Non-Negotiable Rules
1. **Code computes every number.** LLMs never output prices, ratios, or fair values — only structured JSON judgments with verbatim quotes verified in code.
2. **Strict provenance & freshness.** Every datum carries `source`, `as_of_date`, and `fetched_at`. Stale or missing data triggers `BLOCKED_STALE` or `HOLD_PENDING_VERIFICATION`.
3. **Cash is the default.** Zero qualifying stocks = `NO_BUY_CASH_DEFAULT`.
4. **Unoverridable vetoes.** Gate 0 (Freshness), Gate 2b (Pledge > 10%), Gate 4 (Governance), and Gate 7 (Bear Case) cannot be overridden.
5. **Immutable run snapshots.** Every run saves inputs, outputs, SHA-256 hashes, and git commit hash (`data/snapshots/<run_id>.json`).
6. **Go/No-Go lock.** Real money stays locked (`PAPER_ONLY`) until all 6 checks in `config/go_no_go.yaml` pass with evidence.
7. **Privacy boundary.** Personal holdings, trades, and realized P&L NEVER go in this public repository.

## Architecture Layout
- `config/`: Single source of truth (`thresholds.yaml`, `macro.yaml`, `costs.yaml`, `nse_holidays.yaml`, `sectors.yaml`, `go_no_go.yaml`, `watchlist.csv`).
- `src/value_system/`:
  - `config.py`, `provenance.py`, `db.py` (8-table SQLite schema + `decision_log`), `technicals.py`
  - `valuation.py` (3-stage FCFF DCF + Reverse DCF + `+100 bps` WACC shock + Financial Excess-Return P/B)
  - `gates.py` (strict sequential Gates 0–9 with binding vetoes)
  - `portfolio.py` & `performance.py` (12%/30% caps, zero stop-loss + ≥15%/20% thesis re-check, Indian costs + STCG/LTCG net replacement, XIRR/TWRR, cash drag)
  - `ingest/` (`universe.py`, `prices.py`, `tri.py`, `screener.py`)
  - `llm/` (`pdf_extract.py`, `schemas.py`, `verifier.py`, `gemini_client.py`)
  - `snapshot.py`, `pipeline.py`
- `scripts/`: `fetch_data.py`, `init_db.py`, `import_screener.py`, `run_pipeline.py`
- `tests/`: `test_core_architecture.py` (runs with stdlib `unittest` OR `pytest`) and `test_fetch_data.py`

## Quick Start (Local)
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
python scripts/init_db.py
python scripts/fetch_data.py
python scripts/run_pipeline.py --mode monthly
```
