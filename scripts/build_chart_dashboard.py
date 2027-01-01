#!/usr/bin/env python3
"""Build a self-contained local HTML chart dashboard from SQLite + holdings.csv.

The generated page uses the locally stored Lightweight Charts library and all
data is embedded, so it can be opened directly from output/chart_dashboard.html
without a server or internet connection.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from bisect import bisect_left
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from holdings_ledger import active_holdings, load_holdings

BASE_DIR = Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"
WATCHLIST_FILE = BASE_DIR / "data" / "watchlist.csv"
TEMPLATE_FILE = BASE_DIR / "web" / "chart_dashboard_template.html"
VENDOR_JS = BASE_DIR / "web" / "vendor" / "lightweight-charts.standalone.production.js"
OUTPUT_DIR = BASE_DIR / "output"


def read_watchlist() -> list[str]:
    if not WATCHLIST_FILE.is_file():
        return []
    text = WATCHLIST_FILE.read_text(encoding="utf-8").strip()
    return [
        s.strip().upper()
        for s in text.replace("\r\n", ",").replace("\n", ",").replace("\r", ",").split(",")
        if s.strip()
    ]


def _round(v: Any, digits: int = 4) -> float | None:
    if v is None or pd.isna(v):
        return None
    return round(float(v), digits)


def _marker_time(bar_dates: list[str], trade_date: str) -> str:
    if trade_date in bar_dates:
        return trade_date
    idx = bisect_left(bar_dates, trade_date)
    if idx < len(bar_dates):
        return bar_dates[idx]
    return bar_dates[-1]


def build_stock(
    conn: sqlite3.Connection,
    ticker: str,
    trades: pd.DataFrame,
    position: dict[str, Any] | None,
) -> dict[str, Any] | None:
    prices = pd.read_sql_query(
        "SELECT date, open, high, low, close FROM prices_daily WHERE ticker=? ORDER BY date",
        conn,
        params=(ticker,),
    )
    prices = prices.dropna(subset=["open", "high", "low", "close"])
    if prices.empty:
        return None
    prices = prices.sort_values("date").reset_index(drop=True)
    for n in (20, 60, 120):
        prices[f"ma{n}"] = prices["close"].rolling(n, min_periods=n).mean()
    bar_dates = [str(x)[:10] for x in prices["date"]]
    bars = [
        [
            bar_dates[i],
            _round(row["open"]),
            _round(row["high"]),
            _round(row["low"]),
            _round(row["close"]),
        ]
        for i, row in prices.iterrows()
    ]
    ma_series: dict[str, list[list[Any]]] = {}
    for n in (20, 60, 120):
        ma_series[f"ma{n}"] = [
            [bar_dates[i], _round(row[f"ma{n}"])]
            for i, row in prices.iterrows()
            if pd.notna(row[f"ma{n}"])
        ]

    tx_raw: list[dict[str, Any]] = []
    if not trades.empty:
        for _, row in trades.iterrows():
            trade_date = row["Date"].strftime("%Y-%m-%d") if pd.notna(row["Date"]) else ""
            if not trade_date:
                continue
            for side, qty_col, price_col in (
                ("buy", "Buy_Qty", "Buy_Price"),
                ("sell", "Sell_Qty", "Sell_Price"),
            ):
                qty = float(row[qty_col] or 0)
                price = float(row[price_col] or 0)
                if qty > 0 and price > 0:
                    tx_raw.append(
                        {
                            "date": trade_date,
                            "chart_date": _marker_time(bar_dates, trade_date),
                            "side": side,
                            "qty": qty,
                            "price": price,
                            "amount": price * qty,
                        }
                    )
    tx_raw.sort(key=lambda x: (x["date"], 0 if x["side"] == "buy" else 1))
    aggregated: dict[tuple[str, str], dict[str, Any]] = {}
    for t in tx_raw:
        key = (t["chart_date"], t["side"])
        if key not in aggregated:
            aggregated[key] = {**t, "amount": 0.0, "qty": 0.0}
        aggregated[key]["qty"] += t["qty"]
        aggregated[key]["amount"] += t["amount"]
    trades_out = sorted(aggregated.values(), key=lambda x: (x["chart_date"], x["side"]))
    for t in trades_out:
        t["price"] = t["amount"] / t["qty"] if t["qty"] else 0.0
    markers = []
    for t in trades_out:
        is_buy = t["side"] == "buy"
        markers.append(
            {
                "time": t["chart_date"],
                "position": "belowBar" if is_buy else "aboveBar",
                "color": "#26a69a" if is_buy else "#ef5350",
                "shape": "arrowUp" if is_buy else "arrowDown",
                "text": f"{'买入' if is_buy else '卖出'} {t['qty']:g}股 · ${t['amount']:,.0f}",
            }
        )
    last_trade = tx_raw[-1] if tx_raw else None
    last_price = float(prices["close"].iloc[-1])
    prev_price = float(prices["close"].iloc[-2]) if len(prices) >= 2 else last_price
    change_pct = (last_price / prev_price - 1.0) if prev_price > 0 else 0.0
    position_out = None
    if position:
        qty = float(position.get("total_qty") or 0)
        avg_cost = float(position.get("avg_cost") or 0)
        pnl = (last_price - avg_cost) * qty
        position_out = {
            "qty": qty,
            "avg_cost": avg_cost,
            "market_value": last_price * qty,
            "pnl": pnl,
            "pnl_pct": (last_price / avg_cost - 1.0) if avg_cost > 0 else None,
        }
    return {
        "bars": bars,
        "ma20": ma_series["ma20"],
        "ma60": ma_series["ma60"],
        "ma120": ma_series["ma120"],
        "markers": markers,
        "trades": trades_out,
        "last_trade": last_trade,
        "cost": float(position["avg_cost"]) if position else None,
        "position": position_out,
        "last_price": last_price,
        "change_pct": change_pct,
        "last_date": bar_dates[-1],
    }


def build_dashboard() -> Path:
    conn = sqlite3.connect(DB_PATH)
    positions = active_holdings()
    held = sorted(positions.keys())
    watchlist = read_watchlist()
    watch = sorted([t for t in watchlist if t not in positions])
    tickers = held + watch
    if not tickers:
        raise RuntimeError("watchlist 与 holdings 均没有可用标的")
    holdings_df = load_holdings()
    stocks: dict[str, Any] = {}
    for ticker in tickers:
        trades = holdings_df[holdings_df["Ticker"] == ticker]
        stock = build_stock(conn, ticker, trades, positions.get(ticker))
        if stock is not None:
            stocks[ticker] = stock
    conn.close()
    if not stocks:
        raise RuntimeError("prices_daily 中没有可绘制的股票")
    held = [t for t in held if t in stocks]
    watch = [t for t in watch if t in stocks]
    default_symbol = "GOOG" if "GOOG" in stocks else (held[0] if held else watch[0])
    data_latest = max(s["last_date"] for s in stocks.values())
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "data_latest": data_latest,
        "default_symbol": default_symbol,
        "groups": {"held": held, "watch": watch},
        "stocks": stocks,
    }
    template = TEMPLATE_FILE.read_text(encoding="utf-8")
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = template.replace("__DASHBOARD_DATA__", data_json)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    vendor_out = OUTPUT_DIR / "vendor"
    vendor_out.mkdir(parents=True, exist_ok=True)
    if VENDOR_JS.is_file():
        shutil.copy2(VENDOR_JS, vendor_out / VENDOR_JS.name)
    else:
        raise FileNotFoundError(f"缺少图表库: {VENDOR_JS}")
    out_path = OUTPUT_DIR / "chart_dashboard.html"
    out_path.write_text(html, encoding="utf-8")
    return out_path


def main() -> int:
    try:
        path = build_dashboard()
        print(f"[OK] 图表页面: {path}")
        return 0
    except Exception as exc:
        print(f"[ERR] 图表页面生成失败: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
