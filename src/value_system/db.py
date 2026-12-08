"""SQLite storage layer implementing the 8 core tables + decision_log.

Rule 7: NEVER store personal holdings, executed trades, or realized P&L here
if this database could ever be committed to a public repository.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- 1. Universe (Nifty 500 / active watchlist)
CREATE TABLE IF NOT EXISTS universe (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    isin TEXT,
    sector TEXT NOT NULL DEFAULT 'Default',
    industry TEXT,
    is_financial INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

-- 2. Daily EOD Prices (NSE bhavcopy primary, yfinance adjusted fallback)
CREATE TABLE IF NOT EXISTS prices_eod (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL NOT NULL,
    adj_close REAL,
    volume REAL,
    traded_value_cr REAL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_prices_eod_symbol_date ON prices_eod(symbol, trade_date);

-- 3. Benchmark Total Return Index (Nifty 500 TRI or AMFI NAV proxy)
CREATE TABLE IF NOT EXISTS benchmark_tri (
    index_name TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    tri_value REAL NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (index_name, trade_date)
);

-- 4. Stage A Fundamentals (automated, unverified screening ratios)
CREATE TABLE IF NOT EXISTS fundamentals_stage_a (
    symbol TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    trailing_pe REAL,
    forward_pe REAL,
    pb REAL,
    roe_pct REAL,
    roce_pct REAL,
    debt_to_equity_x REAL,
    sales_cagr_5y_pct REAL,
    market_cap_cr REAL,
    beta REAL,
    earnings_yield_pct REAL,
    promoter_pledge_pct REAL,
    is_unverified INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, as_of_date)
);

-- 5. Stage B Audited Fundamentals (consolidated manual Screener/filing exports)
CREATE TABLE IF NOT EXISTS fundamentals_stage_b (
    symbol TEXT NOT NULL,
    fiscal_year TEXT NOT NULL,
    consolidation_type TEXT NOT NULL DEFAULT 'CONSOLIDATED',
    revenue_cr REAL,
    ebit_cr REAL,
    pat_cr REAL,
    ocf_cr REAL,
    capex_cr REAL,
    fcf_cr REAL,
    total_debt_cr REAL,
    cash_cr REAL,
    equity_cr REAL,
    shares_cr REAL,
    roce_pct REAL,
    roe_pct REAL,
    gnpa_pct REAL,
    nnpa_pct REAL,
    car_pct REAL,
    promoter_pledge_pct REAL,
    cross_check_status TEXT NOT NULL DEFAULT 'UNCHECKED',
    source TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, fiscal_year, consolidation_type)
);

-- 6. LLM Document Judgments (strict JSON, quote-verified, dual-run conservative)
CREATE TABLE IF NOT EXISTS llm_judgments (
    run_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    module TEXT NOT NULL,
    model_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    run1_json TEXT NOT NULL,
    run2_json TEXT NOT NULL,
    combined_json TEXT NOT NULL,
    quote_match_rate REAL NOT NULL,
    status TEXT NOT NULL,
    source_doc_hashes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, symbol, module)
);

-- 7. Deterministic Code Valuations (DCF / Excess-Return / Reverse DCF)
CREATE TABLE IF NOT EXISTS valuations (
    run_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    method TEXT NOT NULL,
    cmp REAL NOT NULL,
    bear_fv REAL,
    base_fv REAL,
    bull_fv REAL,
    dcf_fv REAL,
    pe_fv REAL,
    reverse_dcf_implied_growth REAL,
    mos_base REAL,
    mos_wacc_shock REAL,
    pe_dcf_divergence REAL,
    bear_ratio_to_cmp REAL,
    wacc REAL,
    ke REAL,
    terminal_g REAL,
    inputs_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, symbol)
);

-- 8. Immutable Run Snapshots (inputs, outputs, git commit hash)
CREATE TABLE IF NOT EXISTS run_snapshots (
    run_id TEXT PRIMARY KEY,
    run_type TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    code_commit TEXT NOT NULL,
    gate0_status TEXT NOT NULL,
    execution_mode TEXT NOT NULL,
    inputs_hash TEXT NOT NULL,
    outputs_hash TEXT NOT NULL,
    snapshot_path TEXT NOT NULL,
    summary_json TEXT NOT NULL
);

-- Decision audit log (public paper signals / vetoes only; no private trades)
CREATE TABLE IF NOT EXISTS decision_log (
    run_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    final_status TEXT NOT NULL,
    failed_gate TEXT,
    veto_reason TEXT,
    flags_json TEXT NOT NULL,
    gate_results_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, symbol)
);

-- 9. Shareholding & Promoter Pledge filings (NSE/BSE primary or CSV import)
CREATE TABLE IF NOT EXISTS shareholding_pledge (
    symbol TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    promoter_holding_pct REAL,
    promoter_pledge_pct REAL,
    fii_pct REAL,
    dii_pct REAL,
    public_pct REAL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, as_of_date)
);

-- 10. Corporate Filings & Reg 30 Announcements + Downloaded PDF manifest
CREATE TABLE IF NOT EXISTS corporate_filings (
    symbol TEXT NOT NULL,
    filing_date TEXT NOT NULL,
    category TEXT NOT NULL,
    headline TEXT NOT NULL,
    attachment_url TEXT,
    local_path TEXT,
    sha256 TEXT,
    red_flag INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, filing_date, category, headline)
);
"""

CORE_TABLES = (
    "universe",
    "prices_eod",
    "benchmark_tri",
    "fundamentals_stage_a",
    "fundamentals_stage_b",
    "llm_judgments",
    "valuations",
    "run_snapshots",
    "decision_log",
    "shareholding_pledge",
    "corporate_filings",
)


class MarketDB:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.init_schema()

    def init_schema(self) -> None:
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "MarketDB":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def list_tables(self) -> List[str]:
        rows = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [r["name"] for r in rows]

    def upsert_universe(self, rows: Iterable[Dict[str, Any]]) -> int:
        sql = """
        INSERT INTO universe (symbol, name, isin, sector, industry, is_financial, active, source, as_of_date, fetched_at)
        VALUES (:symbol, :name, :isin, :sector, :industry, :is_financial, :active, :source, :as_of_date, :fetched_at)
        ON CONFLICT(symbol) DO UPDATE SET
            name=excluded.name,
            isin=excluded.isin,
            sector=excluded.sector,
            industry=excluded.industry,
            is_financial=excluded.is_financial,
            active=excluded.active,
            source=excluded.source,
            as_of_date=excluded.as_of_date,
            fetched_at=excluded.fetched_at
        """
        count = 0
        for row in rows:
            payload = {
                "symbol": row["symbol"],
                "name": row.get("name", row["symbol"]),
                "isin": row.get("isin"),
                "sector": row.get("sector", "Default"),
                "industry": row.get("industry"),
                "is_financial": int(bool(row.get("is_financial", False))),
                "active": int(bool(row.get("active", True))),
                "source": row["source"],
                "as_of_date": row["as_of_date"],
                "fetched_at": row["fetched_at"],
            }
            self.conn.execute(sql, payload)
            count += 1
        self.conn.commit()
        return count

    def upsert_prices(self, rows: Iterable[Dict[str, Any]]) -> int:
        sql = """
        INSERT INTO prices_eod (symbol, trade_date, open, high, low, close, adj_close, volume, traded_value_cr, source, fetched_at)
        VALUES (:symbol, :trade_date, :open, :high, :low, :close, :adj_close, :volume, :traded_value_cr, :source, :fetched_at)
        ON CONFLICT(symbol, trade_date) DO UPDATE SET
            open=excluded.open,
            high=excluded.high,
            low=excluded.low,
            close=excluded.close,
            adj_close=excluded.adj_close,
            volume=excluded.volume,
            traded_value_cr=excluded.traded_value_cr,
            source=excluded.source,
            fetched_at=excluded.fetched_at
        """
        count = 0
        for row in rows:
            self.conn.execute(sql, row)
            count += 1
        self.conn.commit()
        return count

    def upsert_benchmark_tri(
        self, index_name: str, trade_date: str, tri_value: float, source: str, fetched_at: str
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO benchmark_tri (index_name, trade_date, tri_value, source, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(index_name, trade_date) DO UPDATE SET
                tri_value=excluded.tri_value,
                source=excluded.source,
                fetched_at=excluded.fetched_at
            """,
            (index_name, trade_date, float(tri_value), source, fetched_at),
        )
        self.conn.commit()

    def upsert_fundamentals_stage_a(self, row: Dict[str, Any]) -> None:
        sql = """
        INSERT INTO fundamentals_stage_a (
            symbol, as_of_date, trailing_pe, forward_pe, pb, roe_pct, roce_pct,
            debt_to_equity_x, sales_cagr_5y_pct, market_cap_cr, beta,
            earnings_yield_pct, promoter_pledge_pct, is_unverified, source, fetched_at
        ) VALUES (
            :symbol, :as_of_date, :trailing_pe, :forward_pe, :pb, :roe_pct, :roce_pct,
            :debt_to_equity_x, :sales_cagr_5y_pct, :market_cap_cr, :beta,
            :earnings_yield_pct, :promoter_pledge_pct, :is_unverified, :source, :fetched_at
        )
        ON CONFLICT(symbol, as_of_date) DO UPDATE SET
            trailing_pe=excluded.trailing_pe,
            forward_pe=excluded.forward_pe,
            pb=excluded.pb,
            roe_pct=excluded.roe_pct,
            roce_pct=excluded.roce_pct,
            debt_to_equity_x=excluded.debt_to_equity_x,
            sales_cagr_5y_pct=excluded.sales_cagr_5y_pct,
            market_cap_cr=excluded.market_cap_cr,
            beta=excluded.beta,
            earnings_yield_pct=excluded.earnings_yield_pct,
            promoter_pledge_pct=excluded.promoter_pledge_pct,
            is_unverified=excluded.is_unverified,
            source=excluded.source,
            fetched_at=excluded.fetched_at
        """
        defaults = {
            "trailing_pe": None, "forward_pe": None, "pb": None, "roe_pct": None,
            "roce_pct": None, "debt_to_equity_x": None, "sales_cagr_5y_pct": None,
            "market_cap_cr": None, "beta": None, "earnings_yield_pct": None,
            "promoter_pledge_pct": None, "is_unverified": 1,
        }
        defaults.update(row)
        self.conn.execute(sql, defaults)
        self.conn.commit()

    def upsert_fundamentals_stage_b(self, rows: Iterable[Dict[str, Any]]) -> int:
        sql = """
        INSERT INTO fundamentals_stage_b (
            symbol, fiscal_year, consolidation_type, revenue_cr, ebit_cr, pat_cr,
            ocf_cr, capex_cr, fcf_cr, total_debt_cr, cash_cr, equity_cr, shares_cr,
            roce_pct, roe_pct, gnpa_pct, nnpa_pct, car_pct, promoter_pledge_pct,
            cross_check_status, source, as_of_date, fetched_at
        ) VALUES (
            :symbol, :fiscal_year, :consolidation_type, :revenue_cr, :ebit_cr, :pat_cr,
            :ocf_cr, :capex_cr, :fcf_cr, :total_debt_cr, :cash_cr, :equity_cr, :shares_cr,
            :roce_pct, :roe_pct, :gnpa_pct, :nnpa_pct, :car_pct, :promoter_pledge_pct,
            :cross_check_status, :source, :as_of_date, :fetched_at
        )
        ON CONFLICT(symbol, fiscal_year, consolidation_type) DO UPDATE SET
            revenue_cr=excluded.revenue_cr,
            ebit_cr=excluded.ebit_cr,
            pat_cr=excluded.pat_cr,
            ocf_cr=excluded.ocf_cr,
            capex_cr=excluded.capex_cr,
            fcf_cr=excluded.fcf_cr,
            total_debt_cr=excluded.total_debt_cr,
            cash_cr=excluded.cash_cr,
            equity_cr=excluded.equity_cr,
            shares_cr=excluded.shares_cr,
            roce_pct=excluded.roce_pct,
            roe_pct=excluded.roe_pct,
            gnpa_pct=COALESCE(excluded.gnpa_pct, fundamentals_stage_b.gnpa_pct),
            nnpa_pct=COALESCE(excluded.nnpa_pct, fundamentals_stage_b.nnpa_pct),
            car_pct=COALESCE(excluded.car_pct, fundamentals_stage_b.car_pct),
            promoter_pledge_pct=COALESCE(excluded.promoter_pledge_pct, fundamentals_stage_b.promoter_pledge_pct),
            cross_check_status=excluded.cross_check_status,
            source=excluded.source,
            as_of_date=excluded.as_of_date,
            fetched_at=excluded.fetched_at
        """
        count = 0
        for row in rows:
            defaults = {
                "consolidation_type": "CONSOLIDATED",
                "revenue_cr": None, "ebit_cr": None, "pat_cr": None, "ocf_cr": None,
                "capex_cr": None, "fcf_cr": None, "total_debt_cr": None, "cash_cr": None,
                "equity_cr": None, "shares_cr": None, "roce_pct": None, "roe_pct": None,
                "gnpa_pct": None, "nnpa_pct": None, "car_pct": None,
                "promoter_pledge_pct": None, "cross_check_status": "UNCHECKED",
            }
            defaults.update(row)
            self.conn.execute(sql, defaults)
            count += 1
        self.conn.commit()
        return count

    def record_llm_judgment(self, row: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO llm_judgments (
                run_id, symbol, module, model_name, prompt_version,
                run1_json, run2_json, combined_json, quote_match_rate,
                status, source_doc_hashes, created_at
            ) VALUES (
                :run_id, :symbol, :module, :model_name, :prompt_version,
                :run1_json, :run2_json, :combined_json, :quote_match_rate,
                :status, :source_doc_hashes, :created_at
            )
            """,
            row,
        )
        self.conn.commit()

    def record_valuation(self, row: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO valuations (
                run_id, symbol, method, cmp, bear_fv, base_fv, bull_fv,
                dcf_fv, pe_fv, reverse_dcf_implied_growth, mos_base, mos_wacc_shock,
                pe_dcf_divergence, bear_ratio_to_cmp, wacc, ke, terminal_g,
                inputs_json, created_at
            ) VALUES (
                :run_id, :symbol, :method, :cmp, :bear_fv, :base_fv, :bull_fv,
                :dcf_fv, :pe_fv, :reverse_dcf_implied_growth, :mos_base, :mos_wacc_shock,
                :pe_dcf_divergence, :bear_ratio_to_cmp, :wacc, :ke, :terminal_g,
                :inputs_json, :created_at
            )
            """,
            row,
        )
        self.conn.commit()

    def record_run_snapshot(self, row: Dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO run_snapshots (
                run_id, run_type, as_of_date, created_at, code_commit,
                gate0_status, execution_mode, inputs_hash, outputs_hash,
                snapshot_path, summary_json
            ) VALUES (
                :run_id, :run_type, :as_of_date, :created_at, :code_commit,
                :gate0_status, :execution_mode, :inputs_hash, :outputs_hash,
                :snapshot_path, :summary_json
            )
            """,
            row,
        )
        self.conn.commit()

    def record_decision(
        self,
        run_id: str,
        symbol: str,
        final_status: str,
        failed_gate: Optional[str],
        veto_reason: Optional[str],
        flags: List[str],
        gate_results: Dict[str, Any],
        created_at: str,
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO decision_log (
                run_id, symbol, final_status, failed_gate, veto_reason,
                flags_json, gate_results_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                symbol,
                final_status,
                failed_gate,
                veto_reason,
                json.dumps(flags),
                json.dumps(gate_results, default=str),
                created_at,
            ),
        )
        self.conn.commit()

    def get_active_universe(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM universe WHERE active = 1 ORDER BY symbol").fetchall()
        return [dict(r) for r in rows]

    def get_prices(self, symbol: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM prices_eod WHERE symbol = ? ORDER BY trade_date ASC", (symbol,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_latest_tri(self, index_name: str = "NIFTY_500_TRI") -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM benchmark_tri WHERE index_name = ? ORDER BY trade_date DESC LIMIT 1",
            (index_name,),
        ).fetchone()
        return dict(row) if row else None

    def get_stage_b_history(self, symbol: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT * FROM fundamentals_stage_b
            WHERE symbol = ? AND consolidation_type = 'CONSOLIDATED'
            ORDER BY fiscal_year ASC
            """,
            (symbol,),
        ).fetchall()
        return [dict(r) for r in rows]

    def upsert_shareholding(self, rows: Iterable[Dict[str, Any]]) -> int:
        sql = """
        INSERT INTO shareholding_pledge (
            symbol, as_of_date, promoter_holding_pct, promoter_pledge_pct,
            fii_pct, dii_pct, public_pct, source, fetched_at
        ) VALUES (
            :symbol, :as_of_date, :promoter_holding_pct, :promoter_pledge_pct,
            :fii_pct, :dii_pct, :public_pct, :source, :fetched_at
        )
        ON CONFLICT(symbol, as_of_date) DO UPDATE SET
            promoter_holding_pct=excluded.promoter_holding_pct,
            promoter_pledge_pct=excluded.promoter_pledge_pct,
            fii_pct=excluded.fii_pct,
            dii_pct=excluded.dii_pct,
            public_pct=excluded.public_pct,
            source=excluded.source,
            fetched_at=excluded.fetched_at
        """
        count = 0
        for row in rows:
            defaults = {
                "promoter_holding_pct": None, "promoter_pledge_pct": None,
                "fii_pct": None, "dii_pct": None, "public_pct": None,
            }
            defaults.update(row)
            self.conn.execute(sql, defaults)
            count += 1
        self.conn.commit()
        return count

    def get_latest_shareholding(self, symbol: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM shareholding_pledge WHERE symbol = ? ORDER BY as_of_date DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        return dict(row) if row else None

    def upsert_corporate_filings(self, rows: Iterable[Dict[str, Any]]) -> int:
        sql = """
        INSERT INTO corporate_filings (
            symbol, filing_date, category, headline, attachment_url,
            local_path, sha256, red_flag, source, fetched_at
        ) VALUES (
            :symbol, :filing_date, :category, :headline, :attachment_url,
            :local_path, :sha256, :red_flag, :source, :fetched_at
        )
        ON CONFLICT(symbol, filing_date, category, headline) DO UPDATE SET
            attachment_url=COALESCE(excluded.attachment_url, corporate_filings.attachment_url),
            local_path=COALESCE(excluded.local_path, corporate_filings.local_path),
            sha256=COALESCE(excluded.sha256, corporate_filings.sha256),
            red_flag=excluded.red_flag,
            source=excluded.source,
            fetched_at=excluded.fetched_at
        """
        count = 0
        for row in rows:
            defaults = {"attachment_url": None, "local_path": None, "sha256": None, "red_flag": 0}
            defaults.update(row)
            self.conn.execute(sql, defaults)
            count += 1
        self.conn.commit()
        return count

    def get_corporate_filings(self, symbol: str, limit: int = 20) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT * FROM corporate_filings
            WHERE symbol = ?
            ORDER BY filing_date DESC
            LIMIT ?
            """,
            (symbol, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_verified_llm_judgments(self) -> Dict[str, Dict[str, Any]]:
        """Load latest VERIFIED/REVIEW LLM/agent judgments per (symbol, module)."""
        rows = self.conn.execute(
            """
            SELECT symbol, module, combined_json, status, quote_match_rate
            FROM llm_judgments
            WHERE status IN ('VERIFIED', 'REVIEW')
            ORDER BY created_at ASC
            """
        ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            sym = r["symbol"]
            mod = r["module"]
            payload = json.loads(r["combined_json"])
            payload["verification_status"] = r["status"]
            payload["quote_match_rate"] = r["quote_match_rate"]
            out.setdefault(sym, {})[mod] = payload
        return out
