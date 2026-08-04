#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""signal_ledger.py — 信号台账与事后复盘

每次策略扫描后，将可执行决策卡片记入 data/signal_ledger.csv。
后续用行情回填 5/10/20 日收益与是否触及止损，并生成复盘报告。

用法：
  # 通常由 strategy_radar 自动调用；也可单独：
  python scripts/signal_ledger.py --fill-outcomes
  python scripts/signal_ledger.py --review
"""

from __future__ import annotations

import csv
import hashlib
import math
import pathlib
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

BASE_DIR = pathlib.Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
OUTPUT_DIR = BASE_DIR / "output"
LEDGER_PATH = DATA_DIR / "signal_ledger.csv"
RAW_DIR = DATA_DIR / "raw"

# 记入台账的动作（HOLD 默认不记，避免噪音）
LEDGER_ACTIONS = frozenset({
    "EXIT", "TRIM", "REBUY", "BUY_LEFT", "ADD", "WATCH",
})

HORIZONS = (5, 10, 20)

LEDGER_FIELDS = [
    "signal_id",
    "date",
    "action",
    "ticker",
    "priority",
    "module",
    "price",
    "stop",
    "target",
    "size_pct",
    "confidence",
    "why",
    "mode",
    "status",  # open | filled | expired
    "ret_5d",
    "ret_10d",
    "ret_20d",
    "max_dd_20d",
    "hit_stop",
    "hit_target",
    "outcome_note",
    "filled_at",
]


def _safe_float(v: Any, default: Optional[float] = None) -> Optional[float]:
    if v is None or v == "":
        return default
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return default
        return f
    except (TypeError, ValueError):
        return default


def _parse_price_field(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return _safe_float(v)
    s = str(v).strip().replace("$", "").replace(",", "")
    return _safe_float(s)


def make_signal_id(date: str, action: str, ticker: str, mode: str = "LIVE") -> str:
    raw = f"{date}|{action}|{ticker}|{mode}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


def _ensure_ledger() -> None:
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not LEDGER_PATH.is_file():
        with LEDGER_PATH.open("w", encoding="utf-8-sig", newline="") as f:
            csv.DictWriter(f, fieldnames=LEDGER_FIELDS).writeheader()


def load_ledger() -> list[dict[str, str]]:
    _ensure_ledger()
    with LEDGER_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    # 兼容旧列缺失
    out = []
    for r in rows:
        row = {k: r.get(k, "") or "" for k in LEDGER_FIELDS}
        out.append(row)
    return out


def save_ledger(rows: list[dict[str, str]]) -> None:
    _ensure_ledger()
    with LEDGER_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in LEDGER_FIELDS})


def append_cards_to_ledger(cards: list[Any], mode: str = "LIVE") -> int:
    """将决策卡片写入台账。同日同动作同标的覆盖更新（不重复堆叠）。

    Returns:
        新增或更新的条数
    """
    if mode and str(mode).startswith("ASOF"):
        # 回测模式默认不污染实盘台账
        return 0

    rows = load_ledger()
    by_id = {r["signal_id"]: r for r in rows if r.get("signal_id")}
    changed = 0

    for c in cards:
        # 支持 dataclass 或 dict
        if hasattr(c, "__dataclass_fields__"):
            d = {f: getattr(c, f) for f in c.__dataclass_fields__}
        else:
            d = dict(c)

        action = str(d.get("action") or "").upper()
        if action not in LEDGER_ACTIONS:
            continue
        # P2 的 WATCH 噪音大，仅记 P0/P1
        priority = str(d.get("priority") or "P2")
        if action == "WATCH" and priority == "P2":
            continue

        ticker = str(d.get("ticker") or "").upper()
        date = str(d.get("date") or datetime.now().strftime("%Y-%m-%d"))[:10]
        card_mode = str(d.get("mode") or mode or "LIVE")
        sid = make_signal_id(date, action, ticker, card_mode)

        existing = by_id.get(sid)
        # 已回填结果的记录：只更新 why/confidence 等元数据，保留 outcome
        base = {
            "signal_id": sid,
            "date": date,
            "action": action,
            "ticker": ticker,
            "priority": priority,
            "module": str(d.get("module") or ""),
            "price": str(d.get("price") or ""),
            "stop": str(d.get("stop") or ""),
            "target": str(d.get("target") or ""),
            "size_pct": str(d.get("size_pct") or ""),
            "confidence": str(d.get("confidence") or ""),
            "why": str(d.get("why") or "")[:500],
            "mode": card_mode,
            "status": "open",
            "ret_5d": "",
            "ret_10d": "",
            "ret_20d": "",
            "max_dd_20d": "",
            "hit_stop": "",
            "hit_target": "",
            "outcome_note": "",
            "filled_at": "",
        }
        if existing and existing.get("status") in ("filled", "partial"):
            for k in (
                "ret_5d", "ret_10d", "ret_20d", "max_dd_20d",
                "hit_stop", "hit_target", "outcome_note", "filled_at", "status",
            ):
                base[k] = existing.get(k, "")
            # 元数据仍可刷新
            for k in ("priority", "module", "price", "stop", "target", "size_pct", "confidence", "why"):
                if base.get(k):
                    existing[k] = base[k]
            by_id[sid] = existing
        else:
            by_id[sid] = base
        changed += 1

    # 保持按日期排序
    all_rows = list(by_id.values())
    all_rows.sort(key=lambda r: (r.get("date", ""), r.get("ticker", ""), r.get("action", "")))
    save_ledger(all_rows)
    return changed


def _load_price_series(ticker: str) -> list[tuple[datetime, float]]:
    """从 data/raw/{TICKER}_180d.csv 读收盘价序列。"""
    path = RAW_DIR / f"{ticker.upper()}_180d.csv"
    if not path.is_file():
        return []
    try:
        import pandas as pd
        df = pd.read_csv(path)
        cols = {c.lower(): c for c in df.columns}
        date_col = cols.get("date")
        close_col = cols.get("close")
        if not date_col or not close_col:
            return []
        df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
        df = df.dropna(subset=[date_col, close_col]).sort_values(date_col)
        out: list[tuple[datetime, float]] = []
        for _, row in df.iterrows():
            try:
                dt = row[date_col].to_pydatetime()
                px = float(row[close_col])
                if math.isfinite(px):
                    out.append((dt, px))
            except Exception:
                continue
        return out
    except Exception:
        return []


def _index_on_or_after(series: list[tuple[datetime, float]], day: datetime) -> Optional[int]:
    day0 = day.replace(hour=0, minute=0, second=0, microsecond=0)
    for i, (dt, _) in enumerate(series):
        d0 = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        if d0 >= day0:
            return i
    return None


def _compute_forward_stats(
    series: list[tuple[datetime, float]],
    entry_idx: int,
    entry_price: float,
    stop: Optional[float],
    target: Optional[float],
    horizon: int,
) -> dict[str, Any]:
    """从 entry_idx 起向前 horizon 个交易日统计。"""
    end = min(len(series), entry_idx + horizon + 1)
    window = series[entry_idx:end]
    if len(window) < 2:
        return {}

    prices = [p for _, p in window]
    # 入场用信号价，若无则用当日收盘
    ep = entry_price if entry_price and entry_price > 0 else prices[0]
    if ep <= 0:
        return {}

    last = prices[-1]
    ret = (last / ep) - 1.0
    peak = prices[0]
    max_dd = 0.0
    hit_stop = False
    hit_target = False
    for p in prices:
        if p > peak:
            peak = p
        dd = (p / peak) - 1.0
        if dd < max_dd:
            max_dd = dd
        if stop and stop > 0 and p <= stop:
            hit_stop = True
        if target and target > 0 and p >= target:
            hit_target = True

    return {
        "ret": ret,
        "max_dd": max_dd,
        "hit_stop": hit_stop,
        "hit_target": hit_target,
        "bars": len(window) - 1,
    }


def fill_outcomes(as_of: Optional[str] = None, min_age_days: int = 5) -> int:
    """回填到期信号的事后表现。

    Returns:
        更新条数
    """
    rows = load_ledger()
    if not rows:
        return 0

    today = datetime.now().date()
    if as_of:
        today = datetime.strptime(as_of, "%Y-%m-%d").date()

    # 缓存行情
    series_cache: dict[str, list[tuple[datetime, float]]] = {}
    updated = 0

    for r in rows:
        if r.get("mode", "LIVE") != "LIVE" and str(r.get("mode", "")).startswith("ASOF"):
            continue
        if r.get("status") == "filled" and r.get("ret_20d"):
            continue

        try:
            sig_date = datetime.strptime(r["date"][:10], "%Y-%m-%d").date()
        except Exception:
            continue

        age = (today - sig_date).days
        if age < min_age_days:
            continue

        ticker = r["ticker"].upper()
        if ticker not in series_cache:
            series_cache[ticker] = _load_price_series(ticker)
        series = series_cache[ticker]
        if not series:
            r["outcome_note"] = "无 raw 行情，无法回填"
            continue

        entry_price = _parse_price_field(r.get("price"))
        stop = _parse_price_field(r.get("stop"))
        target = _parse_price_field(r.get("target"))
        action = r.get("action", "")

        # 找信号日或之后首个交易日
        idx = _index_on_or_after(series, datetime.combine(sig_date, datetime.min.time()))
        if idx is None:
            r["outcome_note"] = "信号日后无行情"
            continue

        if entry_price is None or entry_price <= 0:
            entry_price = series[idx][1]

        # 卖出类动作：收益符号反转（价跌 = 正确）
        invert = action in ("EXIT", "TRIM")

        notes = []
        for h in HORIZONS:
            if age < h and h > min_age_days:
                # 未满该窗口则尽量填已有 bar
                pass
            stats = _compute_forward_stats(series, idx, entry_price, stop, target, h)
            if not stats:
                continue
            ret = stats["ret"]
            if invert:
                ret = -ret
            key = f"ret_{h}d"
            r[key] = f"{ret:.4f}"
            if h == 20:
                r["max_dd_20d"] = f"{stats['max_dd']:.4f}"
                r["hit_stop"] = "1" if stats["hit_stop"] else "0"
                r["hit_target"] = "1" if stats["hit_target"] else "0"
            notes.append(f"{h}d={ret:+.1%}({stats['bars']}bars)")

        if r.get("ret_5d") or r.get("ret_10d") or r.get("ret_20d"):
            if age >= 20 and r.get("ret_20d"):
                r["status"] = "filled"
            else:
                r["status"] = "partial"
            r["filled_at"] = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
            r["outcome_note"] = "; ".join(notes)
            updated += 1

    save_ledger(rows)
    return updated


def generate_review_report(output_dir: Optional[pathlib.Path] = None) -> pathlib.Path:
    """根据台账生成复盘 Markdown。"""
    out = output_dir or OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    rows = load_ledger()

    lines: list[str] = []
    lines.append("# 📈 信号台账复盘 Signal Review")
    lines.append("")
    lines.append(f"**生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M')}  ")
    lines.append(f"**台账路径**：`data/signal_ledger.csv`  ")
    lines.append(f"**记录数**：{len(rows)}  ")
    lines.append("")

    if not rows:
        lines.append("_尚无信号记录。运行策略扫描后会自动写入。_")
        path = out / "signal_review_latest.md"
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    # 开放 / 已回填
    open_rows = [r for r in rows if r.get("status") in ("", "open")]
    filled = [r for r in rows if r.get("status") in ("filled", "partial") and r.get("ret_10d")]

    lines.append("## 总览")
    lines.append("")
    lines.append(f"- 待回填 / 未到期：`{len(open_rows)}`")
    lines.append(f"- 已有结果（partial/filled）：`{len(filled)}`")
    lines.append("")

    def _avg_ret(rs: list[dict], key: str) -> Optional[float]:
        vals = [_safe_float(r.get(key)) for r in rs]
        vals = [v for v in vals if v is not None]
        if not vals:
            return None
        return sum(vals) / len(vals)

    def _win_rate(rs: list[dict], key: str) -> Optional[float]:
        vals = [_safe_float(r.get(key)) for r in rs]
        vals = [v for v in vals if v is not None]
        if not vals:
            return None
        return sum(1 for v in vals if v > 0) / len(vals)

    if filled:
        lines.append("## 按动作统计（有 10 日结果）")
        lines.append("")
        lines.append("| 动作 | 样本 | 10日均收益 | 10日胜率 | 20日均收益 | 触止损率 |")
        lines.append("|------|------|------------|----------|------------|----------|")
        by_action: dict[str, list] = defaultdict(list)
        for r in filled:
            by_action[r.get("action", "?")].append(r)
        for action in sorted(by_action.keys()):
            rs = by_action[action]
            a10 = _avg_ret(rs, "ret_10d")
            w10 = _win_rate(rs, "ret_10d")
            a20 = _avg_ret(rs, "ret_20d")
            stops = [r for r in rs if r.get("hit_stop") == "1"]
            stop_rate = len(stops) / len(rs) if rs else 0
            lines.append(
                f"| {action} | {len(rs)} | "
                f"{a10:+.1%} | {w10:.0%} | "
                f"{(f'{a20:+.1%}' if a20 is not None else 'n/a')} | "
                f"{stop_rate:.0%} |"
                if a10 is not None and w10 is not None
                else f"| {action} | {len(rs)} | n/a | n/a | n/a | n/a |"
            )
        lines.append("")

        lines.append("## 按模块统计")
        lines.append("")
        by_mod: dict[str, list] = defaultdict(list)
        for r in filled:
            by_mod[r.get("module", "?")].append(r)
        lines.append("| 模块 | 样本 | 10日均收益 | 10日胜率 |")
        lines.append("|------|------|------------|----------|")
        for mod in sorted(by_mod.keys()):
            rs = by_mod[mod]
            a10 = _avg_ret(rs, "ret_10d")
            w10 = _win_rate(rs, "ret_10d")
            if a10 is None or w10 is None:
                lines.append(f"| {mod} | {len(rs)} | n/a | n/a |")
            else:
                lines.append(f"| {mod} | {len(rs)} | {a10:+.1%} | {w10:.0%} |")
        lines.append("")

    # 最近信号
    lines.append("## 最近信号（最多 20 条）")
    lines.append("")
    lines.append("| 日期 | 动作 | 标的 | 优先级 | 价 | 置信度 | 状态 | 10日收益 |")
    lines.append("|------|------|------|--------|-----|--------|------|----------|")
    recent = sorted(rows, key=lambda r: r.get("date", ""), reverse=True)[:20]
    for r in recent:
        r10 = r.get("ret_10d") or ""
        if r10:
            try:
                r10 = f"{float(r10):+.1%}"
            except Exception:
                pass
        lines.append(
            f"| {r.get('date','')} | {r.get('action','')} | {r.get('ticker','')} | "
            f"{r.get('priority','')} | {r.get('price','')} | {r.get('confidence','')} | "
            f"{r.get('status','')} | {r10} |"
        )
    lines.append("")

    lines.append("## 使用说明")
    lines.append("")
    lines.append("- 台账在每次 `strategy_radar` / 决策摘要后自动追加。")
    lines.append("- 一键脚本会自动 `--fill-outcomes` 回填到期信号。")
    lines.append("- 卖出类（EXIT/TRIM）的收益已按「做空视角」取反：价跌记为正贡献。")
    lines.append("- 样本少时统计仅供参考，勿过度拟合阈值。")
    lines.append("")

    path = out / "signal_review_latest.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    # 带日期副本
    tag = datetime.now().strftime("%Y%m%d")
    (out / f"signal_review_{tag}.md").write_text("\n".join(lines), encoding="utf-8")
    return path


def process_after_decision(
    cards: list[Any],
    mode: str = "LIVE",
) -> dict[str, Any]:
    """决策摘要后的一站式：写台账 → 回填 → 复盘报告。"""
    n_append = append_cards_to_ledger(cards, mode=mode)
    n_fill = 0
    review_path = None
    try:
        n_fill = fill_outcomes()
    except Exception as e:
        print(f"[WARN] 台账回填失败: {e}")
    try:
        review_path = generate_review_report()
    except Exception as e:
        print(f"[WARN] 复盘报告失败: {e}")
    return {
        "appended": n_append,
        "filled": n_fill,
        "ledger": LEDGER_PATH,
        "review": review_path,
    }


def main() -> None:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="信号台账与复盘")
    parser.add_argument("--fill-outcomes", action="store_true", help="回填到期信号事后表现")
    parser.add_argument("--review", action="store_true", help="仅生成复盘报告")
    parser.add_argument("--as-of", type=str, default=None, help="回填截止日期 YYYY-MM-DD")
    parser.add_argument("--from-decision-csv", type=str, default=None,
                        help="从 decision_*.csv 导入台账")
    args = parser.parse_args()

    did = False
    if args.from_decision_csv:
        path = pathlib.Path(args.from_decision_csv)
        if not path.is_file():
            print(f"[ERR] 文件不存在: {path}")
            sys.exit(1)
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            cards = list(csv.DictReader(f))
        n = append_cards_to_ledger(cards)
        print(f"[OK] 从 CSV 写入/更新 {n} 条 → {LEDGER_PATH}")
        did = True

    if args.fill_outcomes:
        n = fill_outcomes(as_of=args.as_of)
        print(f"[OK] 回填更新 {n} 条")
        did = True

    if args.review or args.fill_outcomes or args.from_decision_csv:
        p = generate_review_report()
        print(f"[OK] 复盘报告 → {p}")
        did = True

    if not did:
        parser.print_help()
        print(f"\n台账文件: {LEDGER_PATH}")
        print(f"当前记录: {len(load_ledger())} 条")


if __name__ == "__main__":
    main()
