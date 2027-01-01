"""init_db.py — 初始化 SQLite 数据库用于投资实验室

此脚本在项目根目录下创建 ``investment_lab.db``（如果尚未存在），并创建四个表：

1. ``fundamentals``   – 保存基本面数据的 JSON，主键为 ``ticker`` + ``date``
2. ``quantitative``   – 保存量化指标（即 ``analyze_report`` 生成的 metrics），主键为 ``ticker`` + ``date``
3. ``macro``          – 保存宏观数据的 JSON，主键为 ``date``（全局宏观数据与股票无关）
4. ``sentiment``      – 保存舆情得分，主键为 ``ticker`` + ``date``

所有 JSON 列均使用 SQLite 的 ``TEXT`` 类型存储，读取时可通过 ``json.loads`` 解析。
"""

from __future__ import annotations

import json
import pathlib
import sqlite3
from datetime import datetime, timedelta

BASE_DIR = pathlib.Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"


def _connect() -> sqlite3.Connection:
    """返回一个到 ``investment_lab.db`` 的连接，若文件不存在会自动创建。"""
    conn = sqlite3.connect(DB_PATH)
    # 为了在后续可以直接存取 JSON，开启行工厂
    conn.row_factory = sqlite3.Row
    return conn


def _create_data_foundation_tables(cur: sqlite3.Cursor) -> None:
    """Create tables for free market history, macro series, SEC facts and regime data."""
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS prices_daily (
            ticker      TEXT NOT NULL,
            date        TEXT NOT NULL,
            open        REAL,
            high        REAL,
            low         REAL,
            close       REAL,
            adj_close   REAL,
            volume      REAL,
            source      TEXT NOT NULL DEFAULT 'yfinance',
            fetched_at  TEXT NOT NULL,
            PRIMARY KEY (ticker, date)
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_prices_daily_date ON prices_daily(date)")
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS macro_series (
            series_id   TEXT NOT NULL,
            date        TEXT NOT NULL,
            value       REAL NOT NULL,
            source      TEXT NOT NULL DEFAULT 'FRED',
            fetched_at  TEXT NOT NULL,
            PRIMARY KEY (series_id, date)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sec_fundamentals (
            ticker          TEXT NOT NULL,
            cik             TEXT NOT NULL,
            taxonomy        TEXT NOT NULL,
            concept         TEXT NOT NULL,
            unit            TEXT NOT NULL,
            period_start    TEXT NOT NULL DEFAULT '',
            period_end      TEXT NOT NULL,
            fiscal_year     INTEGER,
            fiscal_period   TEXT,
            form            TEXT NOT NULL DEFAULT '',
            filed           TEXT NOT NULL DEFAULT '',
            value           REAL,
            accession       TEXT NOT NULL DEFAULT '',
            frame           TEXT,
            fetched_at      TEXT NOT NULL,
            PRIMARY KEY (ticker, taxonomy, concept, unit, period_start, period_end, form, filed, accession)
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sec_fundamentals_lookup ON sec_fundamentals(ticker, concept, period_end)")
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS market_regime_daily (
            date                    TEXT PRIMARY KEY,
            spy_close               REAL,
            spy_ma20                REAL,
            spy_ma50                REAL,
            spy_ma200               REAL,
            spy_above_ma200         INTEGER,
            qqq_close               REAL,
            qqq_ma20                REAL,
            qqq_ma50                REAL,
            qqq_ma200               REAL,
            qqq_above_ma200         INTEGER,
            vix_close               REAL,
            vix3m_close             REAL,
            vix_term_ratio          REAL,
            hy_oas                  REAL,
            baa10y                  REAL,
            dgs10                   REAL,
            real_yield_10y          REAL,
            yield_curve_10y2y       REAL,
            rsp_spy_ratio           REAL,
            rsp_spy_20d_change      REAL,
            spy_drawdown_252d       REAL,
            qqq_drawdown_252d       REAL,
            computed_at             TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS ingest_runs (
            run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
            task            TEXT NOT NULL,
            started_at      TEXT NOT NULL,
            finished_at     TEXT,
            status          TEXT,
            rows_written    INTEGER NOT NULL DEFAULT 0,
            message         TEXT
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS corporate_actions (
            ticker      TEXT NOT NULL,
            date        TEXT NOT NULL,
            action_type TEXT NOT NULL,
            value       REAL NOT NULL,
            source      TEXT NOT NULL DEFAULT 'yfinance',
            fetched_at  TEXT NOT NULL,
            PRIMARY KEY (ticker, date, action_type)
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS valuation_daily (
            date                    TEXT NOT NULL,
            ticker                  TEXT NOT NULL,
            price                   REAL,
            eps_ttm                 REAL,
            revenue_ttm             REAL,
            shares_outstanding      REAL,
            book_value_per_share    REAL,
            pe_ttm                  REAL,
            pb                      REAL,
            ps                      REAL,
            shares_source           TEXT,
            eps_source              TEXT,
            revenue_source          TEXT,
            pe_percentile_2y        REAL,
            pe_percentile_3y        REAL,
            pe_percentile_5y        REAL,
            pb_percentile_2y        REAL,
            pb_percentile_3y        REAL,
            pb_percentile_5y        REAL,
            ps_percentile_2y        REAL,
            ps_percentile_3y        REAL,
            ps_percentile_5y        REAL,
            latest_filed            TEXT,
            computed_at             TEXT NOT NULL,
            PRIMARY KEY (date, ticker)
        )
        """
    )
    cur.execute("CREATE INDEX IF NOT EXISTS idx_valuation_lookup ON valuation_daily(ticker, date)")
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS portfolio_state (
            id                  INTEGER PRIMARY KEY CHECK (id = 1),
            high_water_mark     REAL NOT NULL,
            last_equity         REAL NOT NULL,
            last_drawdown       REAL,
            updated_at          TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS company_snapshot (
            ticker              TEXT PRIMARY KEY,
            shares_outstanding  REAL,
            market_cap          REAL,
            price               REAL,
            trailing_eps        REAL,
            total_revenue       REAL,
            book_value          REAL,
            source              TEXT NOT NULL,
            fetched_at          TEXT NOT NULL
        )
        """
    )
    # Lightweight migrations for databases created before new regime columns.
    regime_cols = {row[1] for row in cur.execute("PRAGMA table_info(market_regime_daily)")}
    for name in ("baa10y", "spy_ma20", "spy_ma50", "qqq_ma20", "qqq_ma50"):
        if name not in regime_cols:
            cur.execute(f"ALTER TABLE market_regime_daily ADD COLUMN {name} REAL")
    valuation_cols = {row[1] for row in cur.execute("PRAGMA table_info(valuation_daily)")}
    for name in (
        "pe_percentile_2y", "pe_percentile_3y",
        "pb_percentile_2y", "pb_percentile_3y",
        "ps_percentile_2y", "ps_percentile_3y",
    ):
        if name not in valuation_cols:
            cur.execute(f"ALTER TABLE valuation_daily ADD COLUMN {name} REAL")
    if "shares_source" not in valuation_cols:
        cur.execute("ALTER TABLE valuation_daily ADD COLUMN shares_source TEXT")
    if "eps_source" not in valuation_cols:
        cur.execute("ALTER TABLE valuation_daily ADD COLUMN eps_source TEXT")
    if "revenue_source" not in valuation_cols:
        cur.execute("ALTER TABLE valuation_daily ADD COLUMN revenue_source TEXT")


def ensure_data_foundation_tables(conn: sqlite3.Connection) -> None:
    """Ensure the free-data tables exist on an existing connection."""
    cur = conn.cursor()
    _create_data_foundation_tables(cur)
    conn.commit()


def init_db() -> None:
    """创建所需的表结构（如果尚未存在）。"""
    conn = _connect()
    cur = conn.cursor()

    # 基本面表
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS fundamentals (
            ticker TEXT NOT NULL,
            date   TEXT NOT NULL,
            data   TEXT NOT NULL,
            PRIMARY KEY (ticker, date)
        )
        """
    )

    # 量化指标表（来自 analyze_report）
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS quantitative (
            ticker  TEXT NOT NULL,
            date    TEXT NOT NULL,
            metrics TEXT NOT NULL,
            PRIMARY KEY (ticker, date)
        )
        """
    )

    # 宏观数据表（全局）
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS macro (
            date TEXT PRIMARY KEY,
            data TEXT NOT NULL
        )
        """
    )

    # 舆情得分表
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sentiment (
            ticker TEXT NOT NULL,
            date   TEXT NOT NULL,
            score  REAL NOT NULL,
            PRIMARY KEY (ticker, date)
        )
        """
    )

    # ticker_metrics 表 — 每日每标的的量化分析结构化数据（与 ticker_data.csv 字段对齐）
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS ticker_metrics (
            Date                TEXT NOT NULL,
            Ticker              TEXT NOT NULL,
            Status              TEXT,
            Entry_Ref           REAL,
            RR_Ratio            TEXT,
            Kelly_Pct           REAL,
            Close_Price         REAL,
            Trend_State         TEXT,
            RSI                 REAL,
            IV_Rank             REAL,
            Crowding_Index      REAL,
            Crowding_Label      TEXT,
            Max_Corr_R2         REAL,
            Breakeven_Days      REAL,
            Win_Prob_10d        REAL,
            Risk_Loss_10d       REAL,
            Target_Prob_10d     REAL,
            Target_Median_10d   REAL,
            Win_Prob_20d        REAL,
            Risk_Loss_20d       REAL,
            Target_Prob_20d     REAL,
            Target_Median_20d   REAL,
            Win_Prob_60d        REAL,
            Risk_Loss_60d       REAL,
            Target_Prob_60d     REAL,
            Target_Median_60d   REAL,
            ATR_14              REAL,
            Hard_Stop_Loss      REAL,
            Target_Aggressive   REAL,
            RR_Score            REAL,
            PE_Percentile       REAL,
            IV_Status           TEXT,
            SPY_State           TEXT,
            Alpha_vs_SPY        REAL,
            Corr_vs_SPY         REAL,
            Action              TEXT,
            PRIMARY KEY (Date, Ticker)
        )
        """
    )

    _create_data_foundation_tables(cur)
    conn.commit()
    conn.close()


def clean_old_quantitative(ticker: str) -> None:
    """删除指定 ticker 在 quantitative 表中超过两年的历史记录。"""
    conn = _connect()
    cur = conn.cursor()
    cutoff = (datetime.now() - timedelta(days=730)).date().isoformat()
    cur.execute(
        "DELETE FROM quantitative WHERE ticker=? AND date < ?",
        (ticker, cutoff),
    )
    conn.commit()
    conn.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="初始化或清理 investment_lab.db")
    parser.add_argument("--init", action="store_true", help="创建数据库及表结构（默认）")
    parser.add_argument("--clean", action="store_true", help="清理超过 2 年的历史数据")
    args = parser.parse_args()

    if args.clean:
        # 清理旧数据
        conn = _connect()
        cur = conn.cursor()
        cutoff = (datetime.now() - timedelta(days=730)).date().isoformat()  # 2 年前
        tables = ["fundamentals", "quantitative", "macro", "sentiment"]
        for tbl in tables:
            # 对于 macro 表仅有 date 列，其他表有 ticker+date
            if tbl == "macro":
                cur.execute(f"DELETE FROM {tbl} WHERE date < ?", (cutoff,))
            else:
                cur.execute(f"DELETE FROM {tbl} WHERE date < ?", (cutoff,))
        conn.commit()
        conn.close()
        print(f"已清理 {cutoff} 之前的历史数据")
    else:
        init_db()
        print(f"SQLite DB 已初始化: {DB_PATH}")
