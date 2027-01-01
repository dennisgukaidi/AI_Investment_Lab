import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "investment_lab.db"

def main():
    if not DB_PATH.is_file():
        print("DB not found")
        return
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    
    # 1. 检查当前最新日期
    cur.execute("SELECT DISTINCT Date FROM ticker_metrics ORDER BY Date DESC LIMIT 5")
    dates = [r[0] for r in cur.fetchall()]
    print(f"[INFO] ticker_metrics 最近日期: {dates}")
    
    # 2. 清理 2026-09-21 及以后的脏数据（或 Close_Price 为空的记录）
    cur.execute("DELETE FROM ticker_metrics WHERE Date >= '2026-09-21' OR Close_Price IS NULL OR Close_Price <= 0")
    deleted_tm = cur.rowcount
    cur.execute("DELETE FROM quantitative WHERE date >= '2026-09-21'")
    deleted_q = cur.rowcount
    cur.execute("DELETE FROM fundamentals WHERE date >= '2026-09-21'")
    cur.execute("DELETE FROM sentiment WHERE date >= '2026-09-21'")
    cur.execute("DELETE FROM macro WHERE date >= '2026-09-21'")
    conn.commit()
    
    cur.execute("SELECT DISTINCT Date FROM ticker_metrics ORDER BY Date DESC LIMIT 3")
    new_dates = [r[0] for r in cur.fetchall()]
    print(f"[OK] 已清理脏数据：ticker_metrics 删除 {deleted_tm} 行，quantitative 删除 {deleted_q} 行")
    print(f"[INFO] 清理后最新日期: {new_dates}")
    conn.close()

if __name__ == "__main__":
    main()
