#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""decision_brief.py — 决策就绪层

将 strategy_radar 五模块结果收敛为：
  1. 30 秒决策摘要（Markdown）
  2. 标准化决策卡片表（CSV）
  3. 结构化快照（JSON，供次日 diff）
  4. 相对上次扫描的变化视图

设计原则：
  - 不改动你的策略阈值与模块逻辑，只做「呈现 + 排序 + 置信度 + 组合约束提示」
  - 默认 HOLD：字段不全或冲突时不进「今日动作」
  - 先处理持仓风险，再看左侧机会
"""

from __future__ import annotations

import csv
import json
import math
import pathlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

BASE_DIR = pathlib.Path(__file__).resolve().parents[1]
OUTPUT_DIR = BASE_DIR / "output"
DATA_DIR = BASE_DIR / "data"
STATE_FILE = OUTPUT_DIR / "decision_state.json"

# 主题敞口（用于组合集中度提示，非硬性禁止）
THEME_MAP: dict[str, str] = {
    "NVDA": "AI_SEMI",
    "AVGO": "AI_SEMI",
    "TSM": "AI_SEMI",
    "AMD": "AI_SEMI",
    "INTC": "AI_SEMI",
    "ORCL": "AI_SOFT",
    "GOOG": "MEGA_TECH",
    "AMZN": "MEGA_TECH",
    "AAPL": "MEGA_TECH",
    "TSLA": "EV_GROWTH",
    "CEG": "POWER",
    "VST": "POWER",
    "LMT": "DEFENSE",
    "AXP": "FINANCE",
    "WMT": "CONSUMER",
    "COST": "CONSUMER",
    "VTIP": "SAFE",
    "IAU": "SAFE",
    "SPCX": "SPAC",
}

# 动作紧急度排序（越小越优先）
ACTION_RANK = {
    "EXIT": 0,
    "TRIM": 1,
    "REBUY": 2,
    "BUY_LEFT": 3,
    "ADD": 4,
    "HOLD": 5,
    "WATCH": 6,
    "SKIP": 7,
}

URGENCY_RANK = {"P0": 0, "P1": 1, "P2": 2}

# 与现有持仓高相关时，新建左侧降级为 WATCH
CORR_HARD_CAP = 0.70

# Maximum number of open FIFO lots per ticker for new add recommendations.
MAX_OPEN_TRANCHES = 3


@dataclass
class DecisionCard:
    date: str
    priority: str  # P0 / P1 / P2
    action: str
    ticker: str
    size_pct: str
    price: str
    stop: str
    target: str
    confidence: int
    urgency_note: str
    why: str
    module: str
    data_quality: str
    conflict: str = ""
    mode: str = "LIVE"

    def sort_key(self) -> tuple:
        return (
            URGENCY_RANK.get(self.priority, 9),
            ACTION_RANK.get(self.action, 9),
            -self.confidence,
            self.ticker,
        )


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None:
            return default
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return default
        return f
    except (TypeError, ValueError):
        return default


def _fmt_price(v: Any) -> str:
    f = _safe_float(v, float("nan"))
    if math.isnan(f) or f == 0:
        return ""
    return f"{f:.2f}"


def _fmt_pct(v: Any, as_ratio: bool = True) -> str:
    f = _safe_float(v, float("nan"))
    if math.isnan(f):
        return ""
    if as_ratio and abs(f) <= 1.5:
        return f"{f:.1%}"
    return f"{f:.1f}%"


def check_data_quality(ticker: str) -> dict[str, Any]:
    """检查单标的数据文件完整性。"""
    t = ticker.upper()
    checks = {
        "raw": DATA_DIR / "raw" / f"{t}_180d.csv",
        "news": DATA_DIR / "news" / f"{t}_news.json",
        "fundamentals": DATA_DIR / "fundamentals" / f"{t}_fundamentals.json",
        "alternative": DATA_DIR / "alternative" / f"{t}_alternative.json",
        "analysis": DATA_DIR / "analysis" / f"{t}_metrics.json",
    }
    missing = []
    for name, path in checks.items():
        if not path.is_file() or path.stat().st_size <= 0:
            missing.append(name)
    complete = len(missing) == 0
    label = "完整" if complete else f"缺:{','.join(missing)}"
    return {"complete": complete, "missing": missing, "label": label, "score_delta": 0 if complete else -15 * len(missing)}


def _theme_exposure(enriched: dict[str, dict[str, Any]]) -> dict[str, float]:
    """按主题汇总实际权重。"""
    out: dict[str, float] = {}
    for t, e in enriched.items():
        theme = THEME_MAP.get(t.upper(), "OTHER")
        w = _safe_float(e.get("actual_weight"))
        out[theme] = out.get(theme, 0.0) + w
    return out


def _portfolio_summary(enriched: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not enriched:
        return {
            "total_equity": 0.0,
            "cash": 0.0,
            "cash_pct": 0.0,
            "positions": 0,
            "themes": {},
            "holdings_weight": {},
        }
    sample = next(iter(enriched.values()))
    cash = _safe_float(sample.get("cash_balance"))
    pos_value = sum(_safe_float(e.get("current_value")) for e in enriched.values())
    total = pos_value + cash
    cash_pct = (cash / total) if total > 0 else 0.0
    holdings_weight = {
        t: (_safe_float(e.get("current_value")) / total if total > 0 else 0.0)
        for t, e in enriched.items()
    }
    return {
        "total_equity": total,
        "cash": cash,
        "cash_pct": cash_pct,
        "positions": len(enriched),
        "position_value": pos_value,
        "themes": _theme_exposure(enriched),
        "holdings_weight": holdings_weight,
    }


def _base_confidence(
    macro_ok: bool,
    data_q: dict[str, Any],
    axes_ok: int = 0,
    axes_total: int = 0,
    extra: int = 0,
) -> int:
    score = 50
    score += 10 if macro_ok else -20
    score += max(data_q.get("score_delta", 0), -45)
    if axes_total > 0:
        score += int(20 * axes_ok / axes_total)
    score += extra
    return max(0, min(100, score))


def _corr_conflict(
    ticker: str,
    holdings: dict[str, dict[str, Any]],
    metrics_row: Optional[dict[str, Any]],
) -> str:
    """高相关提示（依赖 ticker_metrics.Max_Corr_R2 若存在）。"""
    if not holdings or ticker.upper() in {h.upper() for h in holdings}:
        return ""
    r2 = None
    if metrics_row:
        r2 = metrics_row.get("Max_Corr_R2")
    if r2 is None:
        # 主题重叠软提示
        theme = THEME_MAP.get(ticker.upper())
        if not theme or theme in ("SAFE", "OTHER"):
            return ""
        same = [h for h in holdings if THEME_MAP.get(h.upper()) == theme]
        if same:
            return f"主题重叠 {theme}（已有 {','.join(same)}）"
        return ""
    r2f = _safe_float(r2, 0.0)
    if r2f >= CORR_HARD_CAP:
        return f"Max_Corr_R2={r2f:.2f}≥{CORR_HARD_CAP:.2f}，新建仓建议降级为观望"
    if r2f >= 0.50:
        return f"中等相关 Max_Corr_R2={r2f:.2f}，注意分散"
    return ""


def build_cards(ctx: dict[str, Any]) -> list[DecisionCard]:
    """从雷达扫描上下文构建决策卡片。"""
    mode = ctx.get("mode", "LIVE")
    date_str = ctx.get("scan_date") or datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
    macro_result = ctx.get("macro_result") or {}
    system_status = macro_result.get("system_status") or ctx.get("system_status") or "UNKNOWN"
    macro_ok = system_status == "OPERATIONAL"

    left_signals: list[dict] = ctx.get("left_signals") or []
    right_evaluations: dict = ctx.get("right_evaluations") or {}
    washout_results: dict = ctx.get("washout_results") or {}
    active_holdings: dict = ctx.get("active_holdings") or {}
    enriched: dict = ctx.get("enriched_holdings") or {}
    kelly_results: dict = ctx.get("kelly_results") or {}
    module5: dict = ctx.get("module5_results") or {}
    metrics_by_ticker: dict = ctx.get("metrics_by_ticker") or {}
    portfolio_risk: dict = ctx.get("portfolio_risk") or {}
    risk_budget_exhausted = bool(portfolio_risk.get("exhausted"))

    cards: list[DecisionCard] = []
    acted: set[str] = set()

    # ---- 模块五：出场 / 减仓 / 价值持有（持仓优先） ----
    for ticker, m5 in module5.items():
        if not m5.get("triggered"):
            continue
        tag = (m5.get("primary_action_tag") or "").upper()
        detail = m5.get("primary_action") or ""
        e = enriched.get(ticker) or active_holdings.get(ticker) or {}
        row = metrics_by_ticker.get(ticker) or {}
        dq = check_data_quality(ticker)
        price = e.get("current_price") or row.get("Close_Price")
        stop = row.get("Hard_Stop_Loss")
        target = row.get("Target_Aggressive")
        qty = e.get("total_qty") or active_holdings.get(ticker, {}).get("total_qty")
        weight = e.get("actual_weight")

        if tag in ("TAKE_PROFIT_ALL", "BREAKEVEN_EXIT"):
            action, priority, size = "EXIT", "P0", "清仓/锁定"
        elif tag in ("REDUCE_POSITION", "PORTFOLIO_REBALANCE", "REDUCE_DEFENSIVE"):
            action, priority, size = "TRIM", "P0", "减 1/3~1/2"
        elif tag in ("VALUE_HOLD", "HOLD_WAIT"):
            action, priority, size = "HOLD", "P1", "持有等待，停止补仓"
        else:
            action, priority, size = "TRIM", "P1", "按报告执行"

        conf = _base_confidence(macro_ok, dq, axes_ok=2, axes_total=3, extra=15 if action in ("EXIT", "TRIM") else 5)
        why_parts = [detail[:180]] if detail else [f"模块五 {tag}"]
        if weight is not None:
            why_parts.append(f"实际权重 {_fmt_pct(weight)}")
        k = kelly_results.get(ticker) or {}
        if k.get("final_target_weight"):
            why_parts.append(f"凯利目标 {_fmt_pct(k.get('final_target_weight'))}")

        cards.append(
            DecisionCard(
                date=date_str,
                priority=priority,
                action=action,
                ticker=ticker,
                size_pct=size if not weight else f"{size}（现仓{_fmt_pct(weight)}）",
                price=_fmt_price(price),
                stop=_fmt_price(stop),
                target=_fmt_price(target),
                confidence=conf,
                urgency_note="持仓风险/出场" if action in ("EXIT", "TRIM") else "持仓管理",
                why="；".join(why_parts)[:300],
                module="M5",
                data_quality=dq["label"],
                conflict="",
                mode=mode,
            )
        )
        acted.add(ticker)

    # ---- 模块四：防洗飞回补 ----
    for ticker, w in washout_results.items():
        if not w.get("activated"):
            continue
        path_ok = w.get("path_a_triggered") or w.get("path_b_triggered")
        if not path_ok:
            continue
        row = metrics_by_ticker.get(ticker) or {}
        dq = check_data_quality(ticker)
        price = row.get("Close_Price")
        conf = _base_confidence(macro_ok, dq, axes_ok=2, axes_total=2, extra=10)
        if not macro_ok:
            conf = min(conf, 40)
        paths = []
        if w.get("path_a_triggered"):
            paths.append("路径A动能修复")
        if w.get("path_b_triggered"):
            paths.append("路径B指标共振")
        action = "REBUY"
        priority = "P0"
        conflict_text = "" if macro_ok else "大盘非 OPERATIONAL，回补需人工确认"
        if risk_budget_exhausted:
            action = "WATCH"
            priority = "P2"
            conf = min(conf, 35)
            conflict_text = "组合回撤达到 30% 上限，暂停补仓/回补"
        cards.append(
            DecisionCard(
                date=date_str,
                priority=priority,
                action=action,
                ticker=ticker,
                size_pct="10%-15% 试探",
                price=_fmt_price(price),
                stop=_fmt_price(row.get("Hard_Stop_Loss")),
                target=_fmt_price(row.get("Target_Aggressive")),
                confidence=conf,
                urgency_note="止损后回补窗口",
                why=w.get("recommendation") or " + ".join(paths),
                module="M4",
                data_quality=dq["label"],
                conflict=conflict_text,
                mode=mode,
            )
        )
        acted.add(ticker)

    # ---- 模块二：左侧建仓 ----
    for sig in left_signals:
        ticker = sig.get("ticker")
        if not ticker:
            continue
        row = metrics_by_ticker.get(ticker) or {}
        dq = check_data_quality(ticker)
        axes = sum(1 for k in ("valuation_ok", "momentum_ok", "probability_ok") if sig.get(k))
        conf = _base_confidence(macro_ok, dq, axes_ok=axes, axes_total=3, extra=15)
        conflict = _corr_conflict(ticker, active_holdings, row)
        theme = THEME_MAP.get(ticker.upper(), "")
        themes = _theme_exposure(enriched)
        if theme and themes.get(theme, 0) >= 0.25:
            extra = f"主题 {theme} 敞口已达 {_fmt_pct(themes[theme])}"
            conflict = f"{conflict}；{extra}" if conflict else extra

        action = "BUY_LEFT"
        priority = "P0"
        size = sig.get("position_range") or "10%-15%"
        # 组合约束：高相关 / 主题过重 → 降级 WATCH
        if conflict and ("Max_Corr_R2" in conflict or "敞口已达" in conflict):
            action = "WATCH"
            priority = "P1"
            conf = min(conf, 55)
        if not macro_ok:
            action = "WATCH"
            priority = "P2"
            conf = min(conf, 35)
            conflict = (conflict + "；" if conflict else "") + "熔断中禁止左侧新开"

        # 已有持仓的左侧信号 → 视为补仓机会而非全新开
        if ticker in active_holdings and action == "BUY_LEFT":
            action = "ADD"
            priority = "P1"
            size = "左侧补仓 5%-10%"

        if risk_budget_exhausted and action in ("BUY_LEFT", "ADD"):
            action = "HOLD" if ticker in active_holdings else "WATCH"
            priority = "P2"
            conf = min(conf, 35)
            conflict = (conflict + "；" if conflict else "") + "组合回撤达到 30% 上限，暂停补仓"
        open_lots = len((active_holdings.get(ticker) or {}).get("lots", []))
        if action == "ADD" and open_lots >= MAX_OPEN_TRANCHES:
            action = "HOLD"
            priority = "P2"
            conf = min(conf, 35)
            conflict = (
                (conflict + "；" if conflict else "")
                + f"已持有 {open_lots} 个批次，达到最多 {MAX_OPEN_TRANCHES} 批限制，停止补仓"
            )

        why = " | ".join(
            filter(
                None,
                [
                    sig.get("detail_valuation"),
                    sig.get("detail_momentum"),
                    sig.get("detail_probability"),
                ],
            )
        )[:300]

        cards.append(
            DecisionCard(
                date=date_str,
                priority=priority,
                action=action,
                ticker=ticker,
                size_pct=str(size),
                price=_fmt_price(sig.get("entry_price") or row.get("Close_Price")),
                stop=_fmt_price(sig.get("left_stop_loss") or row.get("Hard_Stop_Loss")),
                target=_fmt_price(row.get("Target_Aggressive")),
                confidence=conf,
                urgency_note="三维共振左侧" if action in ("BUY_LEFT", "ADD") else "左侧条件降级观望",
                why=why or "左侧三维共振",
                module="M2",
                data_quality=dq["label"],
                conflict=conflict,
                mode=mode,
            )
        )
        acted.add(ticker)

    # ---- 模块三：右侧加仓就绪（持仓） ----
    for ticker, ev in right_evaluations.items():
        if ticker in acted and not ev.get("ready"):
            continue
        if not ev.get("ready"):
            continue
        if not ev.get("is_holding") and ticker not in active_holdings:
            # 非持仓的右侧评估已由左侧卡片覆盖
            if ticker in acted:
                continue
        row = metrics_by_ticker.get(ticker) or {}
        dq = check_data_quality(ticker)
        conf = _base_confidence(macro_ok, dq, axes_ok=2, axes_total=3, extra=5)
        # 超配则降级
        e = enriched.get(ticker) or {}
        k = kelly_results.get(ticker) or {}
        conflict = ""
        action = "ADD"
        priority = "P1"
        actual_w = _safe_float(e.get("actual_weight"))
        target_w = _safe_float(k.get("final_target_weight"))
        if target_w > 0 and actual_w > target_w * 1.2:
            action = "HOLD"
            priority = "P2"
            conflict = f"已超凯利目标（实际{_fmt_pct(actual_w)} > 目标{_fmt_pct(target_w)}×1.2）"
            conf = min(conf, 50)
        if action == "ADD" and risk_budget_exhausted:
            action = "HOLD"
            priority = "P2"
            conf = min(conf, 35)
            conflict = "组合回撤达到 30% 上限，暂停加仓"
        open_lots = len((active_holdings.get(ticker) or {}).get("lots", []))
        if action == "ADD" and open_lots >= MAX_OPEN_TRANCHES:
            action = "HOLD"
            priority = "P2"
            conf = min(conf, 35)
            conflict = f"已持有 {open_lots} 个批次，达到最多 {MAX_OPEN_TRANCHES} 批限制，停止加仓"

        if ticker in acted and action == "ADD":
            # 已有更优先卡片，跳过重复 ADD
            continue

        cards.append(
            DecisionCard(
                date=date_str,
                priority=priority,
                action=action,
                ticker=ticker,
                size_pct="右侧加仓（向主力靠拢）" if action == "ADD" else "维持",
                price=_fmt_price(ev.get("close_price") or row.get("Close_Price")),
                stop=_fmt_price(ev.get("main_stop_loss") or row.get("Hard_Stop_Loss")),
                target=_fmt_price(row.get("Target_Aggressive")),
                confidence=conf,
                urgency_note="右侧趋势确认" if action == "ADD" else "超配不建议加",
                why=ev.get("reason") or "",
                module="M3",
                data_quality=dq["label"],
                conflict=conflict,
                mode=mode,
            )
        )
        acted.add(ticker)

    # ---- 其余持仓：默认 HOLD ----
    for ticker, pos in active_holdings.items():
        if ticker in acted:
            continue
        e = enriched.get(ticker) or {}
        row = metrics_by_ticker.get(ticker) or {}
        dq = check_data_quality(ticker)
        conf = _base_confidence(macro_ok, dq, axes_ok=1, axes_total=3, extra=0)
        pnl = e.get("pnl_pct")
        why = f"无强制信号，维持持仓"
        if pnl is not None:
            why += f"；浮盈 {_fmt_pct(pnl)}"
        k = kelly_results.get(ticker) or {}
        if k.get("final_target_weight") is not None:
            why += f"；凯利 {_fmt_pct(k.get('final_target_weight'))}"

        cards.append(
            DecisionCard(
                date=date_str,
                priority="P2",
                action="HOLD",
                ticker=ticker,
                size_pct=_fmt_pct(e.get("actual_weight")) or "维持",
                price=_fmt_price(e.get("current_price") or row.get("Close_Price")),
                stop=_fmt_price(row.get("Hard_Stop_Loss")),
                target=_fmt_price(row.get("Target_Aggressive")),
                confidence=conf,
                urgency_note="持仓默认维持",
                why=why,
                module="HOLD",
                data_quality=dq["label"],
                conflict="",
                mode=mode,
            )
        )
        acted.add(ticker)

    # ---- 其余 watchlist 观察标的：默认 WATCH（确保输出表单完整覆盖观察列表） ----
    # 之前卡片只覆盖持仓 + 已触发信号的标的；未触发非持仓的 watchlist 标的
    # （如 AAPL / COST / TSM 等）没有任何卡片，导致输出表单缺少"未开仓/观望"信息。
    # 使用完整 watchlist（而非仅 monitored_tickers）：保证观察列表全量可见，
    # 即使暂无行情数据也以 WATCH + 缺数据标注占位。
    watchlist = ctx.get("watchlist") or []
    for ticker in watchlist:
        t = ticker.upper()
        if t in acted or t in active_holdings:
            continue
        row = metrics_by_ticker.get(t) or {}
        dq = check_data_quality(t)
        conf = _base_confidence(macro_ok, dq, axes_ok=1, axes_total=3, extra=0)

        # 汇总当前关键指标作为观察理由
        why_parts: list[str] = []
        if row:
            pe = row.get("PE_Percentile")
            if pe is not None:
                _pe = _safe_float(pe)
                if not math.isnan(_pe):
                    why_parts.append(f"价格分位 {_pe:.1f}%")
            rsi = row.get("RSI")
            if rsi is not None:
                _rsi = _safe_float(rsi)
                if not math.isnan(_rsi):
                    why_parts.append(f"RSI {_rsi:.1f}")
            wp = row.get("Win_Prob_10d")
            if wp is not None:
                _wp = _safe_float(wp)
                if not math.isnan(_wp):
                    why_parts.append(f"Win_Prob_10d {_wp:.1%}")
        else:
            why_parts.append("ticker_metrics 无数据")
        why = "watchlist 观察标的，暂无强制信号"
        if why_parts:
            why += f"（{' / '.join(why_parts)}）"

        cards.append(
            DecisionCard(
                date=date_str,
                priority="P2",
                action="WATCH",
                ticker=t,
                size_pct="观察仓",
                price=_fmt_price(row.get("Close_Price")),
                stop="",
                target="",
                confidence=conf,
                urgency_note="watchlist 观察",
                why=why,
                module="WATCHLIST",
                data_quality=dq["label"],
                conflict="",
                mode=mode,
            )
        )
        acted.add(t)

    cards = _merge_cards_by_ticker(cards)
    cards.sort(key=lambda c: c.sort_key())
    return cards


def _merge_cards_by_ticker(cards: list[DecisionCard]) -> list[DecisionCard]:
    """同一标的多条信号合并为一条主建议，避免 ADD+WATCH 并排干扰决策。

    保留动作优先级最高的卡片，将其余理由并入 why/conflict。
    """
    if not cards:
        return cards
    by_t: dict[str, list[DecisionCard]] = {}
    for c in cards:
        by_t.setdefault(c.ticker, []).append(c)

    merged: list[DecisionCard] = []
    for ticker, group in by_t.items():
        if len(group) == 1:
            merged.append(group[0])
            continue
        group_sorted = sorted(group, key=lambda c: c.sort_key())
        primary = group_sorted[0]
        extras = group_sorted[1:]
        extra_bits = []
        for e in extras:
            if e.action == primary.action:
                continue
            extra_bits.append(f"[{e.module}/{e.action}] {(e.why or '')[:100]}")
            if e.conflict:
                primary.conflict = (
                    f"{primary.conflict}；{e.conflict}" if primary.conflict else e.conflict
                )
        if extra_bits:
            primary.why = (primary.why or "") + " ‖ 并行信号: " + "；".join(extra_bits)
            primary.why = primary.why[:400]
        # 置信度取主卡片与同向信号的较高值
        primary.confidence = max(primary.confidence, max(e.confidence for e in extras))
        # 若主建议是 ADD/BUY 且存在 VALUE_HOLD 语境，补充持仓提示
        if primary.action in ("ADD", "BUY_LEFT") and any(
            e.action in ("HOLD", "WATCH") and "VALUE" in (e.why or "").upper() for e in extras
        ):
            note = "M5价值持有语境下的补仓/新建"
            primary.urgency_note = f"{primary.urgency_note}；{note}"
        merged.append(primary)
    return merged


def load_previous_state() -> Optional[dict[str, Any]]:
    if not STATE_FILE.is_file():
        return None
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_state(cards: list[DecisionCard], meta: dict[str, Any]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        "meta": meta,
        "cards": [asdict(c) for c in cards],
    }
    STATE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def diff_cards(
    prev: Optional[dict[str, Any]],
    cards: list[DecisionCard],
) -> dict[str, list[str]]:
    """相对上次快照的变化。"""
    changes: dict[str, list[str]] = {
        "new_actions": [],
        "removed_actions": [],
        "action_changed": [],
        "priority_escalated": [],
    }
    if not prev or not prev.get("cards"):
        changes["new_actions"] = [
            f"{c.action} {c.ticker} ({c.priority})"
            for c in cards
            if c.action not in ("HOLD", "SKIP")
        ]
        return changes

    prev_map = {
        f"{c.get('ticker')}|{c.get('action')}": c
        for c in prev["cards"]
        if c.get("action") not in ("HOLD", "SKIP")
    }
    curr_map = {
        f"{c.ticker}|{c.action}": c
        for c in cards
        if c.action not in ("HOLD", "SKIP")
    }
    prev_by_ticker = {}
    for c in prev["cards"]:
        t = c.get("ticker")
        if t:
            prev_by_ticker.setdefault(t, []).append(c)

    for key, c in curr_map.items():
        if key not in prev_map:
            # 同 ticker 动作变化
            old_list = prev_by_ticker.get(c.ticker) or []
            old_actions = {x.get("action") for x in old_list}
            if old_actions and c.action not in old_actions:
                old_a = ",".join(sorted(a for a in old_actions if a))
                changes["action_changed"].append(f"{c.ticker}: {old_a} → {c.action}")
            else:
                changes["new_actions"].append(f"{c.action} {c.ticker} ({c.priority})")

    for key, old in prev_map.items():
        if key not in curr_map:
            changes["removed_actions"].append(
                f"{old.get('action')} {old.get('ticker')}（上次 {old.get('priority')}）"
            )

    # 优先级升级
    prev_prio = {c.get("ticker"): c.get("priority") for c in prev["cards"]}
    for c in cards:
        op = prev_prio.get(c.ticker)
        if op and URGENCY_RANK.get(c.priority, 9) < URGENCY_RANK.get(op, 9):
            changes["priority_escalated"].append(f"{c.ticker}: {op} → {c.priority} ({c.action})")

    return changes


def render_markdown(
    cards: list[DecisionCard],
    meta: dict[str, Any],
    portfolio: dict[str, Any],
    changes: dict[str, list[str]],
    data_quality_issues: list[str],
) -> str:
    now = meta.get("generated_at_local") or datetime.now().strftime("%Y-%m-%d %H:%M")
    status = meta.get("system_status", "UNKNOWN")
    spy = meta.get("spy_regime", "unknown")
    mode = meta.get("mode", "LIVE")
    status_icon = {"OPERATIONAL": "🟢", "CAUTION": "🟡"}.get(status, "🔴")

    # 统计
    actions_today = [c for c in cards if c.action not in ("HOLD", "SKIP") and c.priority in ("P0", "P1")]
    p0 = [c for c in cards if c.priority == "P0"]
    holds = [c for c in cards if c.action == "HOLD"]
    watches = [c for c in cards if c.action == "WATCH"]

    lines: list[str] = []
    lines.append("# 📋 今日投资决策摘要 Decision Brief")
    lines.append("")
    lines.append(f"**生成时间**：{now}  ")
    lines.append(f"**模式**：`{mode}`  ")
    lines.append(f"**大盘**：{status_icon} **{status}**（SPY=`{spy}`）  ")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## ⏱ 30 秒结论")
    lines.append("")

    if status != "OPERATIONAL":
        lines.append("> ⚠️ **宏观熔断中**：暂停左侧新开仓；优先处理持仓防守与现金。")
        lines.append("")

    n_exit = sum(1 for c in actions_today if c.action == "EXIT")
    n_trim = sum(1 for c in actions_today if c.action == "TRIM")
    n_buy = sum(1 for c in actions_today if c.action in ("BUY_LEFT", "ADD", "REBUY"))
    if not actions_today:
        lines.append("- **今日强制动作：无** — 持仓维持，无新开/减仓硬信号。")
    else:
        lines.append(
            f"- **今日动作**：清仓/止盈 {n_exit} · 减仓 {n_trim} · 买入/加仓/回补 {n_buy} · "
            f"P0 必看 **{len(p0)}** 条"
        )

    te = portfolio.get("total_equity") or 0
    cash = portfolio.get("cash") or 0
    cash_pct = portfolio.get("cash_pct") or 0
    if te > 0:
        lines.append(
            f"- **组合**：总市值（含现金）约 `${te:,.0f}` · 现金 `${cash:,.0f}`"
            f"（占比 {cash_pct:.1%}）· 持仓 {portfolio.get('positions', 0)} 只"
        )
    else:
        lines.append("- **组合**：未能计算总市值（检查 holdings.csv 与行情）")

    pr = meta.get("portfolio_risk") or {}
    if pr.get("high_water_mark") is not None:
        dd = pr.get("drawdown")
        dd_text = f"{dd:.1%}" if isinstance(dd, (int, float)) else "—"
        budget_state = "已触发：停止补仓" if pr.get("exhausted") else "未触发，可继续按规则补仓"
        lines.append(
            f"- **风险预算**：组合权益 `${pr.get('equity', 0):,.0f}` · 高水位 `${pr.get('high_water_mark', 0):,.0f}` · "
            f"当前回撤 `{dd_text}` / 上限 `30%` → {budget_state}"
        )

    themes = portfolio.get("themes") or {}
    heavy = [(k, v) for k, v in themes.items() if v >= 0.20 and k not in ("SAFE",)]
    if heavy:
        heavy_s = ", ".join(f"{k} {v:.0%}" for k, v in sorted(heavy, key=lambda x: -x[1]))
        lines.append(f"- **主题集中度**：{heavy_s}")

    lines.append("")
    lines.append("### 建议执行顺序")
    lines.append("1. 处理 **EXIT / TRIM**（腾风险）")
    lines.append("2. 处理 **REBUY**（止损回补窗口）")
    lines.append("3. 处理 **BUY_LEFT / ADD**（新机会，受组合约束）")
    lines.append("4. 其余 **HOLD / WATCH** 仅关注")
    lines.append("")

    # 变化视图
    lines.append("## 🔄 相对上次扫描的变化")
    lines.append("")
    has_change = any(changes.get(k) for k in changes)
    if not has_change:
        lines.append("- 无显著变化（或首次生成快照）。")
    else:
        labels = {
            "new_actions": "新出现动作",
            "removed_actions": "消失的动作",
            "action_changed": "动作变更",
            "priority_escalated": "优先级升级",
        }
        for key, title in labels.items():
            items = changes.get(key) or []
            if not items:
                continue
            lines.append(f"**{title}**")
            for it in items[:20]:
                lines.append(f"- {it}")
            lines.append("")

    # P0
    lines.append("## 🚨 P0 必须处理")
    lines.append("")
    p0_cards = [c for c in cards if c.priority == "P0"]
    if not p0_cards:
        lines.append("_无 P0 项。_")
    else:
        lines.append("| 动作 | 标的 | 仓位/幅度 | 参考价 | 止损 | 目标 | 置信度 | 模块 | 理由 |")
        lines.append("|------|------|-----------|--------|------|------|--------|------|------|")
        for c in p0_cards:
            why = (c.why or "").replace("|", "/")[:80]
            conf = c.confidence
            conf_s = f"{conf}" + (" ⚠️" if conf < 60 else "")
            lines.append(
                f"| **{c.action}** | **{c.ticker}** | {c.size_pct} | {c.price} | {c.stop} | "
                f"{c.target} | {conf_s} | {c.module} | {why} |"
            )
            if c.conflict:
                lines.append(f"| | | | | | | | | ⚡冲突: {c.conflict[:60]} |")
    lines.append("")

    # P1
    lines.append("## 📌 P1 本周关注")
    lines.append("")
    p1_cards = [c for c in cards if c.priority == "P1"]
    if not p1_cards:
        lines.append("_无 P1 项。_")
    else:
        lines.append("| 动作 | 标的 | 仓位 | 价 | 止损 | 置信度 | 理由 |")
        lines.append("|------|------|------|-----|------|--------|------|")
        for c in p1_cards:
            why = (c.why or "").replace("|", "/")[:70]
            lines.append(
                f"| {c.action} | {c.ticker} | {c.size_pct} | {c.price} | {c.stop} | "
                f"{c.confidence} | {why} |"
            )
            if c.conflict:
                lines.append(f"| | | | | | | ⚡{c.conflict[:70]} |")
    lines.append("")

    # 明确不做
    lines.append("## ⛔ 明确不做 / 观望")
    lines.append("")
    skip_notes: list[str] = []
    if status != "OPERATIONAL":
        skip_notes.append("大盘熔断 → 不新开左侧底仓")
    for c in watches:
        skip_notes.append(f"{c.ticker}: WATCH — {c.conflict or c.why[:60]}")
    for c in cards:
        if c.conflict and c.action == "WATCH" and c.ticker not in {x.split(":")[0] for x in skip_notes if ":" in x}:
            pass
    if meta.get("excluded"):
        for t, reason in list(meta["excluded"].items())[:15]:
            if t.startswith("_"):
                continue
            skip_notes.append(f"{t}: 未纳入监控 — {reason}")
    if not skip_notes:
        lines.append("_暂无额外「不做」项（除默认无信号即不开仓）。_")
    else:
        for s in skip_notes[:25]:
            lines.append(f"- {s}")
    lines.append("")

    # 持仓一览：所有当前持仓标的各一行（含 EXIT/ADD 等动作）+ 现金
    lines.append("## 💼 持仓一览（含现金）")
    lines.append("")
    holding_set = set(meta.get("holding_tickers") or [])
    hold_rows = [c for c in cards if c.ticker in holding_set]
    if not hold_rows and holds:
        hold_rows = holds
    hw = portfolio.get("holdings_weight") or {}
    if not hold_rows and te <= 0:
        lines.append("_当前无活跃持仓（或 holdings.csv 为空）。_")
    else:
        lines.append("| 标的 | 动作 | 仓位/幅度 | 占总值 | 参考价 | 止损 | 要点 |")
        lines.append("|------|------|-----------|--------|--------|------|------|")
        for c in hold_rows:
            w = hw.get(c.ticker)
            w_str = f"{w:.1%}" if w is not None else "n/a"
            lines.append(
                f"| {c.ticker} | {c.action} | {c.size_pct} | {w_str} | {c.price} | {c.stop} | "
                f"{(c.why or '')[:40]} |"
            )
        if te > 0:
            lines.append(
                f"| **CASH** | 持有 | 闲置现金 | {cash_pct:.1%} | — | — | 现金余额 ${cash:,.0f} |"
            )
        lines.append("")
    lines.append("")

    # 完整决策表
    lines.append("## 📊 完整决策表（按优先级）")
    lines.append("")
    lines.append(
        "| Priority | Action | Ticker | Size | Price | Stop | Target | Conf | Module | Why |"
    )
    lines.append(
        "|----------|--------|--------|------|-------|------|--------|------|--------|-----|"
    )
    for c in cards:
        if c.action == "HOLD" and c.priority == "P2":
            continue  # 已在持仓一览，完整表只保留非常规 HOLD? 还是全列
        why = (c.why or "").replace("|", "/")[:50]
        lines.append(
            f"| {c.priority} | {c.action} | {c.ticker} | {c.size_pct} | {c.price} | "
            f"{c.stop} | {c.target} | {c.confidence} | {c.module} | {why} |"
        )
    # 再追加 HOLD 简表行以免丢失
    for c in cards:
        if c.action == "HOLD" and c.priority == "P2":
            why = (c.why or "").replace("|", "/")[:50]
            lines.append(
                f"| {c.priority} | {c.action} | {c.ticker} | {c.size_pct} | {c.price} | "
                f"{c.stop} | {c.target} | {c.confidence} | {c.module} | {why} |"
            )
    lines.append("")

    # 数据质量
    lines.append("## 🧪 数据质量")
    lines.append("")
    if not data_quality_issues:
        lines.append("- 观察清单相关文件检查通过（或无缺失项）。")
    else:
        lines.append("> 下列标的数据不完整，相关信号**置信度已降权**：")
        for iss in data_quality_issues[:40]:
            lines.append(f"- {iss}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("### 使用说明")
    lines.append("- **置信度 < 60**：仅作参考，建议人工复核原始雷达报告。")
    lines.append("- **策略与约束**：五模块规则以 `strategy_radar.py` 为准；本文件额外施加组合回撤 30% 上限和单票最多 3 个持有批次的补仓约束。")
    lines.append("- **详情报表**：同一次扫描的 `strategy_radar_*.md`。")
    lines.append("- **机器可读**：同目录 `decision_*.csv` / `decision_state.json`。")
    lines.append("")
    return "\n".join(lines)


def write_csv(cards: list[DecisionCard], path: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "date", "priority", "action", "ticker", "size_pct", "price", "stop",
        "target", "confidence", "urgency_note", "why", "module", "data_quality",
        "conflict", "mode",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for c in cards:
            w.writerow(asdict(c))


def generate_decision_brief(
    ctx: dict[str, Any],
    output_dir: pathlib.Path | str | None = None,
    date_tag: str | None = None,
) -> dict[str, pathlib.Path]:
    """主入口：生成 Markdown + CSV + 更新 state。

    Args:
        ctx: run_radar 返回的结构化上下文
        output_dir: 默认 output/
        date_tag: 文件名时间戳，默认当前 UTC

    Returns:
        {"md": Path, "csv": Path, "state": Path}
    """
    out = pathlib.Path(output_dir) if output_dir else OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)

    if not date_tag:
        date_tag = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M")

    cards = build_cards(ctx)
    portfolio = _portfolio_summary(ctx.get("enriched_holdings") or {})
    prev = load_previous_state()
    changes = diff_cards(prev, cards)

    # 数据质量汇总
    watchlist = ctx.get("watchlist") or []
    dq_issues: list[str] = []
    for t in watchlist:
        q = check_data_quality(t)
        if not q["complete"]:
            dq_issues.append(f"{t}: {q['label']}")

    macro_result = ctx.get("macro_result") or {}
    meta = {
        "system_status": macro_result.get("system_status") or ctx.get("system_status"),
        "spy_regime": macro_result.get("spy_regime"),
        "mode": ctx.get("mode", "LIVE"),
        "generated_at_local": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "excluded": ctx.get("excluded_tickers") or macro_result.get("excluded") or {},
        "holding_tickers": set((ctx.get("active_holdings") or {}).keys()),
        "radar_report": ctx.get("radar_report_path"),
        "date_tag": date_tag,
        "portfolio_risk": ctx.get("portfolio_risk") or {},
    }

    md_text = render_markdown(cards, meta, portfolio, changes, dq_issues)

    md_path = out / f"decision_{date_tag}.md"
    csv_path = out / f"decision_{date_tag}.csv"
    # 也写一份固定名 latest，方便每日打开
    latest_md = out / "decision_latest.md"
    latest_csv = out / "decision_latest.csv"

    md_path.write_text(md_text, encoding="utf-8")
    latest_md.write_text(md_text, encoding="utf-8")
    write_csv(cards, csv_path)
    write_csv(cards, latest_csv)

    # state 里 holding_tickers 需可 JSON 序列化
    meta_for_state = dict(meta)
    meta_for_state["holding_tickers"] = sorted(meta["holding_tickers"])
    meta_for_state["portfolio"] = portfolio
    meta_for_state["changes"] = changes
    save_state(cards, meta_for_state)

    # ---- 信号台账 + 复盘（LIVE 模式） ----
    ledger_info: dict[str, Any] = {}
    try:
        from signal_ledger import process_after_decision

        ledger_info = process_after_decision(cards, mode=str(meta.get("mode") or "LIVE"))
    except Exception as e:
        print(f"[WARN] 信号台账处理失败: {e}")

    result_paths = {
        "md": md_path,
        "csv": csv_path,
        "latest_md": latest_md,
        "latest_csv": latest_csv,
        "state": STATE_FILE,
    }
    if ledger_info.get("ledger"):
        result_paths["ledger"] = pathlib.Path(ledger_info["ledger"])
    if ledger_info.get("review"):
        result_paths["review"] = pathlib.Path(ledger_info["review"])
    if ledger_info:
        result_paths["ledger_appended"] = ledger_info.get("appended", 0)  # type: ignore
        result_paths["ledger_filled"] = ledger_info.get("filled", 0)  # type: ignore
    return result_paths


def main() -> None:
    """独立调试：需要先有雷达上下文时请走 strategy_radar。

    也可：python scripts/decision_brief.py --from-state
    仅重渲染（无新扫描）。
    """
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="决策摘要（通常由 strategy_radar 自动调用）")
    parser.add_argument("--from-state", action="store_true", help="从 decision_state.json 重渲染")
    args = parser.parse_args()

    if args.from_state:
        prev = load_previous_state()
        if not prev:
            print("[ERR] 无 decision_state.json，请先运行 strategy_radar.py")
            sys.exit(1)
        cards = [DecisionCard(**c) for c in prev.get("cards") or []]
        meta = prev.get("meta") or {}
        portfolio = meta.get("portfolio") or {}
        changes = {"new_actions": [], "removed_actions": [], "action_changed": [], "priority_escalated": []}
        md = render_markdown(cards, meta, portfolio, changes, [])
        path = OUTPUT_DIR / "decision_latest.md"
        path.write_text(md, encoding="utf-8")
        print(f"[OK] 已从 state 重渲染 → {path}")
        return

    print("请运行: python scripts/strategy_radar.py --verbose")
    print("决策摘要会在雷达扫描后自动生成。")


if __name__ == "__main__":
    main()
