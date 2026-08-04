#!/usr/bin/env python3
"""
将 data/ticker_data.csv 的数据直接导入 investment_lab.db 的 ticker_metrics 表。
先清空表中旧数据，再从 CSV 逐行 INSERT。
"""

import csv
import pathlib
import sqlite3

BASE_DIR = pathlib.Path(__file__).resolve().parents[1]
DB_PATH = BASE_DIR / "investment_lab.db"
CSV_PATH = BASE_DIR / "data" / "ticker_data.csv"

COLUMNS = [
    "Date", "Ticker", "Status", "Entry_Ref", "RR_Ratio", "Kelly_Pct",
    "Close_Price", "Trend_State", "RSI", "IV_Rank", "Crowding_Index",
    "Crowding_Label", "Max_Corr_R2", "Breakeven_Days",
    "Win_Prob_10d", "Risk_Loss_10d", "Target_Prob_10d", "Target_Median_10d",
    "Win_Prob_20d", "Risk_Loss_20d", "Target_Prob_20d", "Target_Median_20d",
    "Win_Prob_60d", "Risk_Loss_60d", "Target_Prob_60d", "Target_Median_60d",
    "ATR_14", "Hard_Stop_Loss", "Target_Aggressive", "RR_Score",
    "PE_Percentile", "IV_Status", "SPY_State", "Alpha_vs_SPY",
    "Corr_vs_SPY", "Action",
]

def main():
    if not CSV_PATH.is_file():
        print(f"[ERR] CSV 文件不存在: {CSV_PATH}")
        return 1

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")

    # 读取 CSV
    with open(CSV_PATH, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    if not rows:
        print("[ERR] CSV 文件为空")
        return 1

    # 检查 CSV 列名是否匹配
    csv_cols = list(rows[0].keys())
    missing = [c for c in COLUMNS if c not in csv_cols]
    if missing:
        print(f"[ERR] CSV 缺少列: {missing}")
        return 1

    # 清空旧数据
    cur = conn.execute("SELECT COUNT(*) FROM ticker_metrics")
    old_count = cur.fetchone()[0]
    print(f"[INFO] ticker_metrics 表现有 {old_count} 行，准备清空...")
    conn.execute("DELETE FROM ticker_metrics")
    conn.commit()

    # 逐行 INSERT
    placeholders = ", ".join("?" for _ in COLUMNS)
    cols_str = ", ".join(COLUMNS)
    sql = f"INSERT INTO ticker_metrics ({cols_str}) VALUES ({placeholders})"

    inserted = 0
    for row in rows:
        values = [row.get(c, None) for c in COLUMNS]
        # 将空字符串转为 None
        values = [v if v != "" else None for v in values]
        try:
            conn.execute(sql, values)
            inserted += 1
        except Exception as e:
            print(f"[WARN] 插入失败: {row.get('Date','?')} {row.get('Ticker','?')}: {e}")

    conn.commit()
    conn.close()
    print(f"[OK] 已清空旧数据 ({old_count} 行) 并导入 {inserted} 行到 ticker_metrics 表")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())