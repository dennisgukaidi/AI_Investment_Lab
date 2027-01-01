#!/usr/bin/env python3
"""Audit the manually maintained holdings ledger without silently changing it.

Outputs:
- output/holdings_reconciliation.md
- output/holdings_reconciliation.json

The audit uses FIFO lot matching and flags:
- sells that exceed recorded buys
- rows with invalid/missing fields or duplicates
- CASH rows that are older than later trades / imply negative cash
- differences between FIFO remaining quantity and simple net quantity
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from init_db import ensure_data_foundation_tables

BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"
HOLDINGS_CSV = BASE_DIR / "data" / "holdings.csv"
OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_holdings(path: Path) -> pd.DataFrame:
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


def validate_rows(df: pd.DataFrame) -> list[str]:
    issues: list[str] = []
    for idx, row in df.iterrows():
        line = idx + 2  # line number in CSV including header
        ticker = row.get("Ticker", "")
        if not ticker or ticker == "NAN":
            issues.append(f"第 {line} 行: Ticker 为空")
            continue
        if pd.isna(row.get("Date")):
            issues.append(f"第 {line} 行 {ticker}: 日期无法解析")
        buy_qty, sell_qty = float(row["Buy_Qty"]), float(row["Sell_Qty"])
        buy_price, sell_price = float(row["Buy_Price"]), float(row["Sell_Price"])
        if buy_qty > 0 and sell_qty > 0:
            issues.append(f"第 {line} 行 {ticker}: 同一行同时有买入和卖出")
        if buy_qty <= 0 and sell_qty <= 0:
            issues.append(f"第 {line} 行 {ticker}: 买入数量和卖出数量都为空/0")
        if buy_qty > 0 and buy_price <= 0:
            issues.append(f"第 {line} 行 {ticker}: 买入价格<=0")
        if sell_qty > 0 and sell_price <= 0:
            issues.append(f"第 {line} 行 {ticker}: 卖出价格<=0")
        if buy_qty < 0 or sell_qty < 0:
            issues.append(f"第 {line} 行 {ticker}: 数量为负数")
    key_cols = ["Date", "Ticker", "Buy_Price", "Buy_Qty", "Sell_Price", "Sell_Qty"]
    duplicate_mask = df.duplicated(subset=key_cols, keep=False)
    if duplicate_mask.any():
        for idx in df.index[duplicate_mask]:
            issues.append(f"第 {idx + 2} 行 {df.loc[idx, 'Ticker']}: 疑似重复记录")
    return issues


def match_fifo(trades: pd.DataFrame) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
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
                            "buy_date": lot["date"].strftime("%Y-%m-%d") if hasattr(lot["date"], "strftime") else str(lot["date"])[:10],
                            "sell_date": date.strftime("%Y-%m-%d") if hasattr(date, "strftime") else str(date)[:10],
                            "qty": take,
                            "buy_price": lot["price"],
                            "sell_price": sell_price,
                            "pnl": (sell_price - lot["price"]) * take,
                            "ret": sell_price / lot["price"] - 1.0,
                            "days": (date - lot["date"]).days if hasattr(date, "strftime") and hasattr(lot["date"], "strftime") else None,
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
                            "date": date.strftime("%Y-%m-%d") if hasattr(date, "strftime") else str(date)[:10],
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


def latest_prices(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    prices: dict[str, dict[str, Any]] = {}
    cur = conn.cursor()
    for ticker, date, close in cur.execute(
        """
        SELECT p.ticker, p.date, p.close
        FROM prices_daily p
        JOIN (SELECT ticker, MAX(date) AS d FROM prices_daily GROUP BY ticker) m
          ON p.ticker=m.ticker AND p.date=m.d
        """
    ):
        if close is not None:
            prices[ticker] = {"date": date, "close": float(close), "source": "prices_daily"}
    for ticker, date, close in cur.execute(
        """
        SELECT tm.Ticker, tm.Date, tm.Close_Price
        FROM ticker_metrics tm
        JOIN (SELECT Ticker, MAX(Date) AS d FROM ticker_metrics GROUP BY Ticker) m
          ON tm.Ticker=m.Ticker AND tm.Date=m.d
        """
    ):
        if close is None:
            continue
        prior = prices.get(ticker)
        if prior is None or str(date) > prior["date"]:
            prices[ticker] = {"date": str(date), "close": float(close), "source": "ticker_metrics"}
    return prices


def build_report(path: Path, db_path: Path = DB_PATH) -> dict[str, Any]:
    df = load_holdings(path)
    issues = validate_rows(df)
    cash_rows = df[df["Ticker"] == "CASH"].sort_values("Date")
    trades = df[df["Ticker"] != "CASH"].copy()

    closed, active, unmatched = match_fifo(trades)
    for item in unmatched:
        issues.append(
            f"{item['ticker']}: {item['date']} 卖出 {item['qty']:g} 股没有对应买入记录"
        )

    # Simple net quantity is what the current radar uses; compare with FIFO remainder.
    net_by_ticker: dict[str, float] = {}
    for ticker, group in trades.groupby("Ticker"):
        net_by_ticker[ticker] = float(group["Buy_Qty"].sum() - group["Sell_Qty"].sum())
    for ticker, net_qty in net_by_ticker.items():
        fifo_qty = float(active.get(ticker, {}).get("qty", 0.0))
        if abs(net_qty - fifo_qty) > 1e-6:
            issues.append(
                f"{ticker}: 总买入-总卖出={net_qty:g} 股，但 FIFO 剩余={fifo_qty:g} 股；请核对券商实际持仓"
            )

    cash_info: dict[str, Any] = {"present": False}
    latest_trade_date = trades["Date"].max() if not trades.empty else None
    if not cash_rows.empty:
        last_cash = cash_rows.iloc[-1]
        cash_date = last_cash["Date"]
        cash_value = float(last_cash["Buy_Qty"] or last_cash["Buy_Price"] or 0)
        after = trades[trades["Date"] > cash_date]
        net_after = float((after["Sell_Price"] * after["Sell_Qty"]).sum() - (after["Buy_Price"] * after["Buy_Qty"]).sum())
        implied = cash_value + net_after
        cash_info = {
            "present": True,
            "date": cash_date.strftime("%Y-%m-%d") if pd.notna(cash_date) else "",
            "value": cash_value,
            "trades_after": int(len(after)),
            "net_trade_flow_after": net_after,
            "implied_cash_without_external_flows": implied,
        }
        if len(after) > 0:
            issues.append(
                f"CASH 行停留在 {cash_info['date']}，之后还有 {len(after)} 笔交易；按这些交易推算现金为 {implied:,.2f}"
            )
        if implied < 0:
            issues.append(
                "按 CASH 基准和 CSV 全部交易推算现金为负，说明有出入金、期初持仓或交易漏记"
            )
    else:
        issues.append("holdings.csv 没有 CASH 行")

    conn = sqlite3.connect(db_path)
    ensure_data_foundation_tables(conn)
    prices = latest_prices(conn)
    conn.close()

    active_rows = []
    total_unrealized = 0.0
    for ticker, info in sorted(active.items()):
        price_info = prices.get(ticker)
        price = price_info["close"] if price_info else None
        value = price * info["qty"] if price is not None else None
        unrealized = value - info["cost"] if value is not None else None
        if unrealized is not None:
            total_unrealized += unrealized
        active_rows.append(
            {
                "ticker": ticker,
                "qty": info["qty"],
                "avg_cost": info["cost"] / info["qty"],
                "price": price,
                "price_date": price_info["date"] if price_info else None,
                "price_source": price_info["source"] if price_info else None,
                "market_value": value,
                "unrealized_pnl": unrealized,
                "unrealized_ret": (price / (info["cost"] / info["qty"]) - 1.0) if price is not None else None,
                "recorded_net_qty": net_by_ticker.get(ticker, 0.0),
            }
        )

    realized_pnl = sum(x["pnl"] for x in closed)
    matched_cost = sum(x["qty"] * x["buy_price"] for x in closed)
    realized_rows = []
    if closed:
        closed_df = pd.DataFrame(closed)
        for ticker, group in closed_df.groupby("ticker"):
            realized_rows.append(
                {
                    "ticker": ticker,
                    "lots": int(len(group)),
                    "qty": float(group["qty"].sum()),
                    "pnl": float(group["pnl"].sum()),
                    "weighted_ret": float(group["pnl"].sum() / (group["qty"] * group["buy_price"]).sum()) if (group["qty"] * group["buy_price"]).sum() else None,
                    "avg_days": float(group["days"].mean()) if group["days"].notna().any() else None,
                }
            )
    summary = {
        "generated_at": utc_now(),
        "source": str(path),
        "rows": int(len(df)),
        "buy_count": int((trades["Buy_Qty"] > 0).sum()),
        "sell_count": int((trades["Sell_Qty"] > 0).sum()),
        "realized_lots": len(closed),
        "realized_pnl": realized_pnl,
        "realized_weighted_ret": (realized_pnl / matched_cost) if matched_cost else None,
        "unmatched_sells": unmatched,
        "active": active_rows,
        "total_unrealized_pnl": total_unrealized,
        "cash": cash_info,
        "issues": issues,
        "latest_trade_date": latest_trade_date.strftime("%Y-%m-%d") if latest_trade_date is not None and pd.notna(latest_trade_date) else None,
    }
    report = build_markdown(summary, closed)
    (OUTPUT_DIR / "holdings_reconciliation.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (OUTPUT_DIR / "holdings_reconciliation.md").write_text(report, encoding="utf-8")
    return summary


def _fmt_money(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    return f"{value:,.2f}"


def _fmt_pct(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    return f"{value:+.2%}"


def build_markdown(summary: dict[str, Any], closed: list[dict[str, Any]]) -> str:
    lines = [
        "# 持仓台账对账",
        "",
        f"生成时间：{summary['generated_at']}",
        f"来源：`{summary['source']}`",
        "",
        "## 总览",
        "",
        f"- 交易记录：{summary['rows']} 行（买入 {summary['buy_count']} 笔，卖出 {summary['sell_count']} 笔）",
        f"- 已配对卖出批次：{summary['realized_lots']} 笔，实现盈亏：{_fmt_money(summary['realized_pnl'])}",
        f"- 已实现加权收益率：{_fmt_pct(summary['realized_weighted_ret'])}",
        f"- 当前 FIFO 剩余持仓：{len(summary['active'])} 只，浮动盈亏合计：{_fmt_money(summary['total_unrealized_pnl'])}",
    ]
    cash = summary.get("cash", {})
    if cash.get("present"):
        lines.append(
            f"- CASH 行：{cash['date']} = {_fmt_money(cash['value'])}；之后交易 {cash['trades_after']} 笔；"
            f"仅按 CSV 交易推算的现金为 {_fmt_money(cash.get('implied_cash_without_external_flows'))}"
        )
    lines += ["", "## 当前剩余持仓（FIFO）", ""]
    if summary["active"]:
        lines.append("| Ticker | 数量 | 平均成本 | 最新价 | 浮盈亏 | 收益率 | 记录净额 | 价格日期 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
        for row in summary["active"]:
            lines.append(
                f"| {row['ticker']} | {row['qty']:g} | {_fmt_money(row['avg_cost'])} | {_fmt_money(row['price'])} | "
                f"{_fmt_money(row['unrealized_pnl'])} | {_fmt_pct(row['unrealized_ret'])} | {row['recorded_net_qty']:g} | {row['price_date'] or '—'} |"
            )
    else:
        lines.append("无剩余持仓。")
    lines += ["", "## 已实现配对汇总", ""]
    if closed:
        grouped = {}
        for row in closed:
            g = grouped.setdefault(row["ticker"], {"lots": 0, "pnl": 0.0, "days": []})
            g["lots"] += 1
            g["pnl"] += row["pnl"]
            if row.get("days") is not None:
                g["days"].append(row["days"])
        lines.append("| Ticker | 配对批次 | 实现盈亏 | 平均持有天数 |")
        lines.append("|---|---:|---:|---:|")
        for ticker, g in sorted(grouped.items()):
            avg_days = sum(g["days"]) / len(g["days"]) if g["days"] else None
            lines.append(f"| {ticker} | {g['lots']} | {_fmt_money(g['pnl'])} | {avg_days:.1f} |" if avg_days is not None else f"| {ticker} | {g['lots']} | {_fmt_money(g['pnl'])} | — |")
    else:
        lines.append("无可配对交易。")
    lines += ["", "## 需要核对的问题", ""]
    if summary["issues"]:
        for issue in summary["issues"]:
            lines.append(f"- {issue}")
    else:
        lines.append("- 未发现账本问题。")
    lines += [
        "",
        "> 本报告只读检查，不会自动修改 `data/holdings.csv`。请以券商成交记录为准补录或更正。",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="对账手动维护的 holdings.csv")
    parser.add_argument("--strict", action="store_true", help="有问题时返回非零退出码")
    parser.add_argument("--path", default=str(HOLDINGS_CSV))
    args = parser.parse_args(argv)
    summary = build_report(Path(args.path))
    print(f"[OK] 对账报告: {OUTPUT_DIR / 'holdings_reconciliation.md'}")
    print(
        f"rows={summary['rows']} realized_pnl={summary['realized_pnl']:.2f} "
        f"active={len(summary['active'])} issues={len(summary['issues'])}"
    )
    for issue in summary["issues"]:
        print(f"  [ISSUE] {issue}")
    return 1 if args.strict and summary["issues"] else 0


if __name__ == "__main__":
    sys.exit(main())
