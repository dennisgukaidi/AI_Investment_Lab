#!/usr/bin/env python3
"""Small assert-based self-check for the new data-foundation helpers."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from download_sec_fundamentals import extract_fact_rows
from build_valuation_history import split_divisor, ttm_value
from holdings_ledger import match_fifo
from init_db import ensure_data_foundation_tables
from reconcile_holdings import validate_rows


def main() -> int:
    # Schema creation works on a fresh database.
    conn = sqlite3.connect(":memory:")
    ensure_data_foundation_tables(conn)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"prices_daily", "macro_series", "sec_fundamentals", "market_regime_daily", "ingest_runs", "valuation_daily", "company_snapshot"} <= tables
    vcols = {r[1] for r in conn.execute("PRAGMA table_info(valuation_daily)")}
    assert {"pe_percentile_2y", "pe_percentile_3y", "shares_source", "eps_source", "revenue_source"} <= vcols
    conn.close()

    # FIFO: batch buys followed by one sell should match fully.
    trades = pd.DataFrame(
        [
            {"Date": pd.Timestamp("2026-01-01"), "Ticker": "TEST", "Buy_Price": 10.0, "Buy_Qty": 20.0, "Sell_Price": 0.0, "Sell_Qty": 0.0},
            {"Date": pd.Timestamp("2026-01-02"), "Ticker": "TEST", "Buy_Price": 8.0, "Buy_Qty": 10.0, "Sell_Price": 0.0, "Sell_Qty": 0.0},
            {"Date": pd.Timestamp("2026-01-03"), "Ticker": "TEST", "Buy_Price": 0.0, "Buy_Qty": 0.0, "Sell_Price": 12.0, "Sell_Qty": 30.0},
        ]
    )
    closed, active, unmatched = match_fifo(trades)
    assert len(closed) == 2 and not unmatched and not active
    assert abs(sum(x["pnl"] for x in closed) - 80.0) < 1e-9

    # A sell larger than recorded buys must be reported, not silently ignored.
    oversell = pd.DataFrame(
        [
            {"Date": pd.Timestamp("2026-01-01"), "Ticker": "TEST", "Buy_Price": 10.0, "Buy_Qty": 20.0, "Sell_Price": 0.0, "Sell_Qty": 0.0},
            {"Date": pd.Timestamp("2026-01-03"), "Ticker": "TEST", "Buy_Price": 0.0, "Buy_Qty": 0.0, "Sell_Price": 12.0, "Sell_Qty": 30.0},
        ]
    )
    _, _, unmatched = match_fifo(oversell)
    assert len(unmatched) == 1 and abs(unmatched[0]["qty"] - 10.0) < 1e-9

    # Invalid row: both buy and sell on the same line.
    bad = pd.DataFrame(
        [{"Date": pd.Timestamp("2026-01-01"), "Ticker": "TEST", "Buy_Price": 10.0, "Buy_Qty": 1.0, "Sell_Price": 11.0, "Sell_Qty": 1.0}]
    )
    assert any("同时有买入和卖出" in x for x in validate_rows(bad))

    # SEC extraction keeps only requested concepts, filing-date filter and numeric values.
    facts = {
        "us-gaap": {
            "Assets": {
                "units": {
                    "USD": [
                        {"start": "", "end": "2025-12-31", "val": 100, "form": "10-K", "filed": "2026-02-01", "fy": 2025, "fp": "FY", "accn": "a", "frame": "CY2025"},
                        {"start": "", "end": "2024-12-31", "val": 90, "form": "10-K", "filed": "2014-02-01", "fy": 2014, "fp": "FY", "accn": "b", "frame": "CY2014"},
                    ]
                }
            },
            "IgnoredConcept": {"units": {"USD": [{"end": "2025-12-31", "val": 1, "filed": "2026-01-01"}]}},
        }
    }
    rows = extract_fact_rows("TEST", 123, facts, "2015-01-01", "now")
    assert len(rows) == 1 and rows[0][6] == "2025-12-31" and rows[0][10] == "2026-02-01"

    # Split adjustments: pre-split per-share facts are divided to the current share basis.
    assert split_divisor([("2024-06-10", 10.0)], "2024-01-01") == 10.0
    assert split_divisor([("2024-06-10", 10.0)], "2024-06-10") == 1.0

    # TTM: current YTD + prior FY - prior YTD.
    ttm_facts = [
        {"start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-01", "value": 10.0},
        {"start": "2025-01-01", "end": "2025-06-30", "filed": "2025-07-31", "value": 6.0},
        {"start": "2024-01-01", "end": "2024-06-30", "filed": "2024-07-31", "value": 5.0},
    ]
    value, end = ttm_value(ttm_facts, "2025-08-01")
    assert value == 11.0 and end == "2025-06-30"
    # Before the FY2024 filing date the annual value must not be visible.
    assert ttm_value(ttm_facts, "2025-01-15")[0] is None

    print("[OK] data foundation self-test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
