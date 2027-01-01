#!/usr/bin/env python3
"""Download company facts from SEC EDGAR into the local SQLite database.

SEC EDGAR is free and authoritative for *reported* fundamentals.  The script
stores a filtered set of XBRL concepts (both us-gaap and IFRS taxonomies) with
period start/end and filing date, so later analysis can use point-in-time data
instead of only the latest snapshot.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from init_db import ensure_data_foundation_tables

BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"
WATCHLIST_FILE = BASE_DIR / "data" / "watchlist.csv"

SEC_HEADERS = {
    "User-Agent": os.environ.get(
        "SEC_USER_AGENT",
        "AI_Investment_Lab personal research (contact: local-user@example.com)",
    ),
    "Accept-Encoding": "gzip, deflate",
}

# Non-operating companies / ETFs where companyfacts is not useful here.
SKIP_TICKERS = {"SPY", "QQQ", "RSP", "IAU", "VTIP", "^VIX", "^VIX3M"}

SEC_CONCEPTS = {
    # income statement
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "Revenue",
    "CostOfRevenue",
    "CostOfGoodsAndServicesSold",
    "GrossProfit",
    "OperatingIncomeLoss",
    "ProfitLossFromOperatingActivities",
    "ResearchAndDevelopmentExpense",
    "InterestExpense",
    "NetIncomeLoss",
    "ProfitLoss",
    "EarningsPerShareBasic",
    "EarningsPerShareDiluted",
    "BasicEarningsLossPerShare",
    "DilutedEarningsLossPerShare",
    # balance sheet
    "Assets",
    "Liabilities",
    "StockholdersEquity",
    "Equity",
    "CashAndCashEquivalentsAtCarryingValue",
    "CashAndCashEquivalents",
    "LongTermDebtNoncurrent",
    "LongTermDebt",
    "Borrowings",
    "CommonStockSharesOutstanding",
    "EntityCommonStockSharesOutstanding",
    # cash flow
    "NetCashProvidedByUsedInOperatingActivities",
    "CashFlowsFromUsedInOperatingActivities",
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
}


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


def fetch_ticker_map(session: requests.Session) -> dict[str, int]:
    response = session.get(
        "https://www.sec.gov/files/company_tickers.json", timeout=30
    )
    response.raise_for_status()
    payload = response.json()
    return {row["ticker"].upper(): int(row["cik_str"]) for row in payload.values()}


def fetch_company_facts(session: requests.Session, cik: int, retries: int = 2) -> dict[str, Any]:
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = session.get(url, timeout=60)
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last_error = exc
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(str(last_error))


def extract_fact_rows(
    ticker: str,
    cik: int,
    facts: dict[str, Any],
    since: str,
    fetched_at: str,
) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for taxonomy, concepts in facts.items():
        if not isinstance(concepts, dict):
            continue
        for concept, payload in concepts.items():
            if concept not in SEC_CONCEPTS or not isinstance(payload, dict):
                continue
            units = payload.get("units", {})
            if not isinstance(units, dict):
                continue
            for unit, entries in units.items():
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    filed = str(item.get("filed", "") or "")[:10]
                    if filed and filed < since:
                        continue
                    end = str(item.get("end", "") or "")[:10]
                    if not end:
                        continue
                    try:
                        value = float(item.get("val"))
                    except (TypeError, ValueError):
                        continue
                    rows.append(
                        (
                            ticker,
                            f"{cik:010d}",
                            taxonomy,
                            concept,
                            unit,
                            str(item.get("start", "") or "")[:10],
                            end,
                            item.get("fy"),
                            str(item.get("fp", "") or ""),
                            str(item.get("form", "") or ""),
                            filed,
                            value,
                            str(item.get("accn", "") or ""),
                            str(item.get("frame", "") or ""),
                            fetched_at,
                        )
                    )
    return rows


def _start_run(conn: sqlite3.Connection, task: str) -> int:
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO ingest_runs (task, started_at, status) VALUES (?, ?, ?)",
        (task, utc_now(), "running"),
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
    parser = argparse.ArgumentParser(description="下载 SEC EDGAR 历史财务数据")
    parser.add_argument("--tickers", help="逗号分隔；默认 watchlist")
    parser.add_argument("--since", default="2015-01-01", help="只保留该日期后提交的 filing")
    args = parser.parse_args(argv)

    tickers = (
        [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
        if args.tickers
        else read_watchlist()
    )
    tickers = [t for t in tickers if t not in SKIP_TICKERS]

    conn = sqlite3.connect(DB_PATH)
    ensure_data_foundation_tables(conn)
    run_id = _start_run(conn, "sec_fundamentals")
    total_rows = 0
    failures: list[str] = []
    try:
        with requests.Session() as session:
            session.headers.update(SEC_HEADERS)
            try:
                ticker_map = fetch_ticker_map(session)
            except Exception as exc:
                print(f"[ERR] 无法下载 SEC ticker map: {exc}")
                _finish_run(conn, run_id, "failed", 0, str(exc))
                return 1

            cur = conn.cursor()
            for ticker in tickers:
                cik = ticker_map.get(ticker)
                if not cik:
                    print(f"[SKIP] {ticker}: SEC ticker map 中无 CIK")
                    continue
                try:
                    facts_payload = fetch_company_facts(session, cik)
                    facts = facts_payload.get("facts", {})
                    rows = extract_fact_rows(ticker, cik, facts, args.since, utc_now())
                    if rows:
                        cur.executemany(
                            """
                            INSERT OR REPLACE INTO sec_fundamentals
                                (ticker, cik, taxonomy, concept, unit, period_start, period_end,
                                 fiscal_year, fiscal_period, form, filed, value, accession, frame, fetched_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            rows,
                        )
                        conn.commit()
                        total_rows += len(rows)
                    print(f"[OK] {ticker}: {len(rows)} facts")
                except Exception as exc:
                    failures.append(f"{ticker}: {str(exc)[:120]}")
                    print(f"[WARN] {ticker}: {exc}")
                time.sleep(0.15)

        status = "partial" if failures else "ok"
        _finish_run(conn, run_id, status, total_rows, "; ".join(failures))
        print(f"[DB] sec_fundamentals: rows={conn.execute('SELECT COUNT(*) FROM sec_fundamentals').fetchone()[0]}")
        print(f"[DB] companies={conn.execute('SELECT COUNT(DISTINCT ticker) FROM sec_fundamentals').fetchone()[0]}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
