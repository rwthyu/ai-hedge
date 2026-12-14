# US Swing Quant Studio 交付说明与验证报告

已按批准的 [implementation_plan.md](file:///C:/Users/G11093001/.gemini/antigravity/brain/3987df0d-150d-4b4a-9b9e-f0345cd0adf5/implementation_plan.md) 完成整套**美股多周期波段 + 历史相似 K 线回测 + 4 流派并发独立 Agent + 双轨动态策略规则 + 小时以下择时与 3 阶段止盈止损**前后端系统的编码与验证。

---

## 已交付核心模块

### 1. 配置与数据契约
- [strategy_config.yaml](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/config/strategy_config.yaml)：包含默认高流动性美股龙头池与高流动性美股 ETF 池、个股市值 ≥ \$50 亿与流动性硬门槛、相似 K 线参数、技术指标过滤、4 流派 Agent 权重、小时以下（`15m`/`30m`/`1H`）择时与 3 阶段止盈止损参数、分级熔断参数，以及内置的 `MA20 > MA60` 续持与「回踩 20 日线加仓/止盈概率评估」动态规则。
- [models.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/schemas/models.py)：前后端共享 Pydantic v2 严格数据契约。
- [config_manager.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/config_manager.py)：支持 Web 端 `PUT /api/config` 实时校验并持久化热更新。

### 2. 量化引擎、4 流派并发 Agent 与动态规则引擎
- [data_loader.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/data_loader.py)：日线/小时以下行情拉取与 Parquet 本地缓存、新闻/财报事件抓取、确定性流动性准入过滤（个股市值 ≥ \$50 亿，ETF 自动豁免市值但保留日均成交额/成交量约束）。
- [indicators.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/indicators.py)：纯 `pandas`/`numpy` 确定性指标计算（MA20/60、EMA20/50/200、RSI14、MACD、ADX14、ATR14、量比、OBV、相对 SPY 强弱 RS）。
- [pattern_matcher.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/pattern_matcher.py)：严格无未来函数的 Z-Score + NMS + 带限 DTW 历史相似 K 线匹配器，以及计入滑点与手续费的策略级 Walk-Forward 样本外滚动回测器。
- [agent_council.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/agent_council.py)：借鉴 `virattt/ai-hedge-fund` 编排，并发隔离运行 4 个独立流派 Agent（趋势动量、价值基本面/ETF 视角、事件催化、首席风控逆向），强制标准 JSON（`-5 ~ +5` 分）输出、异常/无 Key 时确定性规则兜底，由 Python 公式加权汇总并执行风控与财报静默期一票否决。
- [rule_engine.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/rule_engine.py) & [ma20_ma60_plugin.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/strategies/ma20_ma60_plugin.py)：Web 声明式规则搭积木 + Python 插件热加载双轨引擎，内置**回踩 20 日线确定性“加仓 vs 止盈”条件概率与 95% Wilson 置信区间分析**及金字塔加仓风控约束。
- [intraday_timing.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/intraday_timing.py) & [alpaca_broker.py](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/backend/app/core/alpaca_broker.py)：`15m`/`30m`/`1H` 买点检测、混合结构 + ATR 钳位初始止损（`[1.0×ATR, 2.5×ATR]`）、`+1R` 保本、`+2R` 平半 + `2.5×ATR` 吊灯追踪、10 日死钱时间止损、财报前分级避险、一级（-3% 冻结开仓）/二级（-10% 收紧止损至 `1.5×ATR`）熔断，以及 Alpaca Paper / LocalPaperBroker 自动降级。

### 3. React + Vite 可视化控制台
- [OverviewPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/OverviewPage.tsx)：账户净值、一键熔断/紧急全平、信号漏斗与策略回测净值曲线。
- [StrategyConfigPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/StrategyConfigPage.tsx)：Web 端动态配置个股/ETF 池、市值/流动性门槛、相似 K 线/指标阈值、4 Agent 权重、入场周期与动态策略规则搭积木面板。
- [PatternLabPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/PatternLabPage.tsx)：当前 20 日与 Top-4 历史相似 K 线形态叠加对比图、未来 5/10/15 日统计与样本外回测成交明细。
- [AgentScoresPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/AgentScoresPage.tsx)：4 流派 Agent 独立打分雷达图、推理卡片与风控否决提示。
- [ExecutionPage.tsx](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/frontend/src/pages/ExecutionPage.tsx)：小时以下买点 Semi-Auto 审批队列、3 阶段止盈止损持仓监控、实时回踩 20 日线加仓/止盈概率查询器与订单日志。

---

## 自动化验证结果

1. **后端自动化测试（`cd backend; .\.venv\Scripts\pytest.exe -v`）**：**16 / 16 全部通过**（耗时 13.73s）
   - 个股市值 < \$50 亿拦截、高流动性 ETF 豁免市值但保留成交额校验：通过
   - 相似 K 线零未来函数校验（篡改未来价格后输出完全一致）、滑点/手续费扣减与 Walk-Forward 回测：通过
   - 4 Agent 并发隔离、坏 JSON 降级兜底、ETF 视角切换、风控/财报静默期一票否决：通过
   - 混合结构 + ATR 初始止损钳位、`+1R` 保本、`+2R` 平半 + 吊灯追踪、10 日死钱时间止损、财报前分级避险、一级/二级回撤熔断与防重单对账：通过
   - `MA20 > MA60` 续持豁免最长持仓但不豁免硬止损、回踩 20 日线概率无未来函数且修正有界、金字塔加仓风控与 Python 插件发现：通过
   - FastAPI 端到端配置热更新、扫描、回测与熔断接口：通过
2. **前端生产构建（`cd frontend; npm run build`）**：**零 TypeScript 错误，Vite 打包成功**（耗时 6.57s）。

---

## 本地启动方式

参考 [README.md](file:///c:/Users/G11093001/Documents/myAIPorject/ai-hedge/README.md)：
```powershell
# 终端 1：启动 FastAPI 后端
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000

# 终端 2：启动 React 前端
cd frontend
npm run dev
```
然后在浏览器打开 `http://localhost:5173` 即可使用（未配置 Alpaca / LLM Key 时默认运行本地模拟盘与确定性规则兜底）。
