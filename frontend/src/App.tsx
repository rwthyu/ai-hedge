import React, { useEffect, useState } from 'react';
import { LayoutDashboard, Sliders, LineChart, Users, Crosshair, CandlestickChart } from 'lucide-react';
import { api, CouncilDecision, StrategyConfig } from './services/api';
import { OverviewPage } from './pages/OverviewPage';
import { StrategyConfigPage } from './pages/StrategyConfigPage';
import { PatternLabPage } from './pages/PatternLabPage';
import { AgentScoresPage } from './pages/AgentScoresPage';
import { ExecutionPage } from './pages/ExecutionPage';
import { TradingChartPage } from './pages/TradingChartPage';

type Tab = 'overview' | 'chart' | 'config' | 'pattern' | 'agents' | 'execution';

export const App: React.FC = () => {
  const [tab, setTab] = useState<Tab>('overview');
  const [focusedSymbol, setFocusedSymbol] = useState<string | undefined>(undefined);
  const [config, setConfig] = useState<StrategyConfig | null>(null);
  const [latestRun, setLatestRun] = useState<any>(null);
  const [backtest, setBacktest] = useState<any>(null);
  const [council, setCouncil] = useState<CouncilDecision[]>([]);
  const [watchlist, setWatchlist] = useState<any>(null);
  const [plugins, setPlugins] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 5000);
  };

  const refreshAll = async () => {
    try {
      const [cfg, runRes, btRes, agRes, wlRes, plRes] = await Promise.all([
        api.getConfig(),
        api.getLatestRun(),
        api.getLatestBacktest(),
        api.getLatestAgents(),
        api.getWatchlist(),
        api.getPlugins(),
      ]);
      setConfig(cfg);
      setLatestRun(runRes.run);
      setBacktest(btRes.backtest);
      setCouncil(agRes.council || []);
      setWatchlist(wlRes);
      setPlugins(plRes.plugins || []);
    } catch (e: any) {
      showToast(`无法连接后端 API (${e.message})，请确认 FastAPI 服务已在 8000 端口运行。`);
    }
  };

  useEffect(() => {
    refreshAll();
  }, []);

  const handleSaveConfig = async (next: StrategyConfig) => {
    setLoading(true);
    try {
      const saved = await api.updateConfig(next);
      setConfig(saved);
      showToast('选股条件与动态策略配置已保存并立即生效！');
    } catch (e: any) {
      showToast(`保存失败：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleScan = async () => {
    setLoading(true);
    try {
      const sum = await api.triggerScan();
      await refreshAll();
      showToast(`扫描完成：初筛 ${sum.liquidity_passed} 只 → 4 Agent 批准 ${sum.council_approved} 只 → 小时级信号 ${sum.intraday_signals} 条`);
    } catch (e: any) {
      showToast(`扫描失败：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleBacktest = async () => {
    setLoading(true);
    try {
      const bt = await api.triggerBacktest(252);
      setBacktest(bt);
      showToast(`样本外回测完成：总收益 ${(bt.total_return * 100).toFixed(2)}%，夏普 ${bt.sharpe_ratio}，最大回撤 ${(bt.max_drawdown * 100).toFixed(2)}%`);
    } catch (e: any) {
      showToast(`回测失败：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleToggleHalt = async (halted: boolean) => {
    setLoading(true);
    try {
      await api.toggleCircuitBreaker(halted);
      await refreshAll();
      showToast(halted ? '已开启手动交易熔断，拦截所有新开仓请求！' : '已解除手动熔断。');
    } finally {
      setLoading(false);
    }
  };

  const handleFlattenAll = async () => {
    setLoading(true);
    try {
      const res = await api.flattenAll();
      await refreshAll();
      showToast(`已紧急平仓 ${res.closed_orders?.length || 0} 笔持仓。`);
    } finally {
      setLoading(false);
    }
  };

  const handleApprove = async (id: string) => {
    setLoading(true);
    try {
      await api.approveSignal(id);
      await refreshAll();
      showToast('已审批通过并提交限价单 + Stop-Market 保护止损单！');
    } catch (e: any) {
      showToast(`下单失败：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleReject = async (id: string) => {
    await api.rejectSignal(id);
    await refreshAll();
  };

  const handleClosePos = async (symbol: string, qty?: number) => {
    setLoading(true);
    try {
      await api.closePosition(symbol, qty);
      await refreshAll();
      showToast(`已平仓 ${symbol}`);
    } catch (e: any) {
      showToast(`平仓失败：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handlePyramidAdd = async (symbol: string) => {
    setLoading(true);
    try {
      await api.pyramidAdd(symbol);
      await refreshAll();
      showToast(`已完成 ${symbol} 金字塔加仓并同步保护止损！`);
    } catch (e: any) {
      showToast(`金字塔加仓被风控拦截：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleNavigate = (nextTab: Tab, symbol?: string) => {
    if (symbol) setFocusedSymbol(symbol.toUpperCase());
    setTab(nextTab);
  };

  const handleOpenChart = (symbol: string) => {
    setFocusedSymbol(symbol.toUpperCase());
    setTab('chart');
  };

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">
          US Swing Quant
          <span>多周期波段 · 相似K线 · 4 Agent</span>
        </div>
        <button className={`nav-btn ${tab === 'overview' ? 'active' : ''}`} onClick={() => setTab('overview')}>
          <LayoutDashboard size={16} /> 总览与熔断控制
        </button>
        <button className={`nav-btn ${tab === 'chart' ? 'active' : ''}`} onClick={() => setTab('chart')}>
          <CandlestickChart size={16} /> 行情 K 线图
        </button>
        <button className={`nav-btn ${tab === 'config' ? 'active' : ''}`} onClick={() => setTab('config')}>
          <Sliders size={16} /> 选股条件与动态规则
        </button>
        <button className={`nav-btn ${tab === 'pattern' ? 'active' : ''}`} onClick={() => setTab('pattern')}>
          <LineChart size={16} /> 相似 K 线实验室
        </button>
        <button className={`nav-btn ${tab === 'agents' ? 'active' : ''}`} onClick={() => setTab('agents')}>
          <Users size={16} /> 4 流派 Agent 打分
        </button>
        <button className={`nav-btn ${tab === 'execution' ? 'active' : ''}`} onClick={() => setTab('execution')}>
          <Crosshair size={16} /> 择时执行与回踩概率
        </button>
      </aside>

      <main className="main">
        {toast && <div className="toast">{toast}</div>}
        {tab === 'overview' && (
          <OverviewPage
            risk={watchlist?.risk}
            latestRun={latestRun}
            watchlist={watchlist}
            backtest={backtest}
            loading={loading}
            onScan={handleScan}
            onBacktest={handleBacktest}
            onToggleHalt={handleToggleHalt}
            onFlattenAll={handleFlattenAll}
            onNavigate={handleNavigate}
          />
        )}
        {tab === 'chart' && (
          <TradingChartPage
            config={config}
            initialSymbol={focusedSymbol}
            onSaveConfig={handleSaveConfig}
          />
        )}
        {tab === 'config' && (
          <StrategyConfigPage
            config={config}
            plugins={plugins}
            loading={loading}
            onSave={handleSaveConfig}
            onScan={handleScan}
            onBacktest={handleBacktest}
          />
        )}
        {tab === 'pattern' && (
          <PatternLabPage
            config={config}
            latestRun={latestRun}
            backtest={backtest}
            focusedSymbol={focusedSymbol}
            onOpenChart={handleOpenChart}
          />
        )}
        {tab === 'agents' && (
          <AgentScoresPage
            council={council}
            focusedSymbol={focusedSymbol}
            onOpenChart={handleOpenChart}
          />
        )}
        {tab === 'execution' && (
          <ExecutionPage
            watchlist={watchlist}
            loading={loading}
            focusedSymbol={focusedSymbol}
            onOpenChart={handleOpenChart}
            onApprove={handleApprove}
            onReject={handleReject}
            onClosePos={handleClosePos}
            onPyramidAdd={handlePyramidAdd}
          />
        )}
      </main>
    </div>
  );
};
