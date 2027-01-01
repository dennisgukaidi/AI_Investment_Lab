#!/usr/bin/env python3
"""Shared holdings ledger parsing and FIFO lot matching.

``data/holdings.csv`` is the single source of truth for user trades.
Average cost is computed from the lots that are still open, not from every
historical buy (which overstates cost basis after partial sells).
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import pandas as pd

BASE_DIR = Path(__file__).resolve().parents[1]
HOLDINGS_CSV = BASE_DIR / "data" / "holdings.csv"


def load_holdings(path: Path | str = HOLDINGS_CSV) -> pd.DataFrame:
    df = pd.read_csv(path)
    df.columns = [str(c).strip() for c in df.columns]
    required = {"Date", "Ticker", "Buy_Price", "Buy_Qty", "Sell_Price", "Sell_Qty"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"holdings.csv 缺少列: {sorted(missing)}")
    df = df.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df["Ticker"] = df["Ticker"].astype(str).str.strip().str.upper()
    for col in ("Buy_Price", "Buy_Qty", "Sell_Price", "Sell_Qty"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    return df


def match_fifo(
    trades: pd.DataFrame,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Return realized lots, remaining FIFO lots and unmatched sells."""
    closed: list[dict[str, Any]] = []
    active: dict[str, dict[str, Any]] = {}
    unmatched: list[dict[str, Any]] = []
    for ticker, group in trades.groupby("Ticker", sort=True):
        lots: deque[dict[str, Any]] = deque()
        for _, row in group.sort_values("Date").iterrows():
            date = row["Date"]
            if row["Buy_Qty"] > 0:
                lots.append(
                    {
                        "date": date,
                        "qty": float(row["Buy_Qty"]),
                        "price": float(row["Buy_Price"]),
                    }
                )
            if row["Sell_Qty"] > 0:
                remaining = float(row["Sell_Qty"])
                sell_price = float(row["Sell_Price"])
                while remaining > 1e-9 and lots:
                    lot = lots[0]
                    take = min(remaining, lot["qty"])
                    if take <= 0:
                        break
                    closed.append(
                        {
                            "ticker": ticker,
                            "buy_date": lot["date"].strftime("%Y-%m-%d")
                            if hasattr(lot["date"], "strftime")
                            else str(lot["date"])[:10],
                            "sell_date": date.strftime("%Y-%m-%d")
                            if hasattr(date, "strftime")
                            else str(date)[:10],
                            "qty": take,
                            "buy_price": lot["price"],
                            "sell_price": sell_price,
                            "pnl": (sell_price - lot["price"]) * take,
                            "ret": sell_price / lot["price"] - 1.0,
                            "days": (date - lot["date"]).days
                            if hasattr(date, "strftime") and hasattr(lot["date"], "strftime")
                            else None,
                        }
                    )
                    lot["qty"] -= take
                    remaining -= take
                    if lot["qty"] <= 1e-9:
                        lots.popleft()
                if remaining > 1e-6:
                    unmatched.append(
                        {
                            "ticker": ticker,
                            "date": date.strftime("%Y-%m-%d")
                            if hasattr(date, "strftime")
                            else str(date)[:10],
                            "qty": remaining,
                            "price": sell_price,
                        }
                    )
        remaining_lots = [lot for lot in lots if lot["qty"] > 1e-9]
        if remaining_lots:
            active[ticker] = {
                "qty": sum(lot["qty"] for lot in remaining_lots),
                "cost": sum(lot["qty"] * lot["price"] for lot in remaining_lots),
                "lots": remaining_lots,
            }
    return closed, active, unmatched


def active_holdings(path: Path | str = HOLDINGS_CSV) -> dict[str, dict[str, Any]]:
    """Current positions with FIFO remaining-lot average cost."""
    df = load_holdings(path)
    trades = df[df["Ticker"] != "CASH"]
    _, active, _ = match_fifo(trades)
    result: dict[str, dict[str, Any]] = {}
    for ticker, info in active.items():
        qty = info["qty"]
        cost = info["cost"]
        last_buy = max(lot["date"] for lot in info["lots"])
        result[ticker] = {
            "avg_cost": cost / qty if qty else 0.0,
            "total_qty": qty,
            "last_buy_date": last_buy.strftime("%Y-%m-%d") if hasattr(last_buy, "strftime") else str(last_buy)[:10],
            "lots": info["lots"],
        }
    return result


def get_cash_balance(path: Path | str = HOLDINGS_CSV) -> float:
    """CASH row is a manual current cash snapshot; the date column is not used for aging."""
    df = load_holdings(path)
    cash_rows = df[df["Ticker"] == "CASH"].sort_values("Date")
    if cash_rows.empty:
        return 0.0
    row = cash_rows.iloc[-1]
    value = row["Buy_Qty"] if row["Buy_Qty"] > 0 else row["Buy_Price"]
    return float(value) if pd.notna(value) else 0.0
