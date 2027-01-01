#!/usr/bin/env python3
"""Build point-in-time valuation history from SEC reported facts and daily prices.

Output table ``valuation_daily`` contains trailing-twelve-month EPS/revenue,
book value per share, PE/PB/PS and rolling 5-year percentile ranks.  Facts are
used only after their filing date, so the table can be merged by date without
look-ahead.  Split adjustments align old per-share facts with split-adjusted
Yahoo closes.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import yfinance as yf

from init_db import ensure_data_foundation_tables

BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"
WATCHLIST_FILE = BASE_DIR / "data" / "watchlist.csv"

SKIP_TICKERS = {"SPY", "QQQ", "RSP", "IAU", "VTIP", "^VIX", "^VIX3M"}
ADR_FACTORS = {"TSM": 5.0}

EPS_CONCEPTS = (
    "EarningsPerShareDiluted",
    "DilutedEarningsLossPerShare",
    "EarningsPerShareBasic",
    "BasicEarningsLossPerShare",
)
REVENUE_CONCEPTS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "Revenues",
    "Revenue",
    "SalesRevenueNet",
)
EQUITY_CONCEPTS = ("StockholdersEquity", "Equity")
SHARE_CONCEPTS = ("CommonStockSharesOutstanding", "EntityCommonStockSharesOutstanding")
PERCENTILE_WINDOWS = {"2y": 504, "3y": 756, "5y": 1260}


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


def ensure_splits(conn: sqlite3.Connection, tickers: Iterable[str], refresh: bool = False) -> None:
    cur = conn.cursor()
    for ticker in tickers:
        existing = cur.execute(
            "SELECT COUNT(*) FROM corporate_actions WHERE ticker=?", (ticker,)
        ).fetchone()[0]
        if existing and not refresh:
            continue
        if refresh:
            cur.execute("DELETE FROM corporate_actions WHERE ticker=?", (ticker,))
        rows: list[tuple[Any, ...]] = []
        now = utc_now()
        try:
            splits = yf.Ticker(ticker).splits
            for idx, factor in splits.items():
                if pd.isna(factor):
                    continue
                rows.append(
                    (
                        ticker,
                        pd.Timestamp(idx).date().isoformat(),
                        "split",
                        float(factor),
                        "yfinance",
                        now,
                    )
                )
        except Exception as exc:
            print(f"[WARN] {ticker}: splits fetch failed: {str(exc)[:100]}")
            continue
        # Marker so tickers with no splits are not fetched again every run.
        rows.append((ticker, "1900-01-01", "split_checked", 0.0, "yfinance", now))
        cur.executemany(
            """
            INSERT OR REPLACE INTO corporate_actions
                (ticker, date, action_type, value, source, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
        time.sleep(0.1)


def get_splits(conn: sqlite3.Connection, ticker: str) -> list[tuple[str, float]]:
    rows = conn.execute(
        "SELECT date, value FROM corporate_actions WHERE ticker=? AND action_type='split' ORDER BY date",
        (ticker,),
    ).fetchall()
    return [(str(r[0])[:10], float(r[1])) for r in rows if float(r[1]) > 0]


def split_divisor(splits: list[tuple[str, float]], filed: str) -> float:
    divisor = 1.0
    for split_date, factor in splits:
        if split_date > filed:
            divisor *= factor
    return divisor


def _duration_days(start: str, end: str) -> int:
    return (pd.Timestamp(end) - pd.Timestamp(start)).days


def ttm_value(rows: list[dict[str, Any]], asof: str) -> tuple[float | None, str | None]:
    """Latest trailing-twelve-month value using YTD + prior FY - prior YTD."""
    facts = [
        r
        for r in rows
        if r["start"] and r["filed"] <= asof and r["end"] <= asof
        and 30 <= _duration_days(r["start"], r["end"]) <= 400
    ]
    if not facts:
        return None, None
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for f in facts:
        key = (f["start"], f["end"])
        if key not in dedup or f["filed"] >= dedup[key]["filed"]:
            dedup[key] = f
    facts = list(dedup.values())

    def annual_at(end: str) -> dict[str, Any] | None:
        candidates = [
            f
            for f in facts
            if 330 <= _duration_days(f["start"], f["end"]) <= 400
            and abs((pd.Timestamp(f["end"]) - pd.Timestamp(end)).days) <= 20
        ]
        return max(candidates, key=lambda x: x["filed"]) if candidates else None

    latest_end = max(f["end"] for f in facts)
    annual = annual_at(latest_end)
    if annual:
        return annual["value"], annual["end"]

    ytds = [f for f in facts if f["end"] == latest_end and _duration_days(f["start"], f["end"]) < 330]
    if not ytds:
        return None, None
    current = max(ytds, key=lambda x: x["filed"])
    start = pd.Timestamp(current["start"])
    end = pd.Timestamp(current["end"])
    prev_annual = annual_at((start - pd.Timedelta(days=1)).strftime("%Y-%m-%d"))
    if not prev_annual:
        fallback = max(
            (f for f in facts if 330 <= _duration_days(f["start"], f["end"]) <= 400),
            key=lambda x: x["end"],
            default=None,
        )
        return (fallback["value"], fallback["end"]) if fallback else (None, None)
    prior_start = start - pd.Timedelta(days=365)
    prior_end = end - pd.Timedelta(days=365)
    prev_ytds = [
        f
        for f in facts
        if abs((pd.Timestamp(f["start"]) - prior_start).days) <= 15
        and abs((pd.Timestamp(f["end"]) - prior_end).days) <= 15
    ]
    if not prev_ytds:
        return None, None
    prev_ytd = max(prev_ytds, key=lambda x: x["filed"])
    return current["value"] + prev_annual["value"] - prev_ytd["value"], current["end"]


def _flow_rows(
    facts: pd.DataFrame,
    concept: str,
    unit_predicate: Any,
    splits: list[tuple[str, float]],
    per_share: bool,
) -> list[dict[str, Any]]:
    sub = facts[
        (facts["concept"] == concept)
        & facts["unit"].map(unit_predicate)
        & facts["period_start"].astype(str).ne("")
    ]
    rows: list[dict[str, Any]] = []
    for r in sub.itertuples(index=False):
        filed = str(r.filed or "")[:10]
        end = str(r.period_end or "")[:10]
        start = str(r.period_start or "")[:10]
        if not filed or not end or not start:
            continue
        try:
            value = float(r.value)
        except (TypeError, ValueError):
            continue
        if per_share:
            value = value / split_divisor(splits, filed)
        rows.append({"start": start, "end": end, "filed": filed, "value": value})
    return rows


def _instant_value(
    facts: pd.DataFrame,
    concepts: Iterable[str],
    unit_predicate: Any,
    asof: str,
    shares: bool = False,
    splits: list[tuple[str, float]] | None = None,
) -> float | None:
    for concept in concepts:
        sub = facts[
            (facts["concept"] == concept)
            & facts["unit"].map(unit_predicate)
            & facts["period_start"].astype(str).eq("")
            & facts["filed"].astype(str).le(asof)
            & facts["period_end"].astype(str).le(asof)
        ]
        if sub.empty:
            continue
        sub = sub.sort_values(["period_end", "filed"])
        row = sub.iloc[-1]
        try:
            value = float(row["value"])
        except (TypeError, ValueError):
            continue
        if shares:
            filed = str(row["filed"])[:10]
            value *= split_divisor(splits or [], filed)
        return value
    return None


def get_company_snapshot(conn: sqlite3.Connection, ticker: str) -> dict[str, Any] | None:
    """Cached yfinance company snapshot used only when SEC share data is absent."""
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM company_snapshot WHERE ticker=?", (ticker,)).fetchone()
    if row is not None:
        return dict(row)
    try:
        info = yf.Ticker(ticker).info
    except Exception as exc:
        print(f"[WARN] {ticker}: yfinance company snapshot failed: {str(exc)[:100]}")
        return None
    price = info.get("currentPrice") or info.get("regularMarketPrice")
    if price is None:
        px = conn.execute(
            "SELECT close FROM prices_daily WHERE ticker=? ORDER BY date DESC LIMIT 1", (ticker,)
        ).fetchone()
        price = px[0] if px else None
    record = {
        "ticker": ticker,
        "shares_outstanding": info.get("sharesOutstanding"),
        "market_cap": info.get("marketCap"),
        "price": price,
        "trailing_eps": info.get("trailingEps"),
        "total_revenue": info.get("totalRevenue"),
        "book_value": info.get("bookValue"),
        "source": "yfinance",
        "fetched_at": utc_now(),
    }
    conn.execute(
        """
        INSERT OR REPLACE INTO company_snapshot
            (ticker, shares_outstanding, market_cap, price, trailing_eps, total_revenue, book_value, source, fetched_at)
        VALUES (:ticker, :shares_outstanding, :market_cap, :price, :trailing_eps, :total_revenue, :book_value, :source, :fetched_at)
        """,
        record,
    )
    conn.commit()
    return record


def build_snapshots(conn: sqlite3.Connection, ticker: str) -> pd.DataFrame:
    facts = pd.read_sql_query(
        """
        SELECT concept, unit, period_start, period_end, filed, value
        FROM sec_fundamentals WHERE ticker=? AND value IS NOT NULL
        """,
        conn,
        params=(ticker,),
    )
    if facts.empty:
        return pd.DataFrame()
    for col in ("concept", "unit", "period_start", "period_end", "filed"):
        facts[col] = facts[col].fillna("").astype(str)
        if col in ("period_start", "period_end", "filed"):
            facts[col] = facts[col].str.slice(0, 10)
    splits = get_splits(conn, ticker)
    fact_dates = sorted({str(x)[:10] for x in facts["filed"].dropna() if str(x)[:10]})
    usd = lambda u: "USD" in str(u).upper()
    eps_unit = lambda u: "USD" in str(u).upper() and "SHARE" in str(u).upper()
    share_unit = lambda u: "share" in str(u).lower()

    eps_series = [
        (concept, _flow_rows(facts, concept, eps_unit, splits, True))
        for concept in EPS_CONCEPTS
    ]
    rev_series = [
        (concept, _flow_rows(facts, concept, usd, splits, False))
        for concept in REVENUE_CONCEPTS
    ]

    has_sec_shares = not facts[
        (facts["concept"].isin(SHARE_CONCEPTS))
        & facts["unit"].map(share_unit)
    ].empty
    yf_shares: float | None = None
    shares_source_fallback: str | None = None
    company_snap: dict[str, Any] | None = None
    if not has_sec_shares:
        snapshot = get_company_snapshot(conn, ticker)
        company_snap = snapshot
        if snapshot:
            raw_shares = snapshot.get("shares_outstanding")
            market_cap = snapshot.get("market_cap")
            snapshot_price = snapshot.get("price")
            implied_shares = None
            if market_cap and snapshot_price and float(snapshot_price) > 0:
                implied_shares = float(market_cap) / float(snapshot_price)
            if raw_shares and float(raw_shares) > 0:
                yf_shares = float(raw_shares)
                shares_source_fallback = "yfinance_shares"
            # Market cap / price is more consistent with yfinance's bookValue when
            # the raw sharesOutstanding field and marketCap disagree materially.
            if implied_shares and (
                yf_shares is None or abs(implied_shares / yf_shares - 1.0) > 0.20
            ):
                yf_shares = implied_shares
                shares_source_fallback = "yfinance_market_cap"

    snapshots: list[dict[str, Any]] = []
    for asof in fact_dates:
        eps_best: tuple[float, str] | None = None
        for _, rows in eps_series:
            value, end = ttm_value(rows, asof)
            if value is not None and (eps_best is None or str(end) >= eps_best[1]):
                eps_best = (value, str(end))

        rev_best: tuple[float, str] | None = None
        for _, rows in rev_series:
            value, end = ttm_value(rows, asof)
            if value is not None and (rev_best is None or str(end) > rev_best[1]):
                rev_best = (value, str(end))

        equity = _instant_value(facts, EQUITY_CONCEPTS, lambda u: str(u) == "USD", asof)
        shares_sec = _instant_value(facts, SHARE_CONCEPTS, share_unit, asof, shares=True, splits=splits)
        if shares_sec is not None:
            shares = shares_sec
            shares_source = "SEC"
        elif yf_shares is not None:
            shares = yf_shares
            shares_source = shares_source_fallback or "yfinance_current"
        else:
            shares = None
            shares_source = None
        factor = ADR_FACTORS.get(ticker, 1.0)
        eps_value = eps_best[0] * factor if eps_best else None
        revenue_value = rev_best[0] if rev_best else None
        eps_source = "SEC" if eps_value is not None else None
        revenue_source = "SEC" if revenue_value is not None else None
        # For newly listed companies with incomplete SEC TTM history, use the
        # cached current yfinance snapshot only for the latest filing date.
        if asof == fact_dates[-1] and company_snap:
            if eps_value is None and company_snap.get("trailing_eps") is not None:
                eps_value = float(company_snap["trailing_eps"]) * factor
                eps_source = "yfinance_current"
            if revenue_value is None and company_snap.get("total_revenue") is not None:
                revenue_value = float(company_snap["total_revenue"])
                revenue_source = "yfinance_current"
        book_value = (equity / shares * factor) if equity is not None and shares and shares > 0 else None
        revenue_per_share = (revenue_value / shares * factor) if revenue_value is not None and shares and shares > 0 else None
        snapshots.append(
            {
                "filed": asof,
                "eps_ttm": eps_value,
                "revenue_ttm": revenue_value,
                "eps_source": eps_source,
                "revenue_source": revenue_source,
                "shares_outstanding": shares,
                "shares_source": shares_source,
                "book_value_per_share": book_value,
                "revenue_per_share": revenue_per_share,
            }
        )
    return pd.DataFrame(snapshots)


def build_ticker_valuation(conn: sqlite3.Connection, ticker: str, min_periods: int = 252) -> pd.DataFrame:
    prices = pd.read_sql_query(
        "SELECT date, close AS price FROM prices_daily WHERE ticker=? ORDER BY date",
        conn,
        params=(ticker,),
    )
    snapshots = build_snapshots(conn, ticker)
    if prices.empty or snapshots.empty:
        return pd.DataFrame()
    prices["date_dt"] = pd.to_datetime(prices["date"])
    snapshots["filed_dt"] = pd.to_datetime(snapshots["filed"])
    snapshots = snapshots.sort_values("filed_dt")
    merged = pd.merge_asof(
        prices.sort_values("date_dt"),
        snapshots[["filed_dt", "eps_ttm", "revenue_ttm", "eps_source", "revenue_source", "shares_outstanding", "shares_source", "book_value_per_share", "revenue_per_share"]],
        left_on="date_dt",
        right_on="filed_dt",
        direction="backward",
    )
    merged = merged[merged["filed_dt"].notna()].copy()
    merged["ticker"] = ticker
    merged["pe_ttm"] = (merged["price"] / merged["eps_ttm"]).where(merged["eps_ttm"] > 0)
    merged["pb"] = (merged["price"] / merged["book_value_per_share"]).where(merged["book_value_per_share"] > 0)
    merged["ps"] = (merged["price"] / merged["revenue_per_share"]).where(merged["revenue_per_share"] > 0)
    for label, window in PERCENTILE_WINDOWS.items():
        for ratio_col, ratio_label in (("pe_ttm", "pe"), ("pb", "pb"), ("ps", "ps")):
            out_col = f"{ratio_label}_percentile_{label}"
            merged[out_col] = merged[ratio_col].rolling(window, min_periods=min_periods).rank(pct=True) * 100.0
    merged["latest_filed"] = merged["filed_dt"].dt.strftime("%Y-%m-%d")
    return merged


def _start_run(conn: sqlite3.Connection) -> int:
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO ingest_runs (task, started_at, status) VALUES (?, ?, ?)",
        ("valuation_history", utc_now(), "running"),
    )
    conn.commit()
    return int(cur.lastrowid)


def _finish_run(conn: sqlite3.Connection, run_id: int, status: str, rows: int, message: str) -> None:
    conn.execute(
        "UPDATE ingest_runs SET finished_at=?, status=?, rows_written=?, message=? WHERE run_id=?",
        (utc_now(), status, rows, message[:2000], run_id),
    )
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用 SEC 历史财务和行情构建真实估值分位表")
    parser.add_argument("--tickers", help="逗号分隔；默认 watchlist")
    parser.add_argument("--refresh-splits", action="store_true")
    parser.add_argument("--min-periods", type=int, default=252)
    args = parser.parse_args(argv)

    tickers = (
        [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
        if args.tickers
        else read_watchlist()
    )
    tickers = [t for t in tickers if t not in SKIP_TICKERS]

    conn = sqlite3.connect(DB_PATH)
    ensure_data_foundation_tables(conn)
    ensure_splits(conn, tickers, refresh=args.refresh_splits)
    run_id = _start_run(conn)
    frames: list[pd.DataFrame] = []
    failures: list[str] = []
    try:
        for ticker in tickers:
            try:
                df = build_ticker_valuation(conn, ticker, min_periods=args.min_periods)
                if df.empty:
                    print(f"[SKIP] {ticker}: 无足够的 SEC/价格数据")
                    continue
                frames.append(df)
                latest = df.iloc[-1]
                print(
                    f"[OK] {ticker}: rows={len(df)} last={latest['date']} "
                    f"PE={latest['pe_ttm'] if pd.notna(latest['pe_ttm']) else 'NA'} "
                    f"PE_pct_3y={latest['pe_percentile_3y'] if pd.notna(latest['pe_percentile_3y']) else 'NA'}"
                )
            except Exception as exc:
                failures.append(f"{ticker}: {str(exc)[:120]}")
                print(f"[WARN] {ticker}: {exc}")
        if frames:
            all_df = pd.concat(frames, ignore_index=True)
            cur = conn.cursor()
            cur.execute("DELETE FROM valuation_daily")
            rows = []
            now = utc_now()
            for r in all_df.itertuples(index=False):
                rows.append(
                    (
                        r.date,
                        r.ticker,
                        None if pd.isna(r.price) else float(r.price),
                        None if pd.isna(r.eps_ttm) else float(r.eps_ttm),
                        None if pd.isna(r.revenue_ttm) else float(r.revenue_ttm),
                        None if pd.isna(r.shares_outstanding) else float(r.shares_outstanding),
                        None if pd.isna(r.book_value_per_share) else float(r.book_value_per_share),
                        None if pd.isna(r.pe_ttm) else float(r.pe_ttm),
                        None if pd.isna(r.pb) else float(r.pb),
                        None if pd.isna(r.ps) else float(r.ps),
                        r.shares_source if not pd.isna(r.shares_source) else None,
                        r.eps_source if not pd.isna(r.eps_source) else None,
                        r.revenue_source if not pd.isna(r.revenue_source) else None,
                        None if pd.isna(r.pe_percentile_2y) else float(r.pe_percentile_2y),
                        None if pd.isna(r.pe_percentile_3y) else float(r.pe_percentile_3y),
                        None if pd.isna(r.pe_percentile_5y) else float(r.pe_percentile_5y),
                        None if pd.isna(r.pb_percentile_2y) else float(r.pb_percentile_2y),
                        None if pd.isna(r.pb_percentile_3y) else float(r.pb_percentile_3y),
                        None if pd.isna(r.pb_percentile_5y) else float(r.pb_percentile_5y),
                        None if pd.isna(r.ps_percentile_2y) else float(r.ps_percentile_2y),
                        None if pd.isna(r.ps_percentile_3y) else float(r.ps_percentile_3y),
                        None if pd.isna(r.ps_percentile_5y) else float(r.ps_percentile_5y),
                        r.latest_filed,
                        now,
                    )
                )
            cur.executemany(
                """
                INSERT OR REPLACE INTO valuation_daily
                    (date, ticker, price, eps_ttm, revenue_ttm, shares_outstanding,
                     book_value_per_share, pe_ttm, pb, ps, shares_source, eps_source, revenue_source,
                     pe_percentile_2y, pe_percentile_3y, pe_percentile_5y,
                     pb_percentile_2y, pb_percentile_3y, pb_percentile_5y,
                     ps_percentile_2y, ps_percentile_3y, ps_percentile_5y,
                     latest_filed, computed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
        else:
            rows = []
        status = "partial" if failures else "ok"
        _finish_run(conn, run_id, status, len(rows), "; ".join(failures))
        print(f"[DB] valuation_daily: rows={conn.execute('SELECT COUNT(*) FROM valuation_daily').fetchone()[0]}")
        print(f"[DB] tickers={conn.execute('SELECT COUNT(DISTINCT ticker) FROM valuation_daily').fetchone()[0]}")
    except Exception as exc:
        print(f"[ERR] valuation build failed: {exc}")
        _finish_run(conn, run_id, "failed", 0, str(exc))
        conn.close()
        return 1
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
