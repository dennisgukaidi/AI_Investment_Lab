"""backfill_close_price.py — 一次性修复 ticker_metrics 中 Close_Price=0/NULL 的存量脏数据

回填优先级：
  1. quantitative 表中同 ticker/date 的 JSON → risk_matrix.latest_close
  2. data/raw/{TICKER}_180d.csv → 按日期精确匹配 close 列
  3. ticker_metrics 同 ticker 相邻两行有效价格线性插值
  4. 如果以上均失败，跳过（保留 0，不做错误覆盖）

运行方式：
  .venv\\Scripts\\python.exe scripts\\backfill_close_price.py
  .venv\\Scripts\\python.exe scripts\\backfill_close_price.py --dry-run  # 只打印不写入
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sqlite3
from datetime import datetime
from typing import Optional

import pandas as pd

BASE_DIR = pathlib.Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"
RAW_DIR = BASE_DIR / "data" / "raw"


# ---------------------------------------------------------------------------
# 数据源 1：quantitative 表 JSON → risk_matrix.latest_close
# ---------------------------------------------------------------------------

def _price_from_quantitative(conn: sqlite3.Connection, ticker: str, date: str) -> Optional[float]:
    """从 quantitative 表的 JSON 中提取 risk_matrix.latest_close。"""
    cur = conn.execute(
        "SELECT metrics FROM quantitative WHERE ticker=? AND date=? LIMIT 1",
        (ticker, date),
    )
    row = cur.fetchone()
    if not row:
        return None
    try:
        data = json.loads(row[0])
        close = data.get("risk_matrix", {}).get("latest_close")
        if close is not None and float(close) > 0:
            return float(close)
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# 数据源 2：data/raw/{TICKER}_180d.csv → 按日期匹配
# ---------------------------------------------------------------------------

def _load_raw_csv(ticker: str) -> Optional[pd.DataFrame]:
    """加载 raw CSV，返回 DataFrame(date, close) 或 None。"""
    csv_path = RAW_DIR / f"{ticker}_180d.csv"
    if not csv_path.is_file():
        return None
    try:
        df = pd.read_csv(csv_path)
        df.columns = df.columns.str.strip().str.lower()
        # 日期列可能叫 date / datetime / timestamp
        date_col = next((c for c in df.columns if "date" in c or "time" in c), None)
        if date_col is None:
            return None
        df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
        df = df.dropna(subset=[date_col])
        df["_date_str"] = df[date_col].dt.strftime("%Y-%m-%d")
        # close 列
        close_col = next((c for c in df.columns if c in ("close", "adj close", "adj_close")), None)
        if close_col is None:
            return None
        df = df[["_date_str", close_col]].rename(columns={close_col: "close"})
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        df = df.dropna(subset=["close"])
        df = df[df["close"] > 0]
        return df
    except Exception:
        return None


def _price_from_csv(csv_df: Optional[pd.DataFrame], date: str) -> Optional[float]:
    """从 CSV DataFrame 中精确匹配日期，返回 close。"""
    if csv_df is None or csv_df.empty:
        return None
    matched = csv_df[csv_df["_date_str"] == date]
    if matched.empty:
        return None
    val = float(matched["close"].iloc[-1])
    return val if val > 0 else None


# ---------------------------------------------------------------------------
# 数据源 3：ticker_metrics 相邻行线性插值
# ---------------------------------------------------------------------------

def _build_price_series(conn: sqlite3.Connection, ticker: str) -> dict[str, float]:
    """从 ticker_metrics 读取 ticker 的所有有效价格，返回 {date_str: close}。"""
    cur = conn.execute(
        """SELECT Date, Close_Price FROM ticker_metrics
           WHERE Ticker=? AND Close_Price IS NOT NULL AND Close_Price > 0
           ORDER BY Date""",
        (ticker,),
    )
    return {row[0]: float(row[1]) for row in cur.fetchall()}


def _interpolate_price(date: str, price_series: dict[str, float]) -> Optional[float]:
    """用相邻两个有效价格线性插值。"""
    if not price_series:
        return None
    dates_sorted = sorted(price_series.keys())
    target = date

    # 找前驱和后继
    before = [d for d in dates_sorted if d < target]
    after = [d for d in dates_sorted if d > target]

    if before and after:
        d0, d1 = before[-1], after[0]
        p0, p1 = price_series[d0], price_series[d1]
        # 按天数线性插值
        t0 = (datetime.strptime(target, "%Y-%m-%d") - datetime.strptime(d0, "%Y-%m-%d")).days
        t1 = (datetime.strptime(d1, "%Y-%m-%d") - datetime.strptime(d0, "%Y-%m-%d")).days
        if t1 > 0:
            ratio = t0 / t1
            return round(p0 + ratio * (p1 - p0), 4)
    elif before:
        return price_series[before[-1]]   # 用最近前驱
    elif after:
        return price_series[after[0]]     # 用最近后继
    return None


# ---------------------------------------------------------------------------
# 主回填逻辑
# ---------------------------------------------------------------------------

def backfill(dry_run: bool = False) -> None:
    conn = sqlite3.connect(DB_PATH)

    # 查出所有需要回填的行
    cur = conn.execute(
        """SELECT Ticker, Date FROM ticker_metrics
           WHERE Close_Price IS NULL OR Close_Price = 0
           ORDER BY Ticker, Date"""
    )
    targets = cur.fetchall()

    if not targets:
        print("[OK] 没有 Close_Price=0/NULL 的行，数据库已经干净。")
        conn.close()
        return

    print(f"[INFO] 发现 {len(targets)} 行需要回填（{'DRY-RUN，不写入' if dry_run else '写入模式'}）")

    # 按 ticker 分组，减少重复 IO
    from collections import defaultdict
    by_ticker: dict[str, list[str]] = defaultdict(list)
    for ticker, date in targets:
        by_ticker[ticker].append(date)

    total_filled = 0
    total_skipped = 0

    for ticker, dates in sorted(by_ticker.items()):
        csv_df = _load_raw_csv(ticker)
        price_series = _build_price_series(conn, ticker)  # 先读有效历史

        for date in dates:
            price: Optional[float] = None
            source = ""

            # 优先级 1：quantitative JSON
            price = _price_from_quantitative(conn, ticker, date)
            if price:
                source = "quantitative JSON"

            # 优先级 2：raw CSV
            if not price:
                price = _price_from_csv(csv_df, date)
                if price:
                    source = "raw CSV"

            # 优先级 3：插值
            if not price:
                price = _interpolate_price(date, price_series)
                if price:
                    source = "interpolation"

            if price and price > 0:
                print(f"  [{ticker} {date}] → ${price:.4f}  (来源: {source})")
                if not dry_run:
                    conn.execute(
                        "UPDATE ticker_metrics SET Close_Price=? WHERE Ticker=? AND Date=?",
                        (price, ticker, date),
                    )
                    # 同步更新 price_series 供后续插值使用
                    price_series[date] = price
                total_filled += 1
            else:
                print(f"  [{ticker} {date}] ⚠ 无法回填（三路均失败，保留原值）")
                total_skipped += 1

    if not dry_run:
        conn.commit()

    conn.close()
    print(f"\n[DONE] 回填完成：成功 {total_filled} 行，跳过 {total_skipped} 行")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="回填 ticker_metrics 中 Close_Price=0/NULL 的存量脏数据")
    parser.add_argument("--dry-run", action="store_true", help="只打印不写入")
    args = parser.parse_args()
    backfill(dry_run=args.dry_run)
