# US Swing Quant Studio

美股多周期波段交易系统：融合**历史相似 K 线样本外回测**、**确定性技术指标与高流动性准入（个股市值 ≥ \$50 亿 + 高流动性美股 ETF）**、**借鉴 `virattt/ai-hedge-fund` 的 4 流派并发独立 Agent 编排**、**双轨动态策略规则（含 MA20/MA60 续持与回踩 20 日线确定性加仓/止盈概率）**、**小时以下（15m/30m/1H）择时与 3 阶段止盈止损**，以及 **Web 端动态配置控制台**。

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
维护key到ai-hedge\.env
```powershell
ALPACA_API_KEY=你的Paper_API_Key
ALPACA_SECRET_KEY=你的Paper_Secret_Key
ALPACA_PAPER=true
```
手机和电脑直接访问： https://rwthyu.github.io/ai-hedge/
