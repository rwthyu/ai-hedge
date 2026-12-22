# US Swing Quant Studio

美股多周期波段交易系统：融合**历史相似 K 线样本外回测**、**确定性技术指标与高流动性准入（个股市值 ≥ \$50 亿 + 高流动性美股 ETF）**、**借鉴 `virattt/ai-hedge-fund` 的 4 流派并发独立 Agent 编排**、，以及 **Web 端动态配置控制台**。

## 快速启动

### 1. 配置环境变量（可选）
复制 `.env.example` 为 `.env`。未填写 Alpaca 或 LLM API Key 时，系统自动使用本地模拟盘（`LocalPaperBroker`）与确定性规则兜底，零门槛即可跑通全链路。

### 2. 启动后端（FastAPI）
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```

### 3. 启动前端（React + Vite）
```powershell
cd frontend
npm run dev
```
打开浏览器访问 `http://localhost:5173`。

## 运行自动化测试
```powershell
cd backend
.\.venv\Scripts\pytest.exe -v
```

## 连接 Alpaca Paper Trading 
维护key到根目录 .env 文件
```powershell
ALPACA_API_KEY=你的Paper_API_Key
ALPACA_SECRET_KEY=你的Paper_Secret_Key
ALPACA_PAPER=true
```
手机和电脑直接访问： https://rwthyu.github.io/ai-hedge/


这是一套美股波段量化交易系统，结合趋势交易、突破交易和超卖反弹，通过五层过滤控制选股、仓位与交易风险。
1. 三轨买入策略
轨道	买入逻辑	适用市场
Base	均线金叉、趋势回踩	牛市
B1	布林带收口后放量突破	牛市、震荡市
O1	超卖后出现反弹信号	牛市、震荡市、熊市

2. 五层过滤系统
层级	功能
L0	过滤低市值、低流动性股票
L1	判断市场环境，控制总仓位在 90% / 70% / 50%
L2	MACD、多周期趋势、四流派评分过滤
L3	三轨信号、量价健康度、相似K线评分、机会排序
L4	ATR止损、仓位管理、退出机制、券商五道风控