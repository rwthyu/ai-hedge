import React, { useEffect, useRef, useState } from 'react';
import {
  LayoutDashboard,
  Sliders,
  LineChart,
  Users,
  Crosshair,
  CandlestickChart,
  Pin,
  PinOff,
  PanelLeftClose,
  PanelLeftOpen,
  Filter,
  PieChart as PieChartIcon,
} from 'lucide-react';
import { api, CouncilDecision, StrategyConfig } from './services/api';
import { OverviewPage } from './pages/OverviewPage';
import { StrategyConfigPage } from './pages/StrategyConfigPage';
import { PatternLabPage } from './pages/PatternLabPage';
import { AgentScoresPage } from './pages/AgentScoresPage';
import { ExecutionPage } from './pages/ExecutionPage';
import { TradingChartPage } from './pages/TradingChartPage';
import { CandidatePoolPage } from './pages/CandidatePoolPage';
import { EtfPortfolioPage } from './pages/EtfPortfolioPage';

type Tab = 'overview' | 'etf' | 'chart' | 'candidates' | 'config' | 'pattern' | 'agents' | 'execution';

export const App: React.FC = () => {
  const [tab, setTab] = useState<Tab>('overview');
  const [focusedSymbol, setFocusedSymbol] = useState<string | undefined>(undefined);
  const inFlightSignalsRef = useRef<Set<string>>(new Set());
  const [sidebarPinned, setSidebarPinned] = useState<boolean>(() => {
    try {
      const v = localStorage.getItem('sidebar_pinned');
      return v === null ? true : v === 'true';
    } catch {
      return true;
    }
  });
  const [sidebarOpen, setSidebarOpen] = useState<boolean>(true);

  useEffect(() => {
    try {
      localStorage.setItem('sidebar_pinned', String(sidebarPinned));
    } catch {
      // ignore
    }
    // Trigger chart resize after sidebar layout transition
    const t = window.setTimeout(() => window.dispatchEvent(new Event('resize')), 220);
    return () => window.clearTimeout(t);
  }, [sidebarPinned, sidebarOpen]);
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
    const openCount = watchlist?.positions?.length ?? 0;
    const confirmed = window.confirm(
      openCount > 0
        ? `⚠️ 确认执行「紧急全平」？\n\n将立即市价平掉当前全部 ${openCount} 只持仓，并撤销对应未成交止损/卖单。此操作不可撤销！`
        : '⚠️ 确认执行「紧急全平」？（当前持仓为 0 只）',
    );
    if (!confirmed) return;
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
    if (inFlightSignalsRef.current.has(id)) return;
    inFlightSignalsRef.current.add(id);
    setLoading(true);
    try {
      await api.approveSignal(id);
      await refreshAll();
      showToast('已审批通过并提交限价单 + Stop-Market 保护止损单！');
    } catch (e: any) {
      showToast(`下单失败：${e.message}`);
    } finally {
      inFlightSignalsRef.current.delete(id);
      setLoading(false);
    }
  };

  const handleReject = async (id: string) => {
    if (inFlightSignalsRef.current.has(id)) return;
    inFlightSignalsRef.current.add(id);
    setLoading(true);
    try {
      await api.rejectSignal(id);
      await refreshAll();
    } catch (e: any) {
      showToast(`忽略信号失败：${e.message}`);
    } finally {
      inFlightSignalsRef.current.delete(id);
      setLoading(false);
    }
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

  const handleSyncAlpaca = async () => {
    setLoading(true);
    try {
      const res = await api.syncAlpaca();
      if (res?.watchlist) setWatchlist(res.watchlist);
      const s = res?.sync || {};
      if (!s.synced) {
        showToast(s.reason || '当前未连接 Alpaca');
      } else {
        showToast(
          `Alpaca 对账完成：持仓 ${s.alpaca_positions_count ?? 0} 个（新增 ${s.added?.length ?? 0} / 更新 ${s.updated?.length ?? 0} / 平仓 ${s.closed?.length ?? 0}）`,
        );
      }
    } catch (e: any) {
      showToast(`Alpaca 对账失败：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleRunLifecycle = async () => {
    setLoading(true);
    try {
      const res = await api.runLifecycleCheck();
      if (res?.watchlist) setWatchlist(res.watchlist);
      const lc = res?.lifecycle || {};
      showToast(
        `3 阶段止盈止损巡检完成：检查 ${lc.positions_checked ?? 0} 个持仓，执行 ${lc.executed_actions?.length ?? 0} 笔风控动作`,
      );
    } catch (e: any) {
      showToast(`生命周期巡检失败：${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleNavigate = (nextTab: Tab, symbol?: string) => {
    if (symbol) setFocusedSymbol(symbol.toUpperCase());
    setTab(nextTab);
    if (nextTab === 'execution' || nextTab === 'candidates') {
      api.getWatchlist().then(setWatchlist).catch(() => {});
    }
  };

  const handleOpenChart = (symbol: string) => {
    setFocusedSymbol(symbol.toUpperCase());
    setTab('chart');
  };

  const handleSelectTab = (next: Tab) => {
    setTab(next);
    if (!sidebarPinned) setSidebarOpen(false);
    if (next === 'execution' || next === 'candidates') {
      api.getWatchlist().then(setWatchlist).catch(() => {});
    }
  };

  const sidebarClass = sidebarPinned
    ? 'sidebar'
    : sidebarOpen
      ? 'sidebar floating'
      : 'sidebar hidden';

  return (
    <div className="layout">
      {!sidebarPinned && !sidebarOpen && (
        <button
          className="sidebar-fab"
          onClick={() => setSidebarOpen(true)}
          title="展开左侧导航栏"
        >
          <PanelLeftOpen size={15} /> 导航
        </button>
      )}

      <aside className={sidebarClass}>
        <div className="brand">
          <div>
            US Swing Quant
            <span>多周期波段 · 相似K线 · 4 Agent</span>
          </div>
          <div style={{ display: 'flex', gap: 4 }}>
            <button
              className={`icon-btn ${sidebarPinned ? 'active' : ''}`}
              onClick={() => {
                const next = !sidebarPinned;
                setSidebarPinned(next);
                if (next) setSidebarOpen(true);
              }}
              title={sidebarPinned ? '已固定（点击取消固定变为浮层）' : '未固定（点击固定左侧栏）'}
            >
              {sidebarPinned ? <Pin size={13} /> : <PinOff size={13} />}
            </button>
            <button
              className="icon-btn"
              onClick={() => {
                setSidebarPinned(false);
                setSidebarOpen(false);
              }}
              title="隐藏左侧导航栏"
            >
              <PanelLeftClose size={13} />
            </button>
          </div>
        </div>
        <button className={`nav-btn ${tab === 'overview' ? 'active' : ''}`} onClick={() => handleSelectTab('overview')}>
          <LayoutDashboard size={16} /> 总览与熔断控制
        </button>
        <button className={`nav-btn ${tab === 'etf' ? 'active' : ''}`} onClick={() => handleSelectTab('etf')}>
          <PieChartIcon size={16} /> ETF 配置仓
        </button>
        <button className={`nav-btn ${tab === 'chart' ? 'active' : ''}`} onClick={() => handleSelectTab('chart')}>
          <CandlestickChart size={16} /> 行情 K 线图
        </button>
        <button className={`nav-btn ${tab === 'candidates' ? 'active' : ''}`} onClick={() => handleSelectTab('candidates')}>
          <Filter size={16} /> 候选股票池
        </button>
        <button className={`nav-btn ${tab === 'config' ? 'active' : ''}`} onClick={() => handleSelectTab('config')}>
          <Sliders size={16} /> 风控门禁与持仓规则
        </button>
        <button className={`nav-btn ${tab === 'pattern' ? 'active' : ''}`} onClick={() => handleSelectTab('pattern')}>
          <LineChart size={16} /> 相似 K 线实验室
        </button>
        <button className={`nav-btn ${tab === 'agents' ? 'active' : ''}`} onClick={() => handleSelectTab('agents')}>
          <Users size={16} /> 4 流派 Agent 打分
        </button>
        <button className={`nav-btn ${tab === 'execution' ? 'active' : ''}`} onClick={() => handleSelectTab('execution')}>
          <Crosshair size={16} /> 择时执行与回踩概率
        </button>
      </aside>

      <main className="main" style={!sidebarPinned ? { paddingTop: 52 } : undefined}>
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
        {tab === 'etf' && <EtfPortfolioPage onOpenChart={handleOpenChart} />}
        {tab === 'chart' && (
          <TradingChartPage
            config={config}
            initialSymbol={focusedSymbol}
            onSaveConfig={handleSaveConfig}
          />
        )}
        {tab === 'candidates' && (
          <CandidatePoolPage
            config={config}
            watchlist={watchlist}
            onSaveConfig={handleSaveConfig}
            onOpenChart={handleOpenChart}
            onSignalEnqueued={refreshAll}
            onOpenExecution={(sym) => handleNavigate('execution', sym)}
            onOpenPattern={(sym) => handleNavigate('pattern', sym)}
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
            onOpenCandidates={() => handleNavigate('candidates')}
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
            onSyncAlpaca={handleSyncAlpaca}
            onRunLifecycle={handleRunLifecycle}
          />
        )}
      </main>
    </div>
  );
};
