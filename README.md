# AI_Investment_Lab — 美股投研自动化流水线

## 一句话
基于 Python 的美股投研流水线，整合行情下载、新闻舆情、基本面数据与量化分析，输出结构化 metrics 与人性化研报。

## 快速上手

```bash
# 克隆
git clone https://github.com/dennisgukaidi/AI_Investment_Lab.git
cd AI_Investment_Lab

# 创建并激活虚拟环境（Windows）
python -m venv .venv
.venv\Scripts\activate

# 安装依赖（核心）
pip install ib_insync pandas numpy yfinance textblob

# 可选依赖（按需安装）
pip install fredapi       # 宏观数据收集
pip install pytrends      # 替代数据（Google Trends）

# 初始化数据库
python scripts/init_db.py --init
```

## 🚀 每日一键流程（推荐）

### 方式 A：双击运行（免开 VS Code）

| 脚本 | 做什么 |
|------|--------|
| **`一键更新并扫描.bat`** | 完整更新数据 + 策略扫描 + 决策摘要 + 信号台账（**每日推荐**） |
| **`一键策略扫描.bat`** | 只跑雷达/决策（数据已是新的时） |
| **`一键打开今日决策.bat`** | 直接打开今日 `decision_latest.md` |

运行结束后会自动打开决策摘要；完整日志在 `logs\` 目录。

### 方式 B：命令行

```bash
# 完整流水线：行情 → 新闻 → 基本面 → 宏观 → 分析 → 入库 → 价格回填 → 精算 → CSV导出 → 雷达/决策/台账
python scripts/run_full_pipeline.py
```

| 步骤 | 脚本 | 做什么 |
|------|------|--------|
| 行情 | `portfolio_pipeline.py` | 下载 watchlist 全部标的历史 OHLCV |
| 新闻 | `news_collector.py` | 抓取新闻 + TextBlob 情绪打分 |
| 基本面 | `fundamental_data_collector.py` (批量) | P/E、P/B、P/S、EPS增速、**forwardPE** |
| 宏观 | `macroeconomic_data_collector.py` | 利率、CPI、非农等 FRED 数据 |
| 分析 | `analyze_report.py --all` | 全部标的量化分析（MC/Bootstrap/趋势） |
| 入库 | `import_analysis_to_db.py` | → `ticker_metrics` 表（36 列） |
| 价格回填 | `backfill_close_price.py` | 修复 `Close_Price=0/NULL` 占位行（CSV/JSON/插值三路） |
| 精算 | `strategy_advisor.py` | 回填拥挤度/凯利/相关性 |
| 导出 | `export_to_csv.py` | → `data/ticker_data.csv` |

## 免费数据基础（2027-01 新增）

```bash
# 首次回填：10 年日线（watchlist + SPY/QQQ/RSP/^VIX/^VIX3M）+ FRED 利率/信用利差
python scripts/download_market_history.py --period 10y

# 每日增量（完整流水线已自动执行）
python scripts/download_market_history.py --period 3mo

# SEC EDGAR 历史财务事实（按申报日，周/月更新一次即可）
python scripts/download_sec_fundamentals.py --since 2015-01-01

# 用 SEC 历史财务 + 日线计算真实 PE/PB/PS 及 2/3/5 年分位
python scripts/build_valuation_history.py

# 只读对账手动持仓 CSV，输出 output/holdings_reconciliation.md
python scripts/reconcile_holdings.py
```

新增表：`prices_daily`、`macro_series`、`market_regime_daily`、`sec_fundamentals`、`valuation_daily`、`corporate_actions`、`company_snapshot`、`ingest_runs`、`portfolio_state`。
数据源：Yahoo Finance（yfinance，免费非官方）、FRED graph CSV、SEC EDGAR。
SEC 下载建议设置 `SEC_USER_AGENT` 环境变量（包含联系邮箱）；FRED 无需 API key。

---

## 当前交易与风控规则（2027-01）

- 大盘状态：SPY 与 QQQ 同时站上 200 日线 → `OPERATIONAL`；同时跌破 → `MELTDOWN`；一上一下 → `CAUTION`。非 `OPERATIONAL` 一律禁止左侧新开仓、右侧加仓与防洗飞回补。
- 不因价格下跌自动止损/减仓：趋势转弱时输出 `VALUE_HOLD` 或 `HOLD_WAIT`，持有等待、停止补仓；已盈利的止盈/再平衡路径仍保留。
- 真实估值：左侧建仓和便宜持有使用 `valuation_daily` 的 SEC 真实 PE/PB **3 年分位**（同时保留 2/5 年分位作对照）；旧 `PE_Percentile` 仅代表 90 日价格分位。
- 补仓约束：单票最多 **3 个未平仓买入批次**；组合权益从高水位回撤达到 **30%** 时暂停所有补仓/加仓/回补。高水位保存在 `portfolio_state`，首次 LIVE 运行从当前权益开始记录。

---

## 本地日线图表页面

每次完整流程结束后会同步生成 `output/chart_dashboard.html`：

- 左侧菜单列出全部有数据的持仓与观察标的，点击切换
- 日线蜡烛图 + MA20 / MA60 / MA120
- 买入/卖出箭头标记，标注股数和成交价（成交金额见悬停明细/最近交易）
- 当前持仓的平均成本线（FIFO 剩余批次），并显示持仓盈亏金额和比例
- 鼠标悬停查看当日 OHLC、均线值和当天交易明细
- 时间范围 6个月 / 1年 / 2年 / 3年 / 5年 / 全部

页面数据与图表库都在本地，不依赖网络。`一键更新并扫描.bat`、`一键策略扫描.bat` 和 `一键打开今日决策.bat` 会同时打开决策摘要和图表页面。单独生成：

```bash
python scripts/build_chart_dashboard.py
```

---

### 单独更新基本面数据（PEG 通道专用）

```bash
# 只更新全部标的基本面（forwardPE + EPS增速），不跑完整流水线
python scripts/fundamental_data_collector.py TSLA && python scripts/fundamental_data_collector.py AAPL && ...
# 或用下面的批量方式：
python -c "import sys; sys.path.insert(0,'scripts'); from fundamental_data_collector import collect_fundamental_data, save_fundamental_data; from strategy_radar import _read_watchlist_symbols; [save_fundamental_data(collect_fundamental_data(t), t) for t in _read_watchlist_symbols()]"
```
> 收集完后需运行 `python scripts/import_analysis_to_db.py` 入库。

---

### 策略雷达回测

```bash
# 实时扫描（同时生成决策摘要）
python scripts/strategy_radar.py --verbose

# 历史回测（指定截止日期，强制牛市模式）
python scripts/strategy_radar.py --as-of 2026-03-30 --force-bull

# 指定 ticker + 打印报告
python scripts/strategy_radar.py --tickers TSLA,AAPL --as-of 2026-04-08 --force-bull --print
```

| 参数 | 说明 |
|------|------|
| `--as-of YYYY-MM-DD` | 回测日期节点，仅使用 ≤ 该日期的数据 |
| `--force-bull` | 绕过宏观熔断器（仅限回测） |
| `--tickers A,B,C` | 手动指定标的（默认从 watchlist.csv 读取） |
| `--print` | 控制台打印完整报告 |
| `--verbose` | 打印模块处理日志 |
| `--no-decision-brief` | 跳过决策摘要生成 |

**报告输出：**

| 文件 | 用途 |
|------|------|
| `output/strategy_radar_*.md` | 五模块完整详报（审计/深挖） |
| `output/decision_latest.md` | **每日优先阅读**：30 秒结论、P0/P1 动作、变化视图 |
| `output/decision_latest.csv` | 标准化决策表（Excel 友好） |
| `output/decision_state.json` | 快照，用于与上次扫描做 diff |

决策摘要**不修改**你的五模块策略阈值，只做优先级排序、置信度、组合主题/相关约束提示与数据质量降权。

---

### 历史数据全量回填（schema 变更后）

```bash
# 从 data/analysis/*_metrics.json 重新导入全部历史 → ticker_metrics
python scripts/import_analysis_to_db.py

# 遍历 quantitative 全部记录，精算 UPDATE
python scripts/strategy_advisor.py

# CSV 导出
python scripts/export_to_csv.py
```

## 目录结构

```
AI_Investment_Lab/
├── data/
│   ├── raw/                    # 历史行情 CSV
│   │   └── {TICKER}_180d.csv   # OHLCV + IV + 分析师数据
│   ├── news/                    # 新闻与情绪
│   │   └── {TICKER}_news.json   # 标题/摘要/发布时间/sentiment_polarity
│   ├── fundamentals/            # 基本面估值数据
│   │   └── {TICKER}_fundamentals.json
│   ├── analysis/                # 量化分析结果
│   │   └── {TICKER}_metrics.json  # Bootstrap/IV分位/Monte Carlo/风险矩阵
│   ├── alternative/             # 替代数据（需 pytrends）
│   ├── macroeconomic/           # 宏观数据（需 FRED key）
│   ├── holdings/                # 持仓快照（TWS 同步）
│   └── watchlist.csv            # 观察清单（逗号分隔）
│
├── scripts/
│   ├── portfolio_pipeline.py          # ⭐核心 持仓同步 + 行情下载 + 数据补全
│   ├── news_collector.py              # ⭐核心 新闻抓取 + TextBlob 情绪分析
│   ├── fundamental_data_collector.py  # ⭐核心 基本面数据收集
│   ├── macroeconomic_data_collector.py# ⭐核心 宏观经济数据（内置 FRED key）
│   ├── analyze_report.py              # ⭐核心 量化分析引擎（MC/Bootstrap/技术面）
│   ├── _db_ingest_helper.py           # ⭐核心 数据库入库助手
│   ├── import_analysis_to_db.py       # ⭐核心 批量导入 + 同步写入 ticker_metrics
│   ├── backfill_close_price.py        # 修复 ticker_metrics 中 Close_Price=0/NULL 脏数据
│   ├── strategy_advisor.py            # ⭐核心 精算回填（UPDATE ticker_metrics）
│   ├── export_to_csv.py               # ⭐核心 从 ticker_metrics 表直接导出 CSV（36列）
│   ├── run_full_pipeline.py           # 一键流数据收集
│   ├── strategy_radar.py              # 五模块策略雷达
│   ├── decision_brief.py              # 决策摘要（雷达后自动调用）
│   ├── signal_ledger.py               # 信号台账与事后复盘
│   ├── holdings_ledger.py             # holdings.csv 解析 + FIFO 剩余批次成本
│   ├── download_market_history.py     # 免费长历史行情/FRED/市场状态
│   ├── download_sec_fundamentals.py   # SEC 历史财务事实
│   ├── build_valuation_history.py     # 真实估值历史（PE/PB/PS分位）
│   ├── reconcile_holdings.py          # 持仓账本只读对账
│   └── init_db.py                     # 数据库初始化/清理
│
├── 一键更新并扫描.bat           # 免 VS Code 每日完整运行
├── 一键策略扫描.bat             # 仅扫描/决策
├── 一键打开今日决策.bat         # 打开最新摘要
├── reports/                     # 生成的策略报告/日志
├── output/                      # decision_latest + signal_review
├── data/signal_ledger.csv       # 信号台账（自动维护）
├── logs/                        # 一键脚本运行日志
├── investment_lab.db            # SQLite 数据库
├── rules.md                     # AI 可执行操作手册（触发词→步骤）
└── README.md                    # 本文件
```

## 信号台账与复盘

每次 LIVE 扫描会把 P0/P1 可执行动作记入 `data/signal_ledger.csv`，并尝试回填 5/10/20 日表现。

```bash
python scripts/signal_ledger.py --fill-outcomes --review
```

阅读：`output/signal_review_latest.md`（按动作/模块的胜率与均收益）。

## 数据库（investment_lab.db）

### 基础表（JSON 存储）

| 表名 | 主键 | 存储内容 |
|------|------|---------|
| `quantitative` | `id` (自增) | 量化分析指标 JSON（Monte Carlo、Bootstrap、IV 分位、风险矩阵等） |
| `fundamentals` | `(ticker, date)` | 基本面数据 JSON（P/E、P/B、P/S、财务健康、增长指标） |
| `sentiment` | `(ticker, date)` | 舆情得分（新闻平均极性，-1 ~ 1） |
| `macro` | `date` | 宏观数据 JSON（利率、CPI、非农就业等） |

### 核心分析表（结构化 36 列）

| 表名 | 主键 | 存储内容 |
|------|------|---------|
| `ticker_metrics` | `(Date, Ticker)` | 每日每标的的完整量化分析指标（36 列） |

`ticker_metrics` 表字段（36 列）：

| 分类 | 字段 | 说明 |
|------|------|------|
| 基础 | Date, Ticker, Status, Entry_Ref | 日期/标的/持仓状态/参考成本 |
| 动能 | Close_Price, Trend_State, RSI, ATR_14 | 价格/趋势/RSI/波动率 |
| 估值 | IV_Rank, IV_Status, PE_Percentile, Crowding_Index, Crowding_Label | IV分位/90日价格分位/拥挤度（真实估值见 `valuation_daily`） |
| 精算 | Kelly_Pct, Max_Corr_R2, Breakeven_Days | 凯利仓位/最大相关性/回本天数 |
| 概率 | Win/Risk/Target_Prob × 10d/20d/60d | Bootstrap 三时区概率分布 |
| 风控 | Hard_Stop_Loss, Target_Aggressive, RR_Ratio, RR_Score | 止损位/目标价/RR评分 |
| 宏观 | SPY_State, Alpha_vs_SPY, Corr_vs_SPY | 大盘趋势/超额收益/相关性 |
| 建议 | Action | 综合操作建议 |

### 数据流（三阶段）

```
阶段 A — import_analysis_to_db.py:
  metrics.json → quantitative 表 + ticker_metrics 表 (INSERT OR REPLACE, 36列)

阶段 B — backfill_close_price.py:
  修复 ticker_metrics 中 Close_Price=0/NULL 的占位行
  （优先级：quantitative JSON → data/raw/*_180d.csv → 相邻行插值；幂等）
  说明：阶段 A 缺价时会 INSERT OR IGNORE 占位（Close_Price=0），若不回填会污染
        strategy_radar/decision_brief/export 的价格分位与决策。

阶段 C — strategy_advisor.py:
  quantitative 表 → 精算计算 → ticker_metrics 表 (UPDATE 4 精算列)
```

### 重要说明
- `analyze_report.py --all` 模式**不会自动触发入库**，需手动运行 `import_analysis_to_db.py`
- `import_analysis_to_db.py` 在执行基础表导入的同时，会自动同步写入 `ticker_metrics`
- `backfill_close_price.py` 需在入库后、精算/导出/扫描前运行（`run_full_pipeline.py` 已内置）；`--dry-run` 可先预览不写入
- `strategy_advisor.py` 默认静默模式（仅 UPDATE DB），加 `--verbose` 查看完整报告
- 主数据库 `investment_lab.db` 与 `data/` 全部保留在本地，不进入 Git；代码、规则与文档入库

## 策略报告内容

`strategy_advisor.py` 生成的 Markdown 报告包含：
1. **价格与动能**：当前价、MA20/60/200 趋势、RSI-14
2. **回本概率（10/20/60d）**：Bootstrap 方法+结构止损触达概率
3. **风险对冲位**：1.5×ATR 止损、激进目标价、RR 评分
4. **估值与安全性**：IV 分位、拥挤度（IV Rank + RSI 双指标）
5. **宏观情绪**：SPY 趋势、超额收益、收益相关性
6. **持仓相关性校验**：与已有持仓的 R² 相关系数
7. **止损与凯利仓位**：建议止损位 + 简化凯利公式最大权重

## 故障排查

| 问题 | 检查 |
|------|------|
| TWS 连接失败 | 确保 TWS/IB Gateway 运行，端口 7496 已启用 API |
| `pip install` 失败 | 检查 Python 版本 ≥ 3.8，在 `.venv` 中操作 |
| `yfinance` 数据为空 | 股票代码可能已退市/改名，或超出 yfinance 覆盖范围 |
| `fundamentals` 表无更新 | 需运行 `fundamental_data_collector.py` + `_db_ingest_helper` 批量入库 |
| 报告缺少内容 | 检查 `investment_lab.db` 中 `quantitative` 表是否有最新 metrics |
| 日期不对 | 脚本内可能还在使用旧的日期后缀模式，检查 `strategy_advisor` 的自动日期命名 |

## 注意事项
- 所有脚本执行前需激活虚拟环境：`.venv\Scripts\activate`
- 交易与持仓以 `data/holdings.csv` 为准（手工维护；成本按 FIFO 剩余批次计算），`data/holdings/holdings.json` 仅为 TWS 快照
- 如需实盘交易操作，AI 必须先向用户确认并获得明确许可
- `.gitignore` 已排除所有运行产物（data/ 子目录、reports/、*.db），仅仓库保留代码+配置

## 替代数据 API

`alternative_data_collector.py` 包含 2 个数据源：

| 数据源 | 是否需要 API Key | 获取方式 |
|--------|-----------------|---------|
| **Google Trends** | ❌ 无需 key | `pip install pytrends` 后直接使用，无需注册 |
| **Reddit 情绪** | ✅ 免费注册（占位） | https://www.reddit.com/prefs/apps → 创建应用获取 `client_id` 和 `client_secret`；使用 `pip install praw` 集成 |

> Google Trends 可直接使用；Reddit 部分当前为占位返回 0 分，如需启用需实现 PRAW API 集成。

## 依赖

**核心依赖（必须安装）：**
```
ib_insync pandas numpy yfinance textblob
```

**可选依赖（按需）：**
```
fredapi          # 宏观经济数据收集器（内置 FRED API key，无需额外配置）
pytrends         # 替代数据收集器（Google Trends，无需 API key）
```

## 最后更新
2026-06-05

### v2.1 重构要点
- 新建 `ticker_metrics` 结构化表（36 列），复合主键 `(Date, Ticker)`
- 流水线改为两阶段：阶段 A 入库 → 阶段 B 精算 UPDATE
- `import_analysis_to_db.py` 同步写入 `ticker_metrics`
- `strategy_advisor.py` 静默执行 SQL UPDATE，`--verbose` 查看报告
- `export_to_csv.py` 直接从 `ticker_metrics` 表读取，不再解析 Markdown
