#!/usr/bin/env python3
"""Download free daily market history, FRED series and derive a market-regime table.

Sources:
- Yahoo Finance via yfinance (prices for watchlist + benchmarks)
- FRED graph CSV (no API key required): VIX, HY OAS, Treasury yields

The script is safe to run repeatedly: all writes are INSERT OR REPLACE keyed
by (ticker, date) or (series_id, date).  ``--period 3mo`` is suitable for a
daily incremental update after the initial ``--period 10y`` backfill.
"""

from __future__ import annotations

import argparse
import csv
import io
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import requests
import yfinance as yf

from init_db import ensure_data_foundation_tables

BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"
WATCHLIST_FILE = BASE_DIR / "data" / "watchlist.csv"

BENCHMARKS = ("SPY", "QQQ", "RSP", "^VIX", "^VIX3M")
FRED_SERIES = ("VIXCLS", "BAMLH0A0HYM2", "BAA10Y", "DGS10", "DFII10", "T10Y2Y")
# FRED's graph endpoint closes connections for some non-browser User-Agent strings.
USER_AGENT = "Mozilla/5.0 AI_Investment_Lab research"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_watchlist() -> list[str]:
    if not WATCHLIST_FILE.is_file():
        return []
    text = WATCHLIST_FILE.read_text(encoding="utf-8").strip()
    return [
        s.strip().upper()
        for s in text.replace("\r\n", ",").replace("\n", ",").replace("\r", ",").split(",")
        if s.strip()
    ]


def _get_series(df: pd.DataFrame, field: str) -> pd.Series | None:
    """Extract a yfinance field from either flat or MultiIndex columns."""
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        level0 = df.columns.get_level_values(0)
        if field not in level0:
            return None
        value = df[field]
        if isinstance(value, pd.DataFrame):
            value = value.iloc[:, 0]
        return value
    if field not in df.columns:
        return None
    return df[field]


def _num(v: Any) -> float | None:
    try:
        if v is None or pd.isna(v):
            return None
        return float(v)
    except Exception:
        return None


def download_prices(
    conn: sqlite3.Connection, tickers: Iterable[str], period: str
) -> tuple[int, list[str], list[str]]:
    cur = conn.cursor()
    total = 0
    ok: list[str] = []
    failed: list[str] = []
    for symbol in tickers:
        now = utc_now()
        df = None
        last_error = ""
        for attempt in range(2):
            try:
                df = yf.download(
                    symbol,
                    period=period,
                    interval="1d",
                    progress=False,
                    auto_adjust=False,
                    actions=False,
                    timeout=30,
                    threads=False,
                )
                if df is not None and not df.empty:
                    break
                last_error = "empty response"
            except Exception as exc:  # network/rate-limit errors should not abort other tickers
                last_error = str(exc)[:120]
            time.sleep(0.5 * (attempt + 1))
        if df is None or df.empty:
            failed.append(f"{symbol}: {last_error or 'no rows'}")
            continue

        series = {
            "open": _get_series(df, "Open"),
            "high": _get_series(df, "High"),
            "low": _get_series(df, "Low"),
            "close": _get_series(df, "Close"),
            "adj_close": _get_series(df, "Adj Close"),
            "volume": _get_series(df, "Volume"),
        }
        if series["close"] is None:
            failed.append(f"{symbol}: Close column missing")
            continue

        rows = []
        for idx in df.index:
            row_date = pd.Timestamp(idx).date().isoformat()
            close = _num(series["close"].loc[idx])
            if close is None:
                continue
            adj = _num(series["adj_close"].loc[idx]) if series["adj_close"] is not None else close
            rows.append(
                (
                    symbol,
                    row_date,
                    _num(series["open"].loc[idx]) if series["open"] is not None else None,
                    _num(series["high"].loc[idx]) if series["high"] is not None else None,
                    _num(series["low"].loc[idx]) if series["low"] is not None else None,
                    close,
                    adj,
                    _num(series["volume"].loc[idx]) if series["volume"] is not None else None,
                    "yfinance",
                    now,
                )
            )
        if rows:
            cur.executemany(
                """
                INSERT OR REPLACE INTO prices_daily
                    (ticker, date, open, high, low, close, adj_close, volume, source, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
            total += len(rows)
            ok.append(symbol)
        time.sleep(0.15)
    return total, ok, failed


def download_macro(conn: sqlite3.Connection) -> tuple[int, list[str], list[str]]:
    cur = conn.cursor()
    total = 0
    ok: list[str] = []
    failed: list[str] = []
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv"
    for series_id in FRED_SERIES:
        now = utc_now()
        response = None
        last_error = ""
        for attempt in range(2):
            try:
                response = requests.get(
                    url,
                    params={"id": series_id},
                    headers={"User-Agent": USER_AGENT},
                    timeout=60,
                )
                response.raise_for_status()
                break
            except Exception as exc:
                last_error = str(exc)[:120]
                response = None
                time.sleep(1.0 * (attempt + 1))
        if response is None:
            failed.append(f"{series_id}: {last_error}")
            continue
        rows = []
        reader = csv.reader(io.StringIO(response.text))
        header = next(reader, None)
        if not header:
            failed.append(f"{series_id}: empty response")
            continue
        for row in reader:
            if len(row) < 2:
                continue
            date, raw = row[0].strip(), row[1].strip()
            if not date or raw in ("", ".", "NA", "null"):
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            rows.append((series_id, date, value, "FRED", now))
        if rows:
            cur.executemany(
                """
                INSERT OR REPLACE INTO macro_series
                    (series_id, date, value, source, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
            total += len(rows)
            ok.append(series_id)
        else:
            failed.append(f"{series_id}: no numeric rows")
        time.sleep(0.2)
    return total, ok, failed


def build_market_regime(conn: sqlite3.Connection) -> int:
    """Derive a compact daily regime table from stored prices and macro series."""
    all_benchmarks = list(BENCHMARKS)
    placeholders = ",".join("?" for _ in all_benchmarks)
    prices = pd.read_sql_query(
        f"SELECT ticker, date, close FROM prices_daily WHERE ticker IN ({placeholders})",
        conn,
        params=all_benchmarks,
    )
    if prices.empty or "SPY" not in set(prices["ticker"]):
        print("[WARN] SPY price history missing, skip market_regime_daily")
        return 0

    close = prices.pivot_table(index="date", columns="ticker", values="close", aggfunc="last")
    close.index = pd.to_datetime(close.index)
    close = close.sort_index()
    for ticker in all_benchmarks:
        if ticker not in close.columns:
            close[ticker] = pd.NA

    # Compute each series on its own trading calendar first. VIX publishes on
    # some US market holidays; a union index would otherwise insert NaN into
    # SPY and poison the 200-day rolling window for the next 200 rows.
    spy = pd.to_numeric(close["SPY"], errors="coerce").dropna()
    base_index = spy.index
    qqq_full = pd.to_numeric(close["QQQ"], errors="coerce").dropna()
    rsp = pd.to_numeric(close["RSP"], errors="coerce").dropna().reindex(base_index)
    spy_ma20 = spy.rolling(20, min_periods=20).mean()
    spy_ma50 = spy.rolling(50, min_periods=50).mean()
    spy_ma200 = spy.rolling(200, min_periods=200).mean()
    qqq_ma20 = qqq_full.rolling(20, min_periods=20).mean().reindex(base_index)
    qqq_ma50 = qqq_full.rolling(50, min_periods=50).mean().reindex(base_index)
    qqq_ma200 = qqq_full.rolling(200, min_periods=200).mean().reindex(base_index)
    qqq = qqq_full.reindex(base_index)

    macro = pd.read_sql_query(
        "SELECT series_id, date, value FROM macro_series", conn
    )
    if not macro.empty:
        m = macro.pivot_table(index="date", columns="series_id", values="value", aggfunc="last")
        m.index = pd.to_datetime(m.index)
        m = m.sort_index()
        full_index = base_index.union(m.index).sort_values()
        m = m.reindex(full_index).ffill().reindex(base_index)
    else:
        m = pd.DataFrame(index=base_index)

    def macro_col(name: str) -> pd.Series:
        if name in m.columns:
            return pd.to_numeric(m[name], errors="coerce")
        return pd.Series(index=base_index, dtype="float64")

    vix = pd.to_numeric(close["^VIX"], errors="coerce").dropna().reindex(base_index) if "^VIX" in close else pd.Series(index=base_index, dtype="float64")
    vix3m = pd.to_numeric(close["^VIX3M"], errors="coerce").dropna().reindex(base_index) if "^VIX3M" in close else pd.Series(index=base_index, dtype="float64")
    if "VIXCLS" in m.columns:
        vix = vix.combine_first(pd.to_numeric(m["VIXCLS"], errors="coerce"))

    ratio = rsp / spy
    out = pd.DataFrame(index=base_index)
    out["spy_close"] = spy
    out["spy_ma20"] = spy_ma20
    out["spy_ma50"] = spy_ma50
    out["spy_ma200"] = spy_ma200
    out["spy_above_ma200"] = (spy > spy_ma200).astype(float).where(spy_ma200.notna())
    out["qqq_close"] = qqq
    out["qqq_ma20"] = qqq_ma20
    out["qqq_ma50"] = qqq_ma50
    out["qqq_ma200"] = qqq_ma200
    out["qqq_above_ma200"] = (qqq > qqq_ma200).astype(float).where(qqq_ma200.notna())
    out["vix_close"] = vix
    out["vix3m_close"] = vix3m
    out["vix_term_ratio"] = vix / vix3m
    out["hy_oas"] = macro_col("BAMLH0A0HYM2")
    out["baa10y"] = macro_col("BAA10Y")
    out["dgs10"] = macro_col("DGS10")
    out["real_yield_10y"] = macro_col("DFII10")
    out["yield_curve_10y2y"] = macro_col("T10Y2Y")
    out["rsp_spy_ratio"] = ratio
    out["rsp_spy_20d_change"] = ratio / ratio.shift(20) - 1.0
    out["spy_drawdown_252d"] = spy / spy.rolling(252, min_periods=1).max() - 1.0
    out["qqq_drawdown_252d"] = qqq / qqq.rolling(252, min_periods=1).max() - 1.0

    now = utc_now()
    columns = [
        "date", "spy_close", "spy_ma20", "spy_ma50", "spy_ma200", "spy_above_ma200",
        "qqq_close", "qqq_ma20", "qqq_ma50", "qqq_ma200", "qqq_above_ma200",
        "vix_close", "vix3m_close", "vix_term_ratio",
        "hy_oas", "baa10y", "dgs10", "real_yield_10y", "yield_curve_10y2y",
        "rsp_spy_ratio", "rsp_spy_20d_change",
        "spy_drawdown_252d", "qqq_drawdown_252d", "computed_at",
    ]
    rows = []
    for date, row in out.iterrows():
        rows.append(
            [date.strftime("%Y-%m-%d")]
            + [_num(row.get(c)) for c in columns[1:-1]]
            + [now]
        )
    cur = conn.cursor()
    # This table is fully derived; remove stale dates (e.g. prior calendar bugs)
    # before inserting the freshly computed dataset.
    cur.execute("DELETE FROM market_regime_daily")
    cur.executemany(
        f"""
        INSERT OR REPLACE INTO market_regime_daily ({",".join(columns)})
        VALUES ({",".join("?" for _ in columns)})
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def _start_run(conn: sqlite3.Connection, task: str) -> tuple[int, str]:
    started = utc_now()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO ingest_runs (task, started_at, status) VALUES (?, ?, ?)",
        (task, started, "running"),
    )
    conn.commit()
    return int(cur.lastrowid), started


def _finish_run(
    conn: sqlite3.Connection, run_id: int, status: str, rows: int, message: str
) -> None:
    conn.execute(
        "UPDATE ingest_runs SET finished_at=?, status=?, rows_written=?, message=? WHERE run_id=?",
        (utc_now(), status, rows, message[:2000], run_id),
    )
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="下载免费行情/宏观数据并生成市场状态表")
    parser.add_argument("--period", default="10y", help="yfinance 周期，例如 10y / 3mo / 1mo")
    parser.add_argument("--tickers", help="逗号分隔的额外/指定标的；默认 watchlist + 基准")
    parser.add_argument("--skip-prices", action="store_true")
    parser.add_argument("--skip-macro", action="store_true")
    parser.add_argument("--skip-regime", action="store_true")
    args = parser.parse_args(argv)

    if args.tickers:
        tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    else:
        tickers = read_watchlist()
        for benchmark in BENCHMARKS:
            if benchmark not in tickers:
                tickers.append(benchmark)

    conn = sqlite3.connect(DB_PATH)
    ensure_data_foundation_tables(conn)
    run_id, _ = _start_run(conn, "market_history")
    messages: list[str] = []
    total_rows = 0
    has_error = False
    try:
        if not args.skip_prices:
            n, ok, failed = download_prices(conn, tickers, args.period)
            total_rows += n
            print(f"[prices] rows={n} ok={len(ok)} failed={len(failed)}")
            if failed:
                has_error = True
                messages.append("prices failed: " + "; ".join(failed[:20]))
                for item in failed:
                    print(f"  [WARN] {item}")
        if not args.skip_macro:
            n, ok, failed = download_macro(conn)
            total_rows += n
            print(f"[macro] rows={n} ok={len(ok)} failed={len(failed)}")
            if failed:
                has_error = True
                messages.append("macro failed: " + "; ".join(failed[:20]))
                for item in failed:
                    print(f"  [WARN] {item}")
        if not args.skip_regime:
            n = build_market_regime(conn)
            total_rows += n
            print(f"[regime] rows={n}")
        status = "partial" if has_error else "ok"
        _finish_run(conn, run_id, status, total_rows, "; ".join(messages))
        cur = conn.cursor()
        for table in ("prices_daily", "macro_series", "market_regime_daily"):
            row = cur.execute(f"SELECT COUNT(*), MAX(date) FROM {table}").fetchone()
            print(f"[DB] {table}: rows={row[0]} latest={row[1]}")
    except Exception as exc:
        print(f"[ERR] market history run failed: {exc}")
        _finish_run(conn, run_id, "failed", total_rows, (str(exc) + "; " + "; ".join(messages))[:2000])
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
