# rules — AI 可执行操作手册

目的：为 AI 助手（Cline）提供一份可直接执行的、步骤化操作手册。任何自动化操作必须严格按本文件中的"触发词 → 步骤"执行，发生异常时按"故障处理"流程上报。

## 前提与约束
- 运行前激活虚拟环境：Windows: `.venv\Scripts\activate`
- Python 版本应为 3.8+
- 交易与持仓以 `data/holdings.csv` 为准（手工维护，按 FIFO 剩余批次计算成本）；`data/holdings/holdings.json` 仅为 TWS 快照，不再作为成本口径
- 数据库核心表：`ticker_metrics`（36 列，复合主键 Date+Ticker），由流水线自动维护

## 核心数据流水线（两阶段架构）

### 阶段 A — 基础数据收集 + 入库（步骤 1-6）
### 阶段 B — 精算回填 + 表格导出 + 策略报告（步骤 7-9）

### 触发词 1: "更新数据"
默认根据 `data/watchlist.csv` 清单中的 TICKER 执行完整更新：

```bash
# 步骤 1 — 下载行情（支持 TWS 优先，自动回退 yfinance）
python scripts/portfolio_pipeline.py
# 输出: data/raw/{TICKER}_180d.csv（含 OHLCV + IV + 分析师数据）

# 步骤 2 — 更新新闻与情绪
python scripts/news_collector.py
# 输出: data/news/{TICKER}_news.json（含 sentiment_polarity）

# 步骤 3 — 更新基本面数据（含 forwardPE，供 PEG 通道使用）
python -c "import sys; sys.path.insert(0,'scripts'); from fundamental_data_collector import collect_fundamental_data, save_fundamental_data; from strategy_radar import _read_watchlist_symbols; [save_fundamental_data(collect_fundamental_data(t), t) for t in _read_watchlist_symbols()]"
# 输出: data/fundamentals/{TICKER}_fundamentals.json
# 说明: 一行批量更新 watchlist 中全部标的

# 步骤 4 — 更新宏观经济数据（内置 FRED API key，直接运行即可）
python scripts/macroeconomic_data_collector.py
# 输出: data/macroeconomic/macro_data.json
python scripts/alternative_data_collector.py  
# 输出: Google Trends data/alternative/{TICKER}_alternative.json

# 步骤 5 — 量化分析计算
python scripts/analyze_report.py --all
# 输出: data/analysis/{TICKER}_metrics.json
# 说明: --all 模式下不自动入库，需执行步骤 6

# 步骤 6 — 批量导入数据库 + 同步写入 ticker_metrics 表（36 列）
python scripts/import_analysis_to_db.py
# 写入: quantitative, fundamentals, sentiment, macro 四张基础表
#       ticker_metrics 表（从 quantitative 二次计算，INSERT OR REPLACE）

# 步骤 7 — 精算回填（UPDATE ticker_metrics 表的精算字段）
python scripts/strategy_advisor.py
# 默认遍历 watchlist 全部 ticker，静默写入 DB（不打印报告）
# 精算字段: Crowding_Label, Kelly_Pct, Max_Corr_R2, Breakeven_Days
# 可选参数: --ticker <TICKER> 单只模式
#          --verbose 打印完整报告文本
#          --output reports 同时保存 Markdown 报告
#          --no-db-write 跳过 DB 写入

# 步骤 8 — 导出 CSV 表格（直接从 ticker_metrics 表读取）
python scripts/export_to_csv.py
# 输出: data/ticker_data.csv（36 列，排序: Ticker ASC → Date DESC）

# 步骤 9 — 策略扫描雷达（五模块量化监控 + 决策摘要）
python scripts/strategy_radar.py --verbose
# 输出:
#   output/strategy_radar_YYYYMMDD_HHMM.md   — 完整五模块详报（审计用）
#   output/decision_YYYYMMDD_HHMM.md         — 今日决策摘要（优先阅读）
#   output/decision_latest.md / .csv         — 固定文件名，方便每日打开
#   output/decision_state.json               — 快照，供次日「变化视图」diff
# 说明: 依赖 ticker_metrics 表数据，须在前 8 步全部成功后执行
# 模块: 大盘状态 / 左侧信号 / 持仓追踪 / 防洗飞 / 出场信号
# 决策摘要: 不改策略阈值，只做排序、置信度、组合约束提示与变化 diff
# 可选: --no-decision-brief 跳过决策摘要
```

### 回填历史数据

当需要全量刷新数据库时（例如 schema 变更后），直接重跑步骤 6-9：

```bash
# 从 data/analysis/*_metrics.json 重新导入全部历史
python scripts/import_analysis_to_db.py

# 遍历 quantitative 表全部记录，精算 UPDATE
python scripts/strategy_advisor.py

# 导出 CSV
python scripts/export_to_csv.py

# 策略扫描
python scripts/strategy_radar.py --verbose
```

### 免费数据基础（行情/宏观/SEC/账本对账）

```bash
# 首次或季度回填：watchlist + 基准 10 年日线、FRED 利率/信用利差，并重建市场状态表
python scripts/download_market_history.py --period 10y

# 每日增量（run_full_pipeline.py 已自动调用）：只更新最近 3 个月
python scripts/download_market_history.py --period 3mo

# SEC EDGAR 历史财务（周/月更新一次即可）
# 可用环境变量 SEC_USER_AGENT="你的名字 邮箱" 覆盖默认请求头
python scripts/download_sec_fundamentals.py --since 2015-01-01

# 用 SEC 历史财务 + 日线构建真实估值历史（PE/PB/PS 及滚动2/3/5年分位）
python scripts/build_valuation_history.py

# 手动 holdings.csv 只读对账：输出 output/holdings_reconciliation.md
python scripts/reconcile_holdings.py
```

新增数据表：`prices_daily`（含 SPY/QQQ/RSP/^VIX/^VIX3M 与 watchlist 长历史）、
`macro_series`（FRED）、`market_regime_daily`（由价格+宏观派生）、
`sec_fundamentals`（SEC XBRL 事实，含 filed 日期）、`ingest_runs`（采集日志）。
`valuation_daily`（真实估值历史，按 filing 日期 point-in-time，含 2/3/5 年分位）、
`corporate_actions`（拆股调整）、`company_snapshot`（新上市/缺 SEC 股本时的 yfinance 当前快照兜底，来源已在估值表中标记）。

### 当前风控口径

- 大盘：SPY 和 QQQ 同时站上 MA200 才 `OPERATIONAL`；非 OPERATIONAL 禁止新开/加仓/回补。
- 持仓：趋势 `bear_core` 时不再自动割肉，输出 `VALUE_HOLD`（真实估值 3 年分位低位）或 `HOLD_WAIT`（其余），持有等待并停止补仓。
- 补仓：单票最多 3 个未平仓买入批次；组合从高水位回撤达到 30% 时停止全部补仓/加仓/回补。
- 高水位存于 `portfolio_state`，首次 LIVE 扫描以当前权益初始化。

### 本地图表页面

```bash
# 完整流程会自动生成；也可单独刷新
python scripts/build_chart_dashboard.py

# 输出: output/chart_dashboard.html
# 数据: 本地 prices_daily + holdings.csv；图表库: web/vendor/lightweight-charts
```

一键更新/一键策略扫描/一键打开今日决策脚本会在报告后同时打开 `decision_latest.md` 与
`chart_dashboard.html`。图表显示全部持仓+观察标的、日K、MA20/60/120、买卖点与成交价、FIFO 平均成本线和持仓盈亏金额/比例。
所有采集均可用 `--skip-prices` / `--skip-macro` / `--skip-regime` 等参数拆分执行。

### 触发词 2: "策略回测 YYYY-MM-DD"

```bash
# 历史回测（强制牛市模式，绕过宏观熔断）
python scripts/strategy_radar.py --as-of YYYY-MM-DD --force-bull

# 选项
#   --tickers TSLA,AAPL    指定标的（默认 watchlist.csv 全量）
#   --force-bull           绕过宏观熔断器（仅限回测）
#   --print                控制台打印完整报告
#   --verbose              打印模块处理日志
#   报告输出到 output/strategy_radar_asof_YYYYMMDD_bull.md
```

### 触发词 3: "策略扫描"（实时）

```bash
# 实时五模块策略扫描 + 决策摘要
python scripts/strategy_radar.py --verbose
# 优先阅读: output/decision_latest.md
```

### 触发词 4: "决策摘要" / "今日决策"

```bash
# 通常已随策略扫描自动生成；仅重渲染上次快照：
python scripts/decision_brief.py --from-state
# 阅读: output/decision_latest.md 与 decision_latest.csv
```

### 触发词 5: "信号复盘" / "台账"

```bash
python scripts/signal_ledger.py --fill-outcomes --review
# 台账: data/signal_ledger.csv
# 复盘: output/signal_review_latest.md
```

### 日常一键运行（免 VS Code）

| 文件 | 用途 |
|------|------|
| `一键更新并扫描.bat` | 完整流水线 + 决策摘要 + 台账（每日推荐） |
| `一键策略扫描.bat` | 仅雷达/决策（数据已新时） |
| `一键打开今日决策.bat` | 只打开最新摘要/CSV/复盘 |

双击即可；日志在 `logs\`。

---

注意：为防止分析/入库/生成报告使用不完整数据，**步骤 5-7 必须在步骤 1-4（行情、新闻、基本面、宏观/替代）全部成功并生成相应数据文件后执行**。
推荐使用仓库中新添加的调度脚本 `scripts/run_full_pipeline.py` 来自动化此检查与执行：
```bash
# 在项目根目录运行（会按 `data/watchlist.csv` 遍历并校验各类数据文件）：
python scripts/run_full_pipeline.py
```
