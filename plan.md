# 美股多周期波段 + 历史相似 K 线 + 多流派 Agent 交易系统实施计划

## Goal Description

在当前工作区 `ai-hedge` 中构建一套面向**美股多周期波段趋势交易（持仓数天至数周）**的本地/自托管量化与 AI 决策系统。本方案在 [vorplan.txt](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/vorplan.txt) 基础上，针对金融量化严谨性与工程落地性做了四项关键增强：

1. **策略级样本外回测 + 相似 K 线匹配防过拟合**：除检索当前近 $W$ 日（默认 20 日）的 Top-K 历史相似 K 线形态外，增加**策略级历史滚动回测（Walk-Forward）**，计入滑点与手续费，严格切分时间窗口杜绝未来函数，并结合技术指标共振筛选真正具备统计优势的标的。
2. **借鉴 `virattt/ai-hedge-fund` 的并发多流派 Agent 编排**：采用「状态图 Fan-out 独立分析师并发运行 → 确定性 Risk Manager & Portfolio Aggregator 汇总」结构，为每只候选股并发运行 **4 个完全隔离上下文的投资流派 Agent**，强制输出标准 JSON（`-5` 到 `+5` 分、立场、置信度与证伪风险），所有数值指标由 Python 确定性计算后作为事实输入，严禁 LLM 幻觉算分或互相带节奏。
3. **小时及小时以下（`15m` / `30m` / `1H`）择时入场与趋势追踪出场**：支持在日线趋势与相似 K 线共振的前提下，切入小时或小时以下周期寻找回调企稳/突破放量买点，配合基于日线 ATR 的固定风险仓位管理、初始止损、Chandelier/ATR 追踪止盈与账户回撤熔断。
4. **Web 端动态调整选股条件与全链路可视化**：提供 React + Vite 控制台，支持在网页上直接调整股票池、相似 K 线门槛、技术指标过滤条件、4 个 Agent 权重、入场周期与风控参数，实时触发回测/扫描，并在 `Semi-Auto`（人工确认下单）与 `Auto` 模式间安全切换。

---

## User Review Required

> [!IMPORTANT]
> **零门槛运行与双模式数据源/交易兜底**
> 为确保您在未配置实盘 Key 前也能立即运行全链路，本方案设计了自动降级机制：
> - **行情与基本面数据源**：优先使用 Alpaca Market Data（若已配置 Key），未配置时自动降级至 `yfinance` + 本地 Parquet 缓存（单元测试使用确定性合成数据集，完全离线可跑）。
> - **LLM 推理引擎**：通过统一适配器支持 OpenAI 兼容接口（如 OpenAI / DeepSeek / OpenRouter）及本地 Ollama；若未配置 Key 或调用超时，内置**确定性规则打分兜底器（Rule-based Fallback）**，确保整批流水线不中断。
> - **交易执行器**：默认强制 `paper=True`（Alpaca Paper Trading），未配置 Alpaca Key 时自动启用本地 `LocalPaperBroker`（基于 SQLite 模拟撮合与净值追踪），实盘模式需显式开启双重确认开关。

> [!WARNING]
> **Windows + Python 3.13 依赖兼容性选型**
> 当前环境为 Windows + Python 3.13.17。为避免 `TA-Lib`、`numba`（`stumpy` 依赖）在 Python 3.13 上编译失败，核心技术指标与相似 K 线匹配引擎将采用纯 `numpy` / `scipy` / `pandas` 向量化实现（Z-Score 标准化欧氏距离 + Sakoe-Chiba 带限 DTW），安装零 C++ 编译依赖且单次 20 只标的扫描耗时可控在数秒内。

---

## Open Questions

> [!NOTE]
> 以下 3 个默认配置已写入计划中，如您有不同偏好，可在批准计划时一并告知：
> 1. **相似 K 线检索范围**：默认采用「**同标的自身历史 + 跨标的池可选开关**」（默认先查同标的近 5 年历史以保留个股股性，可在 Web 端开启跨股票池检索以扩大样本量）。
> 2. **默认入场周期（小时以下）**：默认设为 **`15m`**（同时支持在 Web 端切换为 `30m` 或 `1H`），用于捕捉日线趋势确立后的低风险回踩/突破买点。
> 3. **LLM 服务提供商**：默认通过 `.env` 配置 OpenAI 兼容 API（如 DeepSeek / OpenAI）或本地 Ollama，您计划优先接入哪一种？（不影响架构与代码实现，仅用于 `.env.example` 默认模板）。

---

## Architecture Overview

```mermaid
flowchart TD
    UI["Web 控制台 (React + Vite + TS)<br/>选股条件动态配置 / K线对比 / Agent雷达 / 审批与熔断"]
    API["FastAPI REST API + APScheduler (America/New_York)"]
    CFG[("strategy_config.yaml + SQLite<br/>动态配置 / 回测记录 / 订单日志")]

    UI <--> API
    API <--> CFG

    subgraph Pipeline["核心量化与多 Agent 决策流水线"]
        D["1. DataLoader<br/>日线 + 15m/30m/1H + 基本面 + 新闻/财报<br/>(Parquet 缓存)"]
        IND["2. IndicatorEngine (确定性计算)<br/>EMA20/50/200, RSI, MACD, ADX, ATR, 量比, RS"]
        PAT["3. PatternMatcher + Walk-Forward 回测<br/>Z-Score 向量化检索 + DTW + 5/10/15日胜率/最大回撤"]

        subgraph Council["4. AgentCouncil (借鉴 virattt/ai-hedge-fund 并发编排)"]
            A1["趋势动量 Agent<br/>(-5 ~ +5 JSON)"]
            A2["价值基本面 Agent<br/>(-5 ~ +5 JSON)"]
            A3["事件催化 Agent<br/>(-5 ~ +5 JSON)"]
            A4["风控逆向 Agent<br/>(-5 ~ +5 + Veto)"]
        end

        AGG["5. DeterministicAggregator<br/>加权总分 + 共识度 + 风控一票否决"]
        TIM["6. IntradayTimingEngine (15m/30m/1H)<br/>回踩企稳 / 突破放量 + ATR仓位与止损"]
        BRK["7. BrokerExecutor (Alpaca Paper / LocalMock)<br/>启动对账 + 限价单 + 追踪止盈 + 回撤熔断"]
    end

    API --> D --> IND --> PAT
    PAT --> A1 & A2 & A3 & A4
    A1 & A2 & A3 & A4 --> AGG --> TIM --> BRK
```

---

## Proposed Changes

项目采用严格前后端分离，根目录结构如下：

```text
ai-hedge/
├── .env.example
├── .gitignore
├── config/
│   └── strategy_config.yaml        # 默认策略与选股条件配置（支持 Web 端覆盖保存）
├── backend/
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py                 # FastAPI 入口 + CORS + APScheduler 定时调度
│   │   ├── schemas/                # 前后端共享 Pydantic 数据契约
│   │   ├── core/                   # 确定性量化引擎 + 并发 Agent 编排 + 交易执行
│   │   ├── storage/                # SQLite ORM / 仓储层 + Parquet 缓存管理
│   │   └── api/                    # 模块化 REST 路由
│   └── tests/                      # 单元测试（防未来函数、回测统计、Agent容错、风控熔断）
└── frontend/
    ├── package.json
    ├── vite.config.ts
    └── src/
        ├── services/api.ts         # 强类型 API 客户端
        ├── components/             # 通用图表（相似K线叠加图、Agent雷达图、净值曲线）
        └── pages/                  # 5 大核心业务页面
```

---

### 1. Project Scaffolding, Config & Shared Contracts

先锁定配置契约与数据模型，确保后端引擎与前端页面无缝对齐。

#### [NEW] [strategy_config.yaml](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/config/strategy_config.yaml)
定义所有可在 Web 端动态调整的选股与风控参数：
```yaml
universe:
  stocks:
    ["AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AMD", "AVGO", "NFLX", "TSLA", "JPM", "LLY", "COST", "XOM", "UNH"]
  etfs:
    ["SPY", "QQQ", "IWM", "SMH", "XLK", "XLF", "XLE", "XLV", "GLD", "TLT"]
  benchmark: "SPY"

liquidity_filters:
  min_market_cap_usd: 5000000000     # 个股最低市值：50 亿美元（ETF 自动豁免）
  min_avg_dollar_volume_usd: 50000000 # 20日日均成交额 >= 5,000 万美元（个股与 ETF 均适用）
  min_avg_daily_volume: 1000000      # 20日日均成交量 >= 100 万股
  min_price_usd: 10.0                # 最低股价 >= $10（排除低价高滑点标的）
  include_etfs: true                 # 是否纳入高流动性 ETF 池参与扫描与交易

pattern_matching:
  window_days: 20              # 相似形态对比窗口 W
  top_k: 15                    # 检索最相似历史片段数
  min_separation_days: 15      # 相邻历史片段最小间隔（避免重叠样本刷高胜率）
  cross_symbol_search: false   # 是否跨股票池检索
  use_dtw_rerank: true         # 先欧氏距离粗筛，再用带限 DTW 精排
  horizons: [5, 10, 15]        # 统计未来 5/10/15 交易日表现
  primary_horizon: 10
  min_win_rate: 0.55           # 最低历史胜率门槛
  min_expected_return: 0.015   # 最低期望收益 (+1.5%)
  max_avg_drawdown: -0.06      # 允许的最大平均回撤 (-6%)
  slippage_bps: 5              # 回测单边滑点 (5 bps)
  commission_bps: 1            # 回测单边手续费 (1 bps)

indicator_filters:
  require_above_ema50: true
  ema_fast: 20
  ema_slow: 50
  rsi_min: 35.0
  rsi_max: 72.0
  min_adx: 15.0
  min_volume_ratio: 0.8

agent_council:
  weights:
    trend_momentum: 0.30
    value_fundamental: 0.25
    event_catalyst: 0.25
    risk_contrarian: 0.20
  min_composite_score: 1.5     # -5 到 +5 加权总分入围门槛
  min_bullish_agents: 2        # 至少 2 个流派看多
  risk_veto_threshold: -3.5    # 风控 Agent <= -3.5 或 veto=true 时一票否决
  earnings_blackout_days: 3    # 财报前 N 天触发风控警示/禁止开新仓

intraday_timing:
  timeframe: "15m"                   # 可选: "15m", "30m", "1H"
  entry_modes: ["pullback_ema", "breakout_vwap"]
  atr_period: 14
  initial_stop_mode: "hybrid_structure_atr"  # 结构低点 + 日线 ATR 混合止损
  min_stop_atr_mult: 1.0             # 初始止损下限（防止被日内毛刺扫损）
  max_stop_atr_mult: 2.5             # 初始止损上限（控制单笔风控距离）
  breakeven_trigger_r: 1.0           # 浮盈达 +1.0R 自动上移止损至保本线
  scale_out_trigger_r: 2.0           # 浮盈达 +2.0R 触发分批止盈
  scale_out_fraction: 0.50           # 分批止盈比例（50% 锁定利润）
  trailing_stop_atr_mult: 2.5        # 剩余半仓采用 Chandelier (2.5×ATR) 追踪止盈
  dead_money_days: 10                # 持仓满 10 交易日若未达 +0.5R 触发时间止损
  dead_money_min_r: 0.5
  max_hold_days: 30                  # 趋势盈利单最长持仓上限（25~30 交易日可调）
  earnings_exit_days_before: 1       # 距财报 <= 1 交易日触发避险（<+2R全平，>=+2R减至半仓并收紧止损）
  earnings_protect_min_r: 2.0

risk_execution:
  execution_mode: "semi_auto"        # "semi_auto" (Web审批) | "auto"
  broker_mode: "paper"               # "paper" (Alpaca Paper / LocalMock) | "live"
  stop_order_type: "stop_market"     # Broker 端 Stop-Market 止损，确保跳空必成交
  risk_per_trade_pct: 0.01           # 单笔最大风险占净值 1%
  max_position_pct: 0.15             # 单股最大仓位 15%
  max_open_positions: 6
  daily_loss_circuit_breaker: -0.03       # 1级熔断：单日 -3% 冻结新开仓并通知
  portfolio_drawdown_breaker: -0.10       # 2级熔断：总回撤 -10% 冻结新开仓 + 收紧全部持仓止损至 1.5×ATR
  drawdown_tighten_atr_mult: 1.5

dynamic_rules:
  pyramiding:
    enabled: true
    min_unrealized_r: 1.0            # 仅在底仓浮盈 >= +1.0R 时允许金字塔加仓
    max_adds_per_position: 1         # 单只标的最多加仓 1 次
    max_add_fraction_of_base: 0.50   # 单次加仓幅度 <= 底仓 50%（且总仓位 <= 15%）
    min_add_probability: 0.60        # 触发加仓建议的最低概率门槛
    min_historical_samples: 10       # 历史回踩样本不足时降级为观察，不盲目加仓
  rules:
    - id: "ma20_ma60_bullish_hold"
      name: "MA20/MA60 多头排列继续持股"
      enabled: true
      stage: "position_management"
      conditions:
        - { left: "ma20", op: ">", right: "ma60" }
        - { left: "close", op: ">", right: "ma20" }
      action: "extend_hold"          # 豁免 30 天时间止损上限（但绝不豁免硬止损/吊灯止损/熔断）
    - id: "pullback_ma20_decision"
      name: "多头回踩 20 日线：加仓 vs 止盈概率评估"
      enabled: true
      stage: "position_management"
      conditions:
        - { left: "ma20", op: ">", right: "ma60" }
        - { left: "dist_to_ma20_pct", op: "between", right: [-0.015, 0.015] }
      action: "evaluate_pullback_probability"
```

#### [NEW] [models.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/schemas/models.py)
核心 Pydantic v2 数据模型：
- `StrategyConfigModel`：与 `strategy_config.yaml` 一一对应，供 Web 端 `GET/PUT /api/config` 校验与热更新。
- `PatternMatchResult`：包含当前标准化曲线、Top-K 历史匹配片段（起止日期、相似度得分、标准化曲线、未来 5/10/15 日收益路径与回撤）、汇总胜率/期望收益/盈亏比。
- `WalkForwardBacktestResult`：策略级历史样本外回测净值曲线、年化收益、夏普比率、最大回撤、总交易次数与逐笔交易清单。
- `AgentVerdict`（强制 JSON 契约）：
  ```python
  class AgentVerdict(BaseModel):
      agent_name: Literal["trend_momentum", "value_fundamental", "event_catalyst", "risk_contrarian"]
      score: float = Field(..., ge=-5.0, le=5.0)
      stance: Literal["bullish", "neutral", "bearish"]
      confidence: int = Field(..., ge=0, le=100)
      reasoning: str
      key_signals: list[str]
      key_risks: list[str]
      veto: bool = False
      fallback_used: bool = False
  ```
- `CouncilDecision`：4 个 `AgentVerdict` 列表 + Python 确定性计算的 `composite_score`、`consensus_label`、`approved`、`veto_reason`。
- `IntradaySignal` & `OrderRecord`：小时以下周期入场信号（信号类型、建议限价、ATR 初始止损、追踪止盈步长、建议股数）与审批/成交状态。

---

### 2. Backend Core Engines（后端核心量化与 AI 引擎）

#### [NEW] [data_loader.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/data_loader.py)
- 封装美股日线（近 5 年）与小时/小时以下（`15m`/`30m`/`1H`）K 线拉取，自动落盘至 `backend/data_cache/*.parquet` 避免重复请求。
- 拉取资产元数据（区分 `asset_type: stock | etf`）、基本面快照（市值 `market_cap`、PE、Forward PE、PB、PS、营收增速、ROE、下次财报日期；ETF 抓取资产规模 AUM、费率与类别）以及最新新闻事件（优先 Alpaca News API，降级 `yfinance.Ticker.news`）。
- **前置标的池准入过滤（Universe Screener）**：在进入指标与相似 K 线计算前，由确定性代码强制执行：
  - 个股必须满足 `market_cap >= 50 亿美元`（`min_market_cap_usd`）；ETF 自动豁免市值校验。
  - 个股与 ETF 均须满足高流动性门槛：`20日日均成交额 >= $50M`、`20日日均成交量 >= 100万股`、`收盘价 >= $10`（所有阈值均可在 Web 端动态调整），不达标标的直接淘汰并记录淘汰原因，保障小时以下周期入场滑点可控。

#### [NEW] [indicators.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/indicators.py)
- 纯 `pandas` / `numpy` 确定性计算：EMA(20/50/200)、RSI(14)、MACD(12,26,9)、ADX(14)、ATR(14)、20日量比、OBV 趋势、相对基准（SPY）20日超额收益 RS。
- 输出结构化 `TechnicalSnapshot` 并执行 `indicator_filters` 硬过滤（确保所有数值 100% 确定性计算）。

#### [NEW] [pattern_matcher.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/pattern_matcher.py)
- **特征提取**：提取近 $W$ 日的收盘价对数收益率累积曲线（Z-Score 标准化）+ 成交量相对均值序列。
- **两阶段高速检索**：
  1. 向量化滑动窗口计算欧氏距离，严格截断在 `t_current - max_horizon` 之前（**绝对杜绝未来函数**），并执行 `min_separation_days` 非极大值抑制（NMS）防止同一波行情被重复计入 Top-K。
  2. 对粗筛 Top-3K 候选使用 Sakoe-Chiba 带限 DTW（动态时间规整）精排，容忍形态在时间轴上的轻微拉伸/压缩。
- **统计与策略级样本外回测（Walk-Forward Backtester）**：
  - 单股形态统计：计算 Top-K 历史同型在未来 5/10/15 日的胜率、扣除滑点与手续费后的期望收益、盈亏比、平均最大回撤。
  - 策略级滚动回测：在历史时间轴上逐周/逐日滚动运行「指标过滤 + 相似 K 线筛选 + ATR 止损/持仓退出」规则，输出真实的历史策略净值曲线、夏普比率与最大回撤，回答“这套策略在历史上表现到底好不好”。

#### [NEW] [agent_council.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/agent_council.py)
- **借鉴 `virattt/ai-hedge-fund` 编排结构**：
  - 定义 `TickerAnalysisState`（包含行情、确定性指标快照、相似 K 线统计、基本面数据、新闻与财报事件）。
  - 使用 `asyncio.gather` 实现 **Fan-out 并发执行 4 个独立 Agent**：
    1. `trend_momentum`：仅注入价格结构、技术指标与相似 K 线回测统计。
    2. `value_fundamental`：个股注入估值倍数、成长性与盈利质量数据；**若标的为 ETF，自动切换为 ETF 评估视角**（AUM 规模、流动性、费率、板块相对估值与宏观景气度），避免因 ETF 无传统财报/PE 导致误判。
    3. `event_catalyst`：仅注入近 14 日新闻标题/摘要与财报日历（ETF 自动豁免财报静默期限制，侧重宏观/行业催化事件）。
    4. `risk_contrarian`：注入波动率/ATR、回撤统计、临近财报窗口与拥挤度，专门寻找“做多失败的理由”并拥有 `veto` 权限。
  - **强约束与容错**：调用 LLM 时强制 `response_format={"type": "json_object"}` 并用 Pydantic `AgentVerdict` 校验；单次失败自动重试 1 次，仍失败或未配置 LLM Key 时无缝切换至确定性规则打分器（标记 `fallback_used=True`），绝不阻塞整批任务。
  - **确定性汇总节点（Portfolio Aggregator）**：
    $$\text{CompositeScore} = \sum_{i=1}^{4} w_i \cdot \text{score}_i$$
    当且仅当 `CompositeScore >= min_composite_score`、看多 Agent 数达标且风控 Agent 未触发 `veto` 时，标的进入小时级入场观察池。

#### [NEW] [intraday_timing.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/intraday_timing.py)
- 拉取入围观察池标的的 `15m` / `30m` / `1H` K 线，计算盘中 VWAP、EMA9/EMA21、局部高低点与量能：
  - **买点 A（回踩企稳）**：日线多头趋势下，小时以下 K 线回踩 EMA21/VWAP 缩量不破并收出阳线反包。
  - **买点 B（放量突破）**：突破近 12 根小时以下 K 线箱体上沿且成交量 > 1.5 倍均量，同时位于 VWAP 上方。
- **确定性 3 阶段止盈止损与仓位管理状态机（Position Lifecycle）**：
  - **Stage 0（入场与初始止损 1R）**：
    - 混合结构 + 日线 ATR 止损：取近期小时级回踩结构低点下方缓冲位，并将其距离严格钳位在 `[1.0×daily_atr, 2.5×daily_atr]` 之间，定义每股风险 $1R = \text{entry\_price} - \text{initial\_stop}$。
    - 固定风险仓位：`shares = min(floor(equity * risk_per_trade_pct / 1R), floor(equity * max_position_pct / entry_price))`。
  - **Stage 1（`+1.0R` 提前保本保护）**：
    - 当标的浮盈达到 `+1.0R` 时，自动将 Broker 端止损单上移至入场成本价（Breakeven），锁定零本金亏损风险。
  - **Stage 2（`+2.0R` 分批止盈 + Chandelier 趋势追踪）**：
    - 浮盈达到 `+2.0R` 时自动平仓 **50%** 锁定波段收益；
    - 剩余 **50%** 仓位采用吊灯止损 `Chandelier Stop = max(current_stop, highest_high_since_entry - 2.5 * daily_atr)`，只上移不下移，吃足数周主升浪。
  - **智能时间止损与财报前分级避险**：
    - **死钱时间止损**：持仓满 10 个交易日仍未达到 `+0.5R` 时自动平仓释放资金；已达 `+1.0R` 以上的趋势盈利单放宽至最长 30 个交易日。
    - **财报前分级避险（仅个股，ETF 豁免）**：若距下次财报发布 ≤ 1 个交易日，浮盈 `< +2.0R` 则收盘前自动全平避险；浮盈 `≥ +2.0R` 则确保仓位已减至半仓以内并收紧追踪止损保护利润。

#### [NEW] [rule_engine.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/rule_engine.py) & `backend/app/strategies/`
- **双轨动态策略扩展引擎**：
  1. **Web 声明式规则引擎（Declarative Rule Builder）**：解析 `dynamic_rules.rules` 中的 JSON/YAML 条件-动作卡片（支持 `ma20/ma60/ema20/ema50/rsi/adx/dist_to_ma20_pct/volume_ratio` 等全部确定性指标原语及 `>`, `<`, `>=`, `<=`, `between`, `cross_above`, `cross_below` 运算符），Web 端新增/修改/启停规则后无需重启服务，立即生效于日常扫描、持仓管理与 Walk-Forward 历史回测。
  2. **Python 策略插件热加载目录（`backend/app/strategies/`）**：定义抽象基类 `BaseStrategyPlugin`，启动时自动扫描并注册自定义 `.py` 策略插件，供未来扩展任意复杂逻辑。
- **确定性回踩概率评估引擎（Pullback Probability Analyzer）**：
  - 当持仓触发 `pullback_ma20_decision`（`MA20 > MA60` 且回踩至 20 日线 `±1.5%` 区间）时，在严格截止于当前时刻的历史数据中检索所有独立回踩事件（NMS 去重，杜绝未来函数），确定性统计未来 5/10 交易日：
    - 创出阶段新高（支持加仓）的历史条件概率 $P_{\text{add,base}}$ 与样本数 $N$；
    - 有效跌破 MA20 或触及止损（支持止盈）的历史条件概率 $P_{\text{tp,base}}$；
    - 计算 95% Wilson 置信区间，防止小样本假象。
  - 再结合当日量能（缩量企稳加分 / 放量长阴扣分）与 4 流派 Agent 综合分，执行**有界确定性修正（最大偏移 `±10%`）**，输出结构化的「加仓概率 vs 止盈概率」及金字塔加仓建议股数。
- **硬风控绝对优先仲裁器**：
  - `extend_hold` 可豁免 30 天最长持仓时间上限，但**永远不得覆盖**硬止损、吊灯止损、财报前避险与账户级熔断。
  - 金字塔加仓严格受限于：底仓浮盈 `≥ +1.0R`、最多加仓 1 次、单次加仓 `≤` 底仓 50%、合并后单股总仓位 `≤ 15%` 净值，且新仓统一纳入保本/追踪止损管理。

#### [NEW] [alpaca_broker.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/alpaca_broker.py)
- 抽象 `BaseBroker`，提供 `AlpacaBroker`（`alpaca-py`，默认 `paper=True`）与 `LocalPaperBroker`（无 Key 时的本地模拟盘）。
- 内置安全与分级熔断机制：
  - 启动对账（查现有持仓与挂单，防重复下单）。
  - 个股止损统一使用 Broker 端 **`Stop-Market`** 止损单，确保隔夜或盘中跳空时必然成交、杜绝失控亏损；每次上移保本/追踪止损时原子替换原止损单。
  - **分级回撤熔断**：
    - **一级熔断（单日回撤 ≤ -3%）**：自动冻结所有新开仓请求并发送告警，现有持仓保持原止损逻辑运行。
    - **二级熔断（组合回撤 ≤ -10%）**：冻结新开仓，并自动将所有现有持仓的止损收紧至 `1.5×ATR`（不恐慌性市价全清，同时在 Web 控制台保留手动“一键紧急全平”按钮）。

---

### 3. Backend Storage, REST API & Scheduler

#### [NEW] [database.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/storage/database.py)
- SQLite 持久化层，存储：运行批次记录（`scan_runs`）、相似 K 线与回测结果、4 流派 Agent 打分报告、小时级入场信号队列（含 `pending_approval` / `approved` / `rejected` / `executed` 状态）、模拟/实盘订单与每日净值快照、当前生效的策略配置版本。

#### [NEW] [main.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/main.py) & `backend/app/api/*.py`
提供完整 REST API 与 `America/New_York` 定时任务：
- `GET /api/config` & `PUT /api/config`：读取与动态更新选股条件/Agent 权重/入场周期/风控参数及 `dynamic_rules` 声明式规则列表（立即校验并持久化到 YAML + SQLite）。
- `GET /api/rules/plugins` & `POST /api/rules/evaluate-pullback/{symbol}`：查看已加载的 Python 策略插件，以及实时查询单只持仓股在当前或回踩 20 日线时的「加仓 vs 止盈」确定性概率报告与样本分布。
- `POST /api/runs/scan`：手动触发一轮完整扫描（相似 K 线 → 指标过滤 → 4 Agent 并发打分 → 15m/30m/1H 买点检测）。
- `POST /api/runs/backtest`：基于当前 Web 端选股条件运行**策略级历史样本外回测**并返回净值曲线与绩效指标。
- `GET /api/similarity/{symbol}`：获取单股相似 K 线叠加数据与未来 5/10/15 日收益分布。
- `GET /api/agents/{run_id}`：获取 4 流派 Agent 独立打分明细、新闻事件与风控裁决。
- `GET /api/execution/watchlist` & `POST /api/execution/approve/{signal_id}`：查看观察队列并在 `Semi-Auto` 模式下人工审批下单。
- `POST /api/risk/circuit-breaker`：手动一键开启/解除交易熔断。

---

### 4. Frontend Web Visual Console（前端可视化与动态选股配置）

使用 Vite + React + TypeScript + Tailwind CSS + Recharts（或 Lightweight Charts）构建现代金融暗色系控制台：

#### [NEW] [OverviewPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/OverviewPage.tsx)
- 账户净值、当日盈亏、组合最大回撤、当前熔断状态与**一键熔断开关**。
- 当日选股漏斗统计（股票池总数 → 指标与相似 K 线初筛通过 → 4 Agent 审核通过 → 小时级触发买点）。

#### [NEW] [StrategyConfigPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/StrategyConfigPage.tsx)
- **Web 端选股条件动态配置中心**：
  - 股票池与 ETF 池分组标签管理（支持预设高流动性美股龙头与核心 ETF 一键导入），以及**市值（默认 ≥ 50 亿美元）与流动性门槛（日均成交额/成交量/最低股价）**动态调整。
  - 滑块/表单调整相似 K 线窗口 $W$、Top-K、最低胜率、最大回撤、技术指标过滤（EMA/RSI/ADX/量比）。
  - 4 个投资流派 Agent 权重分配器（自动校验权重和为 100%）与入围分数线、风控否决线。
  - 小时以下入场周期切换（`15m` / `30m` / `1H`）、ATR 止损倍数、单笔风险比例与 `Semi-Auto / Auto` 执行模式切换。
  - **动态策略规则搭积木面板（Rule Builder）**：支持可视化新增/编辑/启停条件-动作规则卡片（内置「MA20/MA60 多头排列续持」与「回踩 20 日线加仓/止盈概率评估」模板），并查看 `strategies/` 目录下的 Python 插件状态。
  - 保存配置后可直接点击「运行策略历史回测」或「立即执行今日选股扫描」。

#### [NEW] [PatternLabPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/PatternLabPage.tsx)
- **相似 K 线形态叠加对比图**：将当前 20 日标准化走势与历史 Top-5 最相似片段叠加绘制，并高亮展示历史同型在未来 5/10/15 日的演化扇形区间。
- **策略历史样本外回测面板**：展示当前选股条件下的历史净值曲线 vs SPY 基准、最大回撤曲线、胜率与盈亏比。

#### [NEW] [AgentScoresPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/AgentScoresPage.tsx)
- 展示每只候选股的 **4 流派 Agent 独立打分雷达图 & 对比卡片**（趋势动量 / 价值基本面 / 事件催化 / 风控逆向），清晰标注看多/中性/看空、`-5 ~ +5` 分值、置信度、新闻事件列表、核心论据与风控证伪点。

#### [NEW] [ExecutionPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/ExecutionPage.tsx)
- 小时/小时以下入场观察队列，展示最新买点触发状态、建议限价、ATR 止损价、建议股数与风险金额。
- 提供「人工确认下单 / 忽略」按钮（Semi-Auto 模式），以及当前 Alpaca Paper / LocalMock 持仓、挂单与历史成交日志表；对触发「回踩 20 日线」的持仓高亮展示**加仓概率 vs 止盈概率卡片（含历史样本数与置信区间）**及一键加仓/止盈操作按钮。

---

## Verification Plan

### Automated Tests
所有后端核心算法与风控逻辑均编写可独立运行的 `pytest` 单元测试（使用确定性模拟数据，不依赖外网或真实 API Key）：
1. **防未来函数与回测准确性测试** (`backend/tests/test_pattern_matcher.py`)：
   - 验证在时刻 $t$ 检索相似 K 线时，绝不会读取任何 $> t$ 的价格数据；验证滑点、手续费与最大回撤计算公式精确无误。
2. **标的准入与确定性技术指标测试** (`backend/tests/test_indicators.py`)：
   - 验证个股市值 `< 50 亿美元` 时被确定性拦截、高流动性 ETF 自动豁免市值与财报静默期但仍受日均成交额/成交量约束；验证 EMA、RSI、ADX、ATR 及过滤条件的边界行为与缺失值处理。
3. **多流派 Agent 编排与容错测试** (`backend/tests/test_agent_council.py`)：
   - 验证 4 个 Agent 并发独立运行、Pydantic JSON 校验、单 Agent 超时/返回非法 JSON 时的降级兜底、以及风控 Agent `veto=True` 时的一票否决生效。
4. **小时级择时、3 阶段止盈止损与分级熔断测试** (`backend/tests/test_execution_risk.py`)：
   - 验证结构 + ATR 混合初始止损严格钳位在 `[1.0×ATR, 2.5×ATR]`；
   - 验证 `+1.0R` 移保本、`+2.0R` 平仓 50% + `2.5×ATR` 吊灯止损只上不下；
   - 验证 10 日死钱时间止损与个股财报前 1 日分级避险（ETF 自动豁免）；
   - 验证一级熔断（-3% 仅冻结新开仓）与二级熔断（-10% 冻结新开仓并收紧持仓止损至 `1.5×ATR`），以及 Stop-Market 订单防重单对账。
5. **动态策略规则引擎与回踩 20 日线概率测试** (`backend/tests/test_rule_engine.py`)：
   - 验证 Web 声明式规则（`MA20 > MA60` 续持豁免时间止损、但绝不豁免硬止损/吊灯止损）与 Python 插件热加载；
   - 验证回踩 20 日线历史条件概率计算无未来函数、Wilson 置信区间与有界修正（`±10%`）准确性，以及金字塔加仓严格受 `浮盈 >= +1R`、`最多加仓 1 次`、`加仓 <= 50%` 和 `总仓位 <= 15%` 约束。
6. **配置热更新与端到端 API 测试** (`backend/tests/test_api_e2e.py`)：
   - 使用 FastAPI `TestClient` 验证 `PUT /api/config` 动态修改选股条件后，随后的 `/api/runs/scan` 与 `/api/runs/backtest` 均按新参数生效。

运行命令：
```powershell
cd backend; pytest -v
cd frontend; npm run build
```

### Manual Verification
1. 启动 FastAPI 后端与 Vite 前端开发服务器，在浏览器打开控制台。
2. 在 **Strategy Config** 页面修改选股条件（例如调整股票池、将胜率门槛调至 50%、切换入场周期为 `15m` 并调整 4 个 Agent 权重），保存后刷新页面确认持久化生效。
3. 点击「运行策略历史回测」，在 **Pattern Lab** 页面检查相似 K 线叠加图与样本外净值曲线是否正常渲染。
4. 点击「立即执行选股扫描」，在 **Agent Scores** 页面核对 4 个独立流派 Agent 的 `-5 ~ +5` 打分与理由。
5. 在 **Execution** 页面对一条入场信号执行人工审批下单，确认模拟盘持仓与止损参数正确落库；测试点击「一键熔断开关」后确认系统拦截新开仓请求。

