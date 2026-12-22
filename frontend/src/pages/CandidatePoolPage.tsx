import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Filter,
  Plus,
  Code2,
  Upload,
  Play,
  Trash2,
  CheckCircle2,
  CandlestickChart,
  RefreshCw,
  Send,
  Trophy,
  FlaskConical,
  LineChart,
} from 'lucide-react';
import { api, StrategyConfig } from '../services/api';

interface Props {
  config: StrategyConfig | null;
  watchlist?: any;
  onSaveConfig: (cfg: StrategyConfig) => Promise<void>;
  onOpenChart: (symbol: string) => void;
  onSignalEnqueued?: () => Promise<void> | void;
  onOpenExecution?: (symbol: string) => void;
  onOpenPattern?: (symbol: string) => void;
}

const SAMPLE_TEMPLATE = `# 支持富途/TradingView风格快捷函数：
# CLOSE, OPEN, HIGH, LOW, VOL, MA(s,n), EMA(s,n), REF(s,n), HHV(s,n), LLV(s,n), CROSS(a,b), STD(s,n)

def compute(df):
    ma5 = MA(CLOSE, 5)
    ma20 = MA(CLOSE, 20)
    bias = (CLOSE - ma20) / ma20 * 100
    cross_up = bool(CROSS(ma5, ma20).iloc[-1])

    if cross_up or (ma5.iloc[-1] > ma20.iloc[-1] and bias.iloc[-1] < 5):
        signal = "buy"
        reason = "5日线上穿/稳居20日线且乖离率健康"
    elif bias.iloc[-1] > 12:
        signal = "sell"
        reason = "短期正乖离过大，注意获利回吐"
    else:
        signal = "hold"
        reason = "震荡观望"

    return {
        "signal": signal,
        "reason": reason,
        "metrics": {"bias20_pct": round(float(bias.iloc[-1]), 2)},
        "plots": [
            {"name": "20日乖离率(%)", "type": "histogram", "color": "#38bdf8", "values": bias},
        ],
    }
`;

export const CandidatePoolPage: React.FC<Props> = ({
  config,
  watchlist,
  onSaveConfig,
  onOpenChart,
  onSignalEnqueued,
  onOpenExecution,
  onOpenPattern,
}) => {
  const [activeTab, setActiveTab] = useState<'champion_pipeline' | 'custom_lab'>('champion_pipeline');

  // Champion Plan A: Two-Stage Monthly MACD + 4-School + Golden Cross & Delayed Pullback
  const [mtScan, setMtScan] = useState<any>(null);
  const [mtSync, setMtSync] = useState<any>(null);
  const [mtLoading, setMtLoading] = useState<boolean>(false);
  const [mtLookback, setMtLookback] = useState<number>(5);
  const [mtMinComposite, setMtMinComposite] = useState<number>(1.0);
  const [mtAllowM4, setMtAllowM4] = useState<boolean>(true);
  const [enqueuedSyms, setEnqueuedSyms] = useState<Record<string, boolean>>({});
  const enqueuingRef = useRef<Set<string>>(new Set());

  const pendingSymbols = useMemo(() => {
    const set = new Set<string>();
    for (const s of watchlist?.signals || []) {
      if (s?.status === 'pending_approval' && s?.symbol) {
        set.add(String(s.symbol).toUpperCase());
      }
    }
    return set;
  }, [watchlist]);

  const heldSymbols = useMemo(() => {
    const set = new Set<string>();
    for (const p of watchlist?.positions || []) {
      if (p?.symbol) {
        set.add(String(p.symbol).toUpperCase());
      }
    }
    return set;
  }, [watchlist]);

  useEffect(() => {
    setEnqueuedSyms({});
  }, [watchlist]);

  // Tab 2: Combinatorial Screener Criteria & Custom Indicators
  const [scope, setScope] = useState<'nasdaq100_sp500_core' | 'broad_market' | 'current_universe'>('nasdaq100_sp500_core');
  const [minCapYi, setMinCapYi] = useState<number>(50);
  const [minDollarVolM, setMinDollarVolM] = useState<number>(50);
  const [includeEtfs, setIncludeEtfs] = useState<boolean>(true);
  const [requireAboveEma50, setRequireAboveEma50] = useState<boolean>(true);
  const [requirePatternPass, setRequirePatternPass] = useState<boolean>(false);
  const [selectedRuleIds, setSelectedRuleIds] = useState<string[]>(['ma20_ma60_bullish_hold']);
  const [selectedCustomIds, setSelectedCustomIds] = useState<string[]>([]);

  const [minTrend, setMinTrend] = useState<number>(0.5);
  const [minValue, setMinValue] = useState<number>(0.0);
  const [minEvent, setMinEvent] = useState<number>(-0.5);
  const [minRisk, setMinRisk] = useState<number>(0.0);
  const [minComposite, setMinComposite] = useState<number>(1.5);
  const [excludeVetoed, setExcludeVetoed] = useState<boolean>(false);

  const [trackDraft, setTrackDraft] = useState({
    enabled_tracks: config?.champion_tracks?.enabled_tracks ?? (['Base', 'B1', 'O1'] as ('Base' | 'B1' | 'O1')[]),
    enforce_macro_track_gating: config?.champion_tracks?.enforce_macro_track_gating ?? true,
    macro_macd_timeframe: config?.champion_tracks?.macro_macd_timeframe ?? ('monthly' as 'monthly' | 'weekly'),
    min_pattern_winrate_score: config?.champion_tracks?.min_pattern_winrate_score ?? 0,
  });

  useEffect(() => {
    if (config?.champion_tracks) {
      setTrackDraft({
        enabled_tracks: config.champion_tracks.enabled_tracks ?? ['Base', 'B1', 'O1'],
        enforce_macro_track_gating: config.champion_tracks.enforce_macro_track_gating ?? true,
        macro_macd_timeframe: config.champion_tracks.macro_macd_timeframe ?? 'monthly',
        min_pattern_winrate_score: config.champion_tracks.min_pattern_winrate_score ?? 0,
      });
    }
  }, [config]);

  const handleSaveLabConfig = async () => {
    if (!config) return;
    setScreening(true);
    try {
      await onSaveConfig({
        ...config,
        champion_tracks: trackDraft,
        liquidity_filters: {
          ...config.liquidity_filters,
          min_market_cap_usd: minCapYi * 1e8,
          min_avg_dollar_volume_usd: minDollarVolM * 1e6,
          include_etfs: includeEtfs,
        },
        indicator_filters: {
          ...config.indicator_filters,
          require_above_ema50: requireAboveEma50,
        },
      });
      setMsg('已将当前选股条件（三轨买点 / 大周期 MACD / 相似胜率门槛 / 流动性）保存为全局默认配置！');
    } catch (e: any) {
      setMsg(`保存选股条件失败：${e.message}`);
    } finally {
      setScreening(false);
    }
  };

  const [screening, setScreening] = useState<boolean>(false);
  const [screenResult, setScreenResult] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const [customIndicators, setCustomIndicators] = useState<any[]>([]);
  const [showEditor, setShowEditor] = useState<boolean>(false);
  const [indId, setIndId] = useState<string>('my_custom_bias');
  const [indName, setIndName] = useState<string>('自定义乖离率与金叉');
  const [indDesc, setIndDesc] = useState<string>('用于候选股筛选与 K 线副图绘图');
  const [indCode, setIndCode] = useState<string>(SAMPLE_TEMPLATE);
  const [previewRes, setPreviewRes] = useState<any>(null);
  const [editorErr, setEditorErr] = useState<string | null>(null);

  const applyPreset = (preset: 'daily' | 'strict' | 'explore') => {
    if (preset === 'daily') {
      setScope('nasdaq100_sp500_core');
      setMinCapYi(50);
      setMinDollarVolM(50);
      setIncludeEtfs(true);
      setRequireAboveEma50(true);
      setRequirePatternPass(false);
      setSelectedRuleIds(['ma20_ma60_bullish_hold']);
      setSelectedCustomIds([]);
      setMinTrend(0.5);
      setMinValue(0.0);
      setMinEvent(-0.5);
      setMinRisk(0.0);
      setMinComposite(1.5);
      setExcludeVetoed(true);
      setMsg('已应用「每日标准波段（推荐）」预设：150+ 大盘宽池 · ≥50亿美元 · MA20/60多头 · 排除一票否决 · 综合分 ≥ 1.5');
    } else if (preset === 'strict') {
      setScope('nasdaq100_sp500_core');
      setMinCapYi(100);
      setMinDollarVolM(100);
      setIncludeEtfs(true);
      setRequireAboveEma50(true);
      setRequirePatternPass(true);
      setSelectedRuleIds(['ma20_ma60_bullish_hold']);
      setMinTrend(1.0);
      setMinValue(0.5);
      setMinEvent(0.0);
      setMinRisk(0.5);
      setMinComposite(1.8);
      setExcludeVetoed(true);
      setMsg('已应用「严选高胜率」预设：要求历史相似 K 线胜率达标 + 综合分 ≥ 1.8');
    } else {
      setScope('nasdaq100_sp500_core');
      setMinCapYi(50);
      setMinDollarVolM(50);
      setIncludeEtfs(true);
      setRequireAboveEma50(false);
      setRequirePatternPass(false);
      setSelectedRuleIds([]);
      setSelectedCustomIds([]);
      setMinTrend(0.0);
      setMinValue(-0.5);
      setMinEvent(-1.0);
      setMinRisk(-1.0);
      setMinComposite(1.0);
      setExcludeVetoed(true);
      setMsg('已应用「宽松探索」预设：综合分 ≥ 1.0，适合广泛浏览潜在机会');
    }
  };

  const loadInitial = async () => {
    try {
      const [latest, inds, mtLatest] = await Promise.all([
        api.getLatestCandidates(),
        api.listCustomIndicators(),
        api.getLatestMonthlyTrend().catch(() => ({ scan: null, universe_sync: null })),
      ]);
      if (latest.result) setScreenResult(latest.result);
      setCustomIndicators(inds.indicators || []);
      if (mtLatest.scan) setMtScan(mtLatest.scan);
      if (mtLatest.universe_sync) setMtSync(mtLatest.universe_sync);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    loadInitial();
  }, []);

  const runMonthlyTrend = async (autoSync = false) => {
    setMtLoading(true);
    setMsg(null);
    try {
      const res = await api.runMonthlyTrendScan({
        lookback_days: mtLookback,
        allow_m4: mtAllowM4,
        min_market_cap_b: 5.0,
        min_adv_m: 50.0,
        min_composite_score: mtMinComposite,
        auto_sync_pool: autoSync,
      });
      if (res.scan) setMtScan(res.scan);
      if (res.universe_sync) setMtSync(res.universe_sync);
      const sc = res.scan;
      const pbN = (sc?.buy_delayed_pullback || []).length;
      const bbN = (sc?.buy_bb_breakout || []).length;
      const obN = (sc?.buy_obos_oversold || []).length;
      const gcN = (sc?.buy_golden_cross || []).length;
      const wN = (sc?.watch_overheated || []).length;
      setMsg(
        `已完成三轨全扫（${sc?.universe_scanned ?? 0} 只成分股）：Step 1 好股 ${sc?.good_stocks_count ?? 0} 只 · Step 2 回踩 ${pbN} / B1布林突破 ${bbN} / O1超卖 ${obN} / 首次金叉 ${gcN} / 过热盯盘 ${wN}！`,
      );
    } catch (e: any) {
      setMsg(`全扫失败：${e.message}`);
    } finally {
      setMtLoading(false);
    }
  };

  const handleSyncAutoUniverse = async () => {
    setMtLoading(true);
    setMsg(null);
    try {
      const res = await api.syncMonthlyTrendUniverse();
      if (res.sync) setMtSync(res.sync);
      if (config && res.stocks) {
        await onSaveConfig({ ...config, universe: { ...config.universe, stocks: res.stocks } });
      }
      setMsg(
        `好股池同步完成：当前自选池 ${res.sync?.total_stocks ?? 0} 只（新增 ${res.sync?.added?.length ?? 0} 只，剔除杂项 ${res.sync?.removed?.length ?? 0} 只）。`,
      );
    } catch (e: any) {
      setMsg(`同步好股池失败：${e.message}`);
    } finally {
      setMtLoading(false);
    }
  };

  const handleEnqueueMt = async (rawSym: string) => {
    const sym = rawSym.trim().toUpperCase();
    if (!sym || enqueuingRef.current.has(sym) || pendingSymbols.has(sym) || enqueuedSyms[sym] || heldSymbols.has(sym)) {
      return;
    }
    enqueuingRef.current.add(sym);
    setMtLoading(true);
    try {
      const res = await api.enqueueMonthlyTrendSignal(sym);
      setEnqueuedSyms((prev) => ({ ...prev, [sym]: true }));
      await onSignalEnqueued?.();
      setMsg(`已将 ${sym}（${res.signal?.suggested_shares ?? 0} 股，2×ATR 止损 $${res.signal?.initial_stop_price}）送入「择时执行」审批队列！`);
    } catch (e: any) {
      await onSignalEnqueued?.();
      setMsg(`送入审批失败：${e.message}`);
    } finally {
      enqueuingRef.current.delete(sym);
      setMtLoading(false);
    }
  };

  const handleConfirmReplaceClose = async (sellSym: string, buySym?: string) => {
    const confirmed = window.confirm(
      buySym
        ? `确认人工剔除弱势持仓 ${sellSym}（市价平仓）？平仓后可点击「送入执行队列」买入 ${buySym}。`
        : `确认人工剔除弱势持仓 ${sellSym}（市价平仓）？`,
    );
    if (!confirmed) return;
    setMtLoading(true);
    try {
      await api.closePosition(sellSym);
      await onSignalEnqueued?.();
      setMsg(
        buySym
          ? `已人工确认平仓剔除 ${sellSym}，请按需将高性价比候选 ${buySym} 送入执行队列。`
          : `已人工确认平仓剔除 ${sellSym}。`,
      );
    } catch (e: any) {
      setMsg(`平仓剔除 ${sellSym} 失败：${e.message}`);
    } finally {
      setMtLoading(false);
    }
  };

  const runScreen = async () => {
    setScreening(true);
    setMsg(null);
    try {
      const res = await api.screenCandidates({
        scope,
        min_market_cap_b: minCapYi / 10.0,
        min_avg_dollar_volume_m: minDollarVolM,
        include_etfs: includeEtfs,
        require_above_ema50: requireAboveEma50,
        require_ma20_gt_ma60: false,
        required_rule_ids: selectedRuleIds,
        require_pattern_pass: requirePatternPass,
        min_trend_score: minTrend,
        min_value_score: minValue,
        min_event_score: minEvent,
        min_risk_score: minRisk,
        min_composite_score: minComposite,
        exclude_vetoed: excludeVetoed,
        required_custom_indicator_ids: selectedCustomIds,
        max_candidates: 40,
      });
      setScreenResult(res);
      setMsg(`组合选股完成：共扫描 ${res.scanned_total} 只 → 达标候选股 ${res.matched_count} 只`);
    } catch (e: any) {
      setMsg(`筛选失败：${e.message}`);
    } finally {
      setScreening(false);
    }
  };

  const addToMainPool = async (items: { symbol: string; asset_type: 'stock' | 'etf' }[]) => {
    if (!config || items.length === 0) return;
    const nextStocks = [...config.universe.stocks];
    const nextEtfs = [...config.universe.etfs];
    let added = 0;
    items.forEach(({ symbol, asset_type }) => {
      if (asset_type === 'etf') {
        if (!nextEtfs.includes(symbol)) {
          nextEtfs.push(symbol);
          added++;
        }
      } else {
        if (!nextStocks.includes(symbol)) {
          nextStocks.push(symbol);
          added++;
        }
      }
    });
    if (added === 0) {
      setMsg('所选标的已在自选股票池中。');
      return;
    }
    await onSaveConfig({
      ...config,
      universe: { ...config.universe, stocks: nextStocks, etfs: nextEtfs },
    });
    setMsg(`已将 ${added} 只候选标的加入自选股票池！`);
  };

  const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const baseName = file.name.replace(/\.py$/i, '').replace(/[^a-zA-Z0-9_-]/g, '_');
    setIndId(baseName || 'imported_indicator');
    setIndName(baseName || file.name);
    const reader = new FileReader();
    reader.onload = () => {
      setIndCode(String(reader.result || ''));
    };
    reader.readAsText(file);
  };

  const handlePreviewCode = async () => {
    setEditorErr(null);
    setPreviewRes(null);
    try {
      const res = await api.previewCustomIndicator({ symbol: 'AAPL', interval: '1D', code: indCode });
      setPreviewRes(res);
    } catch (e: any) {
      setEditorErr(e.message);
    }
  };

  const handleSaveIndicator = async () => {
    setEditorErr(null);
    try {
      await api.saveCustomIndicator({
        id: indId,
        name: indName,
        description: indDesc,
        code: indCode,
        enabled: true,
      });
      const inds = await api.listCustomIndicators();
      setCustomIndicators(inds.indicators || []);
      setMsg(`自定义指标「${indName}」已通过安全校验并导入，可用于选股和 K 线副图绘图！`);
    } catch (e: any) {
      setEditorErr(e.message);
    }
  };

  const handleDeleteIndicator = async (id: string) => {
    await api.deleteCustomIndicator(id);
    setSelectedCustomIds((prev) => prev.filter((x) => x !== id));
    const inds = await api.listCustomIndicators();
    setCustomIndicators(inds.indicators || []);
  };

  // Derive Step-2 groups cleanly (Three-Track Fusion: Base + B1 + O1 + Overheated Watchlist)
  const rawMatches: any[] = mtScan?.matches || [];
  const delayedPullbacks: any[] =
    mtScan?.buy_delayed_pullback ?? rawMatches.filter((m) => m.signal_group === 'buy_delayed_pullback');
  const bbBreakouts: any[] =
    mtScan?.buy_bb_breakout ?? rawMatches.filter((m) => m.signal_group === 'buy_bb_breakout');
  const obosOversolds: any[] =
    mtScan?.buy_obos_oversold ?? rawMatches.filter((m) => m.signal_group === 'buy_obos_oversold');
  const goldenCrosses: any[] =
    mtScan?.buy_golden_cross ??
    rawMatches.filter((m) => m.signal_group === 'buy_golden_cross' || (!m.signal_group && m.entry_tier !== 'overheated_wait'));
  const overheatedWatch: any[] =
    mtScan?.watch_overheated ??
    rawMatches.filter((m) => m.signal_group === 'watch_overheated' || (!m.signal_group && m.entry_tier === 'overheated_wait'));
  const goodStocks: any[] = mtScan?.good_stocks || [];
  const macroRegime: 'bull' | 'neutral' | 'bear' =
    mtScan?.macro_regime || (mtScan?.spy_above_ma200 ? 'bull' : 'bear');
  const allowedTracks: string[] =
    mtScan?.allowed_tracks ||
    (macroRegime === 'bull' ? ['Base', 'B1', 'O1'] : macroRegime === 'neutral' ? ['B1', 'O1'] : ['O1']);

  const candidates = screenResult?.candidates || [];

  const renderMatchTable = (rows: any[], emptyText: string, mode: 'buy' | 'watch') => (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>标的 / 行业市值</th>
            <th>月线 MACD / 金叉日</th>
            <th>现价 / MA20 乖离分级</th>
            <th>2×ATR 止损 / +2R 保本</th>
            <th>4 流派 Agent 门禁</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={6} className="metric-label">
                {emptyText}
              </td>
            </tr>
          ) : (
            rows.map((m: any) => (
              <tr key={m.symbol}>
                <td>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <b style={{ cursor: 'pointer', color: '#60a5fa' }} onClick={() => onOpenChart(m.symbol)}>
                      {m.symbol}
                    </b>
                    <span className="metric-label" style={{ fontSize: 11 }}>
                      {m.name}
                    </span>
                  </div>
                  <div className="metric-label" style={{ fontSize: 11 }}>
                    {m.sector || '-'} · ${m.market_cap_b}B · 日均${m.adv_usd_m}M
                  </div>
                </td>
                <td>
                  <span className={`badge ${m.monthly_grade === 'A_M3' ? 'badge-green' : 'badge-purple'}`}>
                    {m.monthly_label}
                  </span>
                  <div className="metric-label" style={{ fontSize: 11, marginTop: 3 }}>
                    金叉: {m.cross_date}
                    {typeof m.days_since_cross === 'number' ? ` (第${m.days_since_cross}天)` : ''} · 6M相对SPY{' '}
                    {(m.rs_6m_pct * 100).toFixed(1)}%
                  </div>
                </td>
                <td>
                  <div>
                    <b>${m.close}</b> <span className="metric-label">(MA20 ${m.ma20})</span>
                  </div>
                  <span
                    className={`badge ${
                      m.entry_tier === 'comfort_full' || m.entry_tier === 'delayed_pullback_full'
                        ? 'badge-green'
                        : m.entry_tier === 'momentum_half'
                          ? 'badge-amber'
                          : 'badge-red'
                    }`}
                    style={{ marginTop: 3 }}
                  >
                    {m.tier_label} ({(m.dist_to_ma20_pct * 100).toFixed(1)}%)
                  </span>
                </td>
                <td>
                  <div className="neg">
                    ${m.initial_stop_price} ({(m.stop_pct * 100).toFixed(1)}%)
                  </div>
                  <div className="metric-label" style={{ fontSize: 11 }}>
                    +2R保本: ${m.breakeven_trigger_price}
                    {m.high_volatility_warning && ' · ⚠️高波'}
                    {m.regime_scale != null && m.regime_scale <= 0.5 && ' · 熊市半仓(0.5x)'}
                    {m.regime_scale != null && m.regime_scale > 0.5 && m.regime_scale < 1 && ' · 中性缩仓(0.75x)'}
                  </div>
                  {(m.stock_risk?.alerts || []).length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 3, marginTop: 3 }}>
                      {m.stock_risk.alerts.slice(0, 3).map((al: string) => (
                        <span
                          key={al}
                          className={`badge ${m.stock_risk.level === 'high' ? 'badge-red' : 'badge-amber'}`}
                          style={{ fontSize: 10, padding: '1px 5px' }}
                        >
                          {al}
                        </span>
                      ))}
                    </div>
                  )}
                </td>
                <td>
                  <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center' }}>
                    <span className={`badge ${m.agent_gate_passed ? 'badge-green' : 'badge-amber'}`}>
                      {m.agent_gate_passed
                        ? `通过 (${m.agent_composite_score ?? 0})`
                        : m.agent_veto_reason
                          ? '风控否决'
                          : `观望 (${m.agent_composite_score ?? '-'})`}
                    </span>
                    {m.opportunity_score != null && (
                      <span
                        className={`badge ${m.is_top_pick ? 'badge-green' : 'badge-blue'}`}
                        title="优中选优综合分（4流派+相似胜率+RS+风险温度计）"
                      >
                        {m.is_top_pick ? `Top#${m.selection_rank} ` : ''}综合 {m.opportunity_score}
                      </span>
                    )}
                    {m.winrate_guidance && (
                      <span className="badge badge-blue" style={{ fontSize: 10 }}>
                        相似{m.winrate_guidance.grade} ({m.winrate_guidance.score})
                      </span>
                    )}
                    {m.volume_price_health && (
                      <span
                        className={`badge ${
                          m.volume_price_health.score >= 7.5
                            ? 'badge-green'
                            : m.volume_price_health.score <= 3.5
                              ? 'badge-red'
                              : 'badge-blue'
                        }`}
                        style={{ fontSize: 10 }}
                        title={`量比 ${m.volume_price_health.vol_ratio_20d}x · 涨跌量比 ${m.volume_price_health.up_down_vol_ratio}`}
                      >
                        {m.volume_price_health.label} ({m.volume_price_health.score}/10)
                      </span>
                    )}
                  </div>
                  {mode === 'watch' && (
                    <div className="metric-label" style={{ fontSize: 11, marginTop: 3, color: '#fbbf24' }}>
                      目标回踩区: {m.pullback_buy_zone}
                    </div>
                  )}
                  {mode === 'buy' && m.suggested_shares > 0 && (
                    <div className="metric-label" style={{ fontSize: 11, marginTop: 3 }}>
                      建议: {m.suggested_shares} 股 (${m.suggested_position_usd?.toLocaleString()})
                      {m.winrate_guidance?.position_scale != null && m.winrate_guidance.position_scale < 1 && (
                        <> · 胜率缩放 {m.winrate_guidance.position_scale}x</>
                      )}
                    </div>
                  )}
                </td>
                <td>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {mode === 'buy' ? (() => {
                      const symUpper = String(m.symbol || '').toUpperCase();
                      if (heldSymbols.has(symUpper)) {
                        return (
                          <button
                            className="btn"
                            style={{ padding: '4px 8px', fontSize: 11 }}
                            onClick={() => onOpenExecution?.(m.symbol)}
                          >
                            已持仓 · 查看 →
                          </button>
                        );
                      }
                      if (pendingSymbols.has(symUpper) || enqueuedSyms[symUpper]) {
                        return (
                          <button
                            className="btn btn-success"
                            style={{ padding: '4px 8px', fontSize: 11 }}
                            onClick={() => onOpenExecution?.(m.symbol)}
                          >
                            已入队列 · 去审批 →
                          </button>
                        );
                      }
                      return (
                        <button
                          className="btn btn-primary"
                          style={{ padding: '4px 8px', fontSize: 11 }}
                          disabled={mtLoading}
                          onClick={() => handleEnqueueMt(m.symbol)}
                        >
                          <Send size={12} /> 送入执行队列
                        </button>
                      );
                    })() : (
                      <span className="badge badge-amber" style={{ fontSize: 11 }}>
                        勿追高·等回踩
                      </span>
                    )}
                    {onOpenPattern && (
                      <button
                        className="btn"
                        style={{ padding: '4px 8px', fontSize: 11 }}
                        onClick={() => onOpenPattern(m.symbol)}
                        title="跳转到相似 K 线实验室对比胜率与仓位建议"
                      >
                        <LineChart size={12} /> 相似胜率
                      </button>
                    )}
                    <button
                      className="btn"
                      style={{ padding: '4px 8px', fontSize: 11 }}
                      onClick={() => onOpenChart(m.symbol)}
                    >
                      <CandlestickChart size={12} /> K线
                    </button>
                  </div>
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );

  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>智能选股中心（两级漏斗流水线 · 市值 ≥ $50 亿）</h1>
          <div className="metric-label">
            主视图统一采用实测冠军策略：Step 1 找月线好股进候选池 → Step 2 抓首次金叉与过热后回踩买点
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button
            className={`btn ${activeTab === 'champion_pipeline' ? 'btn-primary' : ''}`}
            onClick={() => setActiveTab('champion_pipeline')}
          >
            <Trophy size={14} /> 月线趋势两级选股（好股池 → 买点）
          </button>
          <button
            className={`btn ${activeTab === 'custom_lab' ? 'btn-primary' : ''}`}
            onClick={() => setActiveTab('custom_lab')}
          >
            <FlaskConical size={14} /> 自定义组合选股 & 公式实验室
          </button>
        </div>
      </div>

      {msg && <div className="toast">{msg}</div>}

      {activeTab === 'champion_pipeline' ? (
        <>
          {/* Unified Champion Control Bar */}
          <div className="card" style={{ borderColor: 'rgba(16,185,129,0.45)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 10 }}>
              <div>
                <h2 style={{ margin: '0 0 4px', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span>标普500 + 纳指100 · 冠军版两级选股引擎</span>
                  {mtScan && (
                    <span
                      className={`badge ${
                        macroRegime === 'bull'
                          ? 'badge-green'
                          : macroRegime === 'neutral'
                            ? 'badge-amber'
                            : 'badge-red'
                      }`}
                    >
                      {macroRegime === 'bull'
                        ? `SPY $${mtScan.spy_close} > MA50 ($${mtScan.spy_ma50}) ≥ MA200 ($${mtScan.spy_ma200}) · 严格牛市满仓(1.0x)`
                        : macroRegime === 'neutral'
                          ? `SPY $${mtScan.spy_close} · MA50 $${mtScan.spy_ma50} · MA200 $${mtScan.spy_ma200} · 中性震荡禁B级，A级缩仓(0.75x)`
                          : `SPY $${mtScan.spy_close} ≤ MA200 ($${mtScan.spy_ma200}) · 熊市防御禁B级，仅A级半仓(0.5x)`}
                    </span>
                  )}
                </h2>
                <div className="metric-label">
                  {mtScan?.strategy_rules_summary ||
                    '三轨冠军引擎（15年实测 CAGR +15.39% · MaxDD -19.50% · Sharpe 1.08）：严格3档牛熊 + 三层敏感风控(90/70/50%) → Base(金叉/回踩) + B1(布林收口突破) + O1(OBOS超卖反弹)'}
                  {mtSync?.synced_at ? ` · 上次同步自选池: ${String(mtSync.synced_at).slice(0, 16).replace('T', ' ')} UTC` : ''}
                </div>
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <select
                  value={mtLookback}
                  onChange={(e) => setMtLookback(Number(e.target.value))}
                  style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '6px 10px', borderRadius: 8, fontSize: 12 }}
                >
                  <option value={5}>金叉窗口：近 5 个交易日</option>
                  <option value={10}>金叉窗口：近 10 个交易日</option>
                </select>
                <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
                  A级4流派门槛
                  <input
                    type="number"
                    step="0.2"
                    min="0"
                    max="4"
                    value={mtMinComposite}
                    onChange={(e) => setMtMinComposite(Number(e.target.value))}
                    style={{ width: 64, padding: '4px 6px', fontSize: 12 }}
                  />
                </label>
                <label
                  style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, cursor: 'pointer' }}
                  title="仅在严格牛市 (SPY > MA50 且 MA50 ≥ MA200) 放行 B级(M4)；中性震荡与熊市均会自动屏蔽"
                >
                  <input
                    type="checkbox"
                    checked={mtAllowM4}
                    disabled={Boolean(mtScan && macroRegime !== 'bull')}
                    onChange={(e) => setMtAllowM4(e.target.checked)}
                  />
                  牛市含 B 级(M4){mtScan && macroRegime !== 'bull' ? ' (非严格牛市已自动锁定屏蔽)' : ''}
                </label>
                <button className="btn btn-primary" disabled={mtLoading} onClick={() => runMonthlyTrend(false)}>
                  <RefreshCw size={14} /> {mtLoading ? '正在全扫 500+ 成分股...' : '一键全扫标普500+纳指100（好股池 + 买点）'}
                </button>
                <button className="btn" disabled={mtLoading} onClick={handleSyncAutoUniverse}>
                  <Plus size={14} /> 同步好股池到自选
                </button>
              </div>
            </div>

            {mtScan?.macro_warning && (
              <div className="metric-label" style={{ color: '#fbbf24', marginBottom: 8 }}>
                ⚠️ {mtScan.macro_warning}
              </div>
            )}

            {mtScan?.market_risk && (
              <div
                style={{
                  padding: '8px 10px',
                  borderRadius: 8,
                  background: 'var(--bg-elevated)',
                  border: '1px solid var(--border)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span
                      className={`badge ${
                        (mtScan.effective_max_exposure_pct ?? 0.7) >= 0.85
                          ? 'badge-green'
                          : (mtScan.effective_max_exposure_pct ?? 0.7) <= 0.5
                            ? 'badge-red'
                            : 'badge-amber'
                      }`}
                    >
                      动态仓位上限: {((mtScan.effective_max_exposure_pct ?? 0.7) * 100).toFixed(0)}%
                    </span>
                    <span className="badge badge-blue">
                      启用买点轨: {allowedTracks.join(' + ')}
                    </span>
                    <span className="badge badge-blue">
                      大周期: {mtScan.macro_macd_timeframe === 'weekly' ? '周线 MACD' : '月线 MACD'}
                      {(mtScan.min_pattern_winrate_score ?? 0) > 0 ? ` · 胜率分≥${mtScan.min_pattern_winrate_score}` : ''}
                    </span>
                    {mtScan.market_temperature?.temp_label && (
                      <span className="badge badge-blue">
                        ETF温度计: {mtScan.market_temperature.temp_label}
                      </span>
                    )}
                    {mtScan.slot_budget && (
                      <span className="badge badge-blue">
                        持仓名额: {mtScan.slot_budget.open_positions_count} / {mtScan.slot_budget.max_positions}
                      </span>
                    )}
                    <span
                      className={`badge ${
                        mtScan.market_risk.level === 'low'
                          ? 'badge-green'
                          : mtScan.market_risk.level === 'high'
                            ? 'badge-red'
                            : 'badge-amber'
                      }`}
                    >
                      大盘敏感风险:{' '}
                      {mtScan.market_risk.level === 'low'
                        ? '低风险'
                        : mtScan.market_risk.level === 'high'
                          ? '高危警报'
                          : '警戒升温'}
                    </span>
                    <span className="metric-label" style={{ fontSize: 11.5 }}>
                      {mtScan.market_risk.vix_close != null ? `VIX ${mtScan.market_risk.vix_close} · ` : ''}
                      MA20宽度 {((mtScan.market_risk.breadth_above_ma20_pct ?? 1) * 100).toFixed(0)}% ·{' '}
                      10日派发日 {mtScan.market_risk.distribution_days_10d ?? 0} 天 ·{' '}
                      SPY 20日回撤 {((mtScan.market_risk.spy_dd_20d ?? 0) * 100).toFixed(1)}%
                    </span>
                  </div>
                  {mtScan.idle_cash_summary?.guidance && (
                    <span className="metric-label" style={{ fontSize: 11.5, color: '#93c5fd' }}>
                      {mtScan.idle_cash_summary.guidance}
                    </span>
                  )}
                </div>

                {((mtScan.market_risk.alerts || []).length > 0 || (mtScan.sector_risk?.alerts || []).length > 0) && (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 5 }}>
                    {(mtScan.market_risk.alerts || []).map((al: string) => (
                      <span
                        key={`mkt-${al}`}
                        className={`badge ${mtScan.market_risk.level === 'high' ? 'badge-red' : 'badge-amber'}`}
                        style={{ fontSize: 11 }}
                      >
                        大盘: {al}
                      </span>
                    ))}
                    {(mtScan.sector_risk?.alerts || []).slice(0, 5).map((al: string) => (
                      <span key={`sec-${al}`} className="badge badge-amber" style={{ fontSize: 11 }}>
                        {al}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          {mtScan && ((mtScan.holdings_health || []).length > 0 || (mtScan.replacement_suggestions || []).length > 0) && (
            <div className="card" style={{ borderColor: (mtScan.replacement_suggestions || []).length > 0 ? 'rgba(245,158,11,0.4)' : undefined }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, flexWrap: 'wrap', gap: 8 }}>
                <div>
                  <h3 style={{ margin: 0 }}>当前持仓性价比评估与优胜劣汰建议（人工确认）</h3>
                  <div className="metric-label">
                    结合趋势、20日超额、个股/行业风险与 ETF 温度计动态评估持仓强弱；所有剔除与替换均需人工确认执行
                  </div>
                </div>
                {mtScan.slot_budget && (
                  <span className="badge badge-blue">
                    剩余可开仓位: {mtScan.slot_budget.remaining_slots} 席
                  </span>
                )}
              </div>

              {(mtScan.replacement_suggestions || []).length > 0 && (
                <div style={{ display: 'grid', gap: 8, marginBottom: 12 }}>
                  {mtScan.replacement_suggestions.map((rep: any) => (
                    <div
                      key={`${rep.sell_symbol}-${rep.buy_symbol}`}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        flexWrap: 'wrap',
                        gap: 10,
                        padding: '10px 12px',
                        borderRadius: 8,
                        background: 'rgba(245,158,11,0.08)',
                        border: '1px solid rgba(245,158,11,0.28)',
                      }}
                    >
                      <div style={{ fontSize: 12.5 }}>
                        <div>
                          <span className="badge badge-red">弱势剔除: {rep.sell_symbol} ({rep.sell_health_score}分)</span>
                          <span style={{ margin: '0 8px' }}>→</span>
                          <span className="badge badge-green">高性价比替换: {rep.buy_symbol} ({rep.buy_opportunity_score}分 · 领先 +{rep.score_spread}分)</span>
                        </div>
                        <div className="metric-label" style={{ marginTop: 4 }}>
                          剔除原因: {(rep.sell_reasons || []).join(' · ') || '性价比偏弱'} | {rep.thermometer_note}
                        </div>
                      </div>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        <button
                          className="btn btn-danger"
                          style={{ padding: '5px 10px', fontSize: 11.5 }}
                          disabled={mtLoading}
                          onClick={() => handleConfirmReplaceClose(rep.sell_symbol, rep.buy_symbol)}
                        >
                          确认剔除 {rep.sell_symbol}
                        </button>
                        {(() => {
                          const buyUpper = String(rep.buy_symbol || '').toUpperCase();
                          if (heldSymbols.has(buyUpper)) {
                            return (
                              <button
                                className="btn"
                                style={{ padding: '5px 10px', fontSize: 11.5 }}
                                onClick={() => onOpenExecution?.(rep.buy_symbol)}
                              >
                                已持仓 · 查看 →
                              </button>
                            );
                          }
                          if (pendingSymbols.has(buyUpper) || enqueuedSyms[buyUpper]) {
                            return (
                              <button
                                className="btn btn-success"
                                style={{ padding: '5px 10px', fontSize: 11.5 }}
                                onClick={() => onOpenExecution?.(rep.buy_symbol)}
                              >
                                已入队列 · 去审批 →
                              </button>
                            );
                          }
                          return (
                            <button
                              className="btn btn-primary"
                              style={{ padding: '5px 10px', fontSize: 11.5 }}
                              disabled={mtLoading}
                              onClick={() => handleEnqueueMt(rep.buy_symbol)}
                            >
                              <Send size={12} /> 送入 {rep.buy_symbol} 入队列
                            </button>
                          );
                        })()}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {(mtScan.holdings_health || []).length > 0 && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                  {mtScan.holdings_health.map((h: any) => (
                    <div
                      key={h.symbol}
                      style={{
                        padding: '6px 10px',
                        borderRadius: 6,
                        border: '1px solid var(--border)',
                        fontSize: 12,
                        background: h.is_weak ? 'rgba(239,68,68,0.06)' : 'rgba(16,185,129,0.05)',
                      }}
                    >
                      <b>{h.symbol}</b>{' '}
                      <span className={`badge ${h.is_weak ? 'badge-red' : 'badge-green'}`} style={{ fontSize: 10 }}>
                        {h.health_score}分{h.is_weak ? ' · 走弱' : ' · 稳健'}
                      </span>{' '}
                      <span className="metric-label">
                        浮盈 {(h.pnl_pct * 100).toFixed(1)}% · 20日超额 {(h.rs_20d_vs_spy * 100).toFixed(1)}%
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Step 1: Good Stocks Candidate Pool */}
          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 10 }}>
              <div>
                <h2 style={{ margin: '0 0 4px' }}>
                  Step 1 · 月线趋势 + 4 流派好股候选池 ({goodStocks.length} 只)
                </h2>
                <div className="metric-label">
                  先找好股票：全量标普500+纳指100 通过月线 MACD 趋势 + 日线 MA20&gt;MA50 多头结构 + 4 流派门禁的优质标的池
                </div>
              </div>
              {goodStocks.length > 0 && (
                <button
                  className="btn btn-success"
                  onClick={() => addToMainPool(goodStocks.map((g: any) => ({ symbol: g.symbol, asset_type: 'stock' as const })))}
                >
                  <Plus size={14} /> 批量加入自选股票池
                </button>
              )}
            </div>

            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>标的 / 行业市值</th>
                    <th>月线级别 / 6M相对SPY</th>
                    <th>现价 / 距 MA20</th>
                    <th>4 流派打分 (趋/价/事/风)</th>
                    <th>综合分</th>
                    <th>当前择时状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {goodStocks.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="metric-label">
                        暂无好股候选池数据，请点击上方「一键全扫标普500+纳指100（好股池 + 买点）」。
                      </td>
                    </tr>
                  ) : (
                    goodStocks.map((g: any) => {
                      const alreadyIn = Boolean(config?.universe.stocks.includes(g.symbol)) || Boolean(g.in_user_pool);
                      const statusBadge =
                        g.timing_status === 'buy_delayed_pullback'
                          ? { cls: 'badge-green', txt: '🏆 过热回踩买点' }
                          : g.timing_status === 'buy_bb_breakout'
                            ? { cls: 'badge-green', txt: '🚀 B1 布林突破' }
                            : g.timing_status === 'buy_obos_oversold'
                              ? { cls: 'badge-green', txt: '💎 O1 超卖反弹' }
                              : g.timing_status === 'buy_golden_cross'
                                ? { cls: 'badge-green', txt: '🟢 金叉可买' }
                                : g.timing_status === 'watch_overheated'
                                  ? { cls: 'badge-amber', txt: '🟡 过热待回踩' }
                                  : { cls: 'badge-blue', txt: '多头趋势盯盘' };
                      return (
                        <tr key={g.symbol} onDoubleClick={() => onOpenChart(g.symbol)} title="双击看 K 线">
                          <td>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                              <b style={{ cursor: 'pointer', color: '#60a5fa' }} onClick={() => onOpenChart(g.symbol)}>
                                {g.symbol}
                              </b>
                              <span className="metric-label" style={{ fontSize: 11 }}>{g.name}</span>
                            </div>
                            <div className="metric-label" style={{ fontSize: 11 }}>
                              {g.sector || '-'} · ${g.market_cap_b}B · 日均${g.adv_usd_m}M
                            </div>
                          </td>
                          <td>
                            <span className={`badge ${g.monthly_grade === 'A_M3' ? 'badge-green' : 'badge-purple'}`}>
                              {g.monthly_label}
                            </span>
                            <div className="metric-label" style={{ fontSize: 11, marginTop: 3 }}>
                              6M相对SPY {(Number(g.rs_6m_pct || 0) * 100).toFixed(1)}%
                            </div>
                          </td>
                          <td>
                            <b>${g.close}</b>
                            <div className="metric-label" style={{ fontSize: 11 }}>
                              距 MA20 {(Number(g.dist_to_ma20_pct || 0) * 100).toFixed(1)}%
                            </div>
                          </td>
                          <td style={{ fontSize: 12 }}>
                            {g.agent_scores
                              ? `${g.agent_scores.trend_momentum} / ${g.agent_scores.value_fundamental} / ${g.agent_scores.event_catalyst} / ${g.agent_scores.risk_contrarian}`
                              : '-'}
                          </td>
                          <td>
                            <b className={(g.agent_composite_score ?? 0) >= 1.5 ? 'pos' : 'warn'}>
                              {(g.agent_composite_score ?? 0).toFixed(2)}
                            </b>
                          </td>
                          <td>
                            <span className={`badge ${statusBadge.cls}`}>{statusBadge.txt}</span>
                          </td>
                          <td>
                            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                              <button className="btn" style={{ padding: '4px 8px', fontSize: 11 }} onClick={() => onOpenChart(g.symbol)}>
                                <CandlestickChart size={12} /> K线
                              </button>
                              {onOpenPattern && (
                                <button
                                  className="btn"
                                  style={{ padding: '4px 8px', fontSize: 11 }}
                                  onClick={() => onOpenPattern(g.symbol)}
                                  title="跳转到相似 K 线实验室对比胜率与仓位建议"
                                >
                                  <LineChart size={12} /> 相似胜率
                                </button>
                              )}
                              <button
                                className={`btn ${alreadyIn ? '' : 'btn-success'}`}
                                disabled={alreadyIn}
                                style={{ padding: '4px 8px', fontSize: 11 }}
                                onClick={() => addToMainPool([{ symbol: g.symbol, asset_type: 'stock' }])}
                              >
                                {alreadyIn ? '已在池中' : '+ 入池'}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {/* Step 2: Actionable Entries (Three-Track Fusion: Base + B1 + O1) & Overheated Watchlist */}
          <div className="card" style={{ borderColor: 'rgba(6,182,212,0.4)' }}>
            <h2 style={{ margin: '0 0 6px' }}>Step 2 · 三轨融合可执行买点 (Base + B1 + O1) & 过热待回踩盯盘</h2>
            <div className="metric-label" style={{ marginBottom: 14 }}>
              统一配备 2×ATR 初始止损、+2R 移至保本、MA20 下穿 MA50 死叉离场；融合 Base(金叉/回踩) + B1(布林收口放量突破) + O1(OBOS超卖黄金坑) 三类互补买点
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              <div>
                <h3 style={{ margin: '0 0 8px', fontSize: 14, color: '#22d3ee' }}>
                  🏆 冠军买点 · 过热金叉后回踩 MA20 ({delayedPullbacks.length} 只)
                  {!allowedTracks.includes('Base') && (
                    <span className="badge badge-amber" style={{ marginLeft: 8, fontSize: 11 }}>
                      当前{macroRegime === 'bear' ? '熊市' : '震荡市'}已自动屏蔽 Base 轨
                    </span>
                  )}
                </h3>
                {renderMatchTable(
                  delayedPullbacks,
                  !allowedTracks.includes('Base')
                    ? `当前处于${macroRegime === 'bear' ? '熊市' : '中性震荡'}，已自动屏蔽负期望 Base 轨`
                    : '今日暂无过热金叉后回踩到位标的（近 35 日内曾过热金叉且今日回踩 MA20 企稳时自动出现）',
                  'buy',
                )}
              </div>

              <div>
                <h3 style={{ margin: '0 0 8px', fontSize: 14, color: '#a78bfa' }}>
                  🚀 B1 轨 · 布林收口放量突破 20 日新高 ({bbBreakouts.length} 只 · 抗熊市高盈亏比)
                  {!allowedTracks.includes('B1') && (
                    <span className="badge badge-red" style={{ marginLeft: 8, fontSize: 11 }}>
                      当前熊市已自动屏蔽 B1 轨
                    </span>
                  )}
                </h3>
                {renderMatchTable(
                  bbBreakouts,
                  !allowedTracks.includes('B1')
                    ? '当前处于熊市 (SPY ≤ MA200)，已自动屏蔽熊市假突破 B1 轨，仅放行 O1 超卖反弹'
                    : '今日暂无满足「A级M3 + Close>MA50 + 布林收口(≤120日40%分位) + 放量突破20日新高」的标的',
                  'buy',
                )}
              </div>

              <div>
                <h3 style={{ margin: '0 0 8px', fontSize: 14, color: '#38bdf8' }}>
                  💎 O1 轨 · OBOS 上穿 20 超卖反弹黄金坑 ({obosOversolds.length} 只 · 深跌拐头买点)
                </h3>
                {renderMatchTable(
                  obosOversolds,
                  '今日暂无满足「A级M3 + OBOS上穿20超卖区 + Close>MA10」的黄金坑反弹标的',
                  'buy',
                )}
              </div>

              <div>
                <h3 style={{ margin: '0 0 8px', fontSize: 14, color: '#34d399' }}>
                  🟢 即刻可买 · 首次 MA20/50 金叉 ({goldenCrosses.length} 只)
                  {!allowedTracks.includes('Base') && (
                    <span className="badge badge-amber" style={{ marginLeft: 8, fontSize: 11 }}>
                      当前{macroRegime === 'bear' ? '熊市' : '震荡市'}已自动屏蔽 Base 轨
                    </span>
                  )}
                </h3>
                {renderMatchTable(
                  goldenCrosses,
                  !allowedTracks.includes('Base')
                    ? `当前处于${macroRegime === 'bear' ? '熊市' : '中性震荡'}，已自动屏蔽负期望 Base 轨`
                    : `近 ${mtScan?.lookback_days ?? mtLookback} 个交易日暂无健康乖离的首次金叉标的`,
                  'buy',
                )}
              </div>

              <div>
                <h3 style={{ margin: '0 0 8px', fontSize: 14, color: '#fbbf24' }}>
                  🟡 过热待回踩盯盘清单 ({overheatedWatch.length} 只 · 暂不追高)
                </h3>
                {renderMatchTable(
                  overheatedWatch,
                  '当前暂无过热待回踩盯盘标的',
                  'watch',
                )}
              </div>
            </div>
          </div>
        </>
      ) : (
        <>
          {/* Tab 2: Custom Combinatorial Screener & Formula Lab */}
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, flexWrap: 'wrap' }}>
            <button className="btn" onClick={() => setShowEditor((v) => !v)}>
              <Code2 size={14} /> {showEditor ? '收起自定义指标导入器' : '导入/编写自定义指标公式'}
            </button>
            <button className="btn btn-primary" disabled={screening} onClick={runScreen}>
              <Filter size={14} /> {screening ? '正在组合筛选...' : '开始组合选股'}
            </button>
          </div>

          {showEditor && (
            <div className="card" style={{ borderColor: 'var(--accent)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 8 }}>
                <h2 style={{ margin: 0 }}>自定义指标代码导入器（AST 安全校验 · 支持富途/TradingView 风格公式与副图绘图）</h2>
                <label className="btn" style={{ cursor: 'pointer' }}>
                  <Upload size={14} /> 上传 .py 文件
                  <input type="file" accept=".py,.txt" style={{ display: 'none' }} onChange={handleFileUpload} />
                </label>
              </div>

              <div className="form-grid" style={{ marginBottom: 10 }}>
                <div className="field">
                  <label>指标 ID（英文/下划线）</label>
                  <input value={indId} onChange={(e) => setIndId(e.target.value)} />
                </div>
                <div className="field">
                  <label>指标显示名称</label>
                  <input value={indName} onChange={(e) => setIndName(e.target.value)} />
                </div>
                <div className="field">
                  <label>用途说明</label>
                  <input value={indDesc} onChange={(e) => setIndDesc(e.target.value)} />
                </div>
              </div>

              <div className="field" style={{ marginBottom: 10 }}>
                <label>指标公式代码（必须定义 def compute(df): 并返回 signal / metrics / plots）</label>
                <textarea
                  rows={12}
                  value={indCode}
                  onChange={(e) => setIndCode(e.target.value)}
                  style={{ fontFamily: 'Consolas, Menlo, monospace', fontSize: 12, lineHeight: 1.5 }}
                />
              </div>

              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
                <button className="btn" onClick={handlePreviewCode}>
                  <Play size={14} /> 试运行校验 (AAPL)
                </button>
                <button className="btn btn-primary" onClick={handleSaveIndicator}>
                  <CheckCircle2 size={14} /> 校验并保存导入
                </button>
              </div>

              {editorErr && (
                <div className="toast" style={{ borderColor: 'var(--red)', background: 'rgba(239,68,68,0.14)', color: '#fca5a5' }}>
                  {editorErr}
                </div>
              )}
              {previewRes && (
                <div className="toast" style={{ borderColor: 'var(--green)', background: 'rgba(16,185,129,0.14)', color: '#6ee7b7' }}>
                  试运行通过！AAPL 信号：<b>{previewRes.signal.toUpperCase()}</b> · 理由：{previewRes.reason} · 副图绘图线条数：{previewRes.plots?.length || 0}
                </div>
              )}

              <div style={{ marginTop: 12 }}>
                <div className="metric-label" style={{ marginBottom: 6 }}>已导入的自定义指标 ({customIndicators.length})：</div>
                <div className="tag-list">
                  {customIndicators.map((c) => (
                    <span className="tag" key={c.id} style={{ padding: '5px 10px' }}>
                      <b
                        style={{ cursor: 'pointer', color: '#93c5fd' }}
                        onClick={() => {
                          setIndId(c.id);
                          setIndName(c.name);
                          setIndDesc(c.description || '');
                          setIndCode(c.code || '');
                        }}
                        title="点击加载到编辑器修改"
                      >
                        {c.name} ({c.id})
                      </b>
                      <button onClick={() => handleDeleteIndicator(c.id)} title="删除指标">
                        <Trash2 size={12} />
                      </button>
                    </span>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* Champion Screening Defaults synced with strategy_config */}
          <div className="card" style={{ borderColor: 'rgba(16,185,129,0.4)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 10 }}>
              <div>
                <h2 style={{ margin: '0 0 4px' }}>0. 全局默认选股条件（选股阶段动态从宽，入队时由风控把门）</h2>
                <div className="metric-label">
                  配置三轨买点组合、月线/周线 MACD 大周期与相似 K 线胜率门槛；点击右侧按钮保存为全局默认
                </div>
              </div>
              <button className="btn btn-primary" disabled={screening || !config} onClick={handleSaveLabConfig}>
                保存为默认选股条件
              </button>
            </div>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center', marginBottom: 12 }}>
              {(
                [
                  { id: 'Base', label: 'Base 轨 · 金叉 & 回踩' },
                  { id: 'B1', label: 'B1 轨 · 布林收口突破' },
                  { id: 'O1', label: 'O1 轨 · OBOS 超卖反弹' },
                ] as const
              ).map((item) => {
                const active = trackDraft.enabled_tracks.includes(item.id);
                return (
                  <label
                    key={item.id}
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 6,
                      padding: '5px 10px',
                      borderRadius: 8,
                      cursor: 'pointer',
                      fontSize: 12.5,
                      background: active ? 'rgba(16,185,129,0.16)' : 'var(--bg-elevated)',
                      border: `1px solid ${active ? '#10b981' : 'var(--border)'}`,
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={active}
                      onChange={() => {
                        const next = active
                          ? trackDraft.enabled_tracks.filter((t) => t !== item.id)
                          : [...trackDraft.enabled_tracks, item.id];
                        if (next.length > 0) setTrackDraft({ ...trackDraft, enabled_tracks: next });
                      }}
                    />
                    <b>{item.id}</b>
                    <span className="metric-label" style={{ fontSize: 11.5 }}>{item.label.split(' · ')[1]}</span>
                  </label>
                );
              })}
            </div>

            <div className="form-grid">
              <div className="field">
                <label>大周期 MACD 趋势过滤器</label>
                <select
                  value={trackDraft.macro_macd_timeframe}
                  onChange={(e) =>
                    setTrackDraft({ ...trackDraft, macro_macd_timeframe: e.target.value as 'monthly' | 'weekly' })
                  }
                >
                  <option value="monthly">月线 MACD（高胜率稳健）</option>
                  <option value="weekly">周线 MACD（更早启动/低回撤）</option>
                </select>
              </div>
              <div className="field">
                <label>相似 K 线胜率评分门槛 (0–100)</label>
                <select
                  value={String(trackDraft.min_pattern_winrate_score)}
                  onChange={(e) =>
                    setTrackDraft({ ...trackDraft, min_pattern_winrate_score: Number(e.target.value) })
                  }
                >
                  <option value="0">0 分（宽松：仅打分不拦截）</option>
                  <option value="45">45 分（B级及以上）</option>
                  <option value="60">60 分（A级及以上）</option>
                  <option value="75">75 分（仅 S级）</option>
                </select>
              </div>
              <div className="field">
                <label>宏观 3 档轨道门禁</label>
                <select
                  value={String(trackDraft.enforce_macro_track_gating)}
                  onChange={(e) =>
                    setTrackDraft({ ...trackDraft, enforce_macro_track_gating: e.target.value === 'true' })
                  }
                >
                  <option value="true">开启（推荐：自动防熊市追高）</option>
                  <option value="false">关闭（宽松自由组合）</option>
                </select>
              </div>
            </div>
          </div>

          {/* Combinatorial Screener Controls */}
          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 12 }}>
              <h2 style={{ margin: 0 }}>1. 组合选股条件配置（实验模式）</h2>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                <button className="btn btn-success" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => applyPreset('daily')}>
                  每日标准波段 (推荐)
                </button>
                <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => applyPreset('strict')}>
                  严选高胜率
                </button>
                <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => applyPreset('explore')}>
                  宽松探索
                </button>
              </div>
            </div>
            <div className="form-grid" style={{ marginBottom: 14 }}>
              <div className="field">
                <label>扫描股票池范围</label>
                <select value={scope} onChange={(e) => setScope(e.target.value as any)}>
                  <option value="nasdaq100_sp500_core">纳指100 + 标普500 核心高流动性池 (150+ 只)</option>
                  <option value="broad_market">精选美股龙头池 (60 只极速模式)</option>
                  <option value="current_universe">仅当前自选股票池</option>
                </select>
              </div>
              <div className="field">
                <label>个股最低市值 (亿美元，50 = $5B)</label>
                <input type="number" step="10" value={minCapYi} onChange={(e) => setMinCapYi(Number(e.target.value))} />
              </div>
              <div className="field">
                <label>20日日均成交额门槛 (百万美元)</label>
                <input type="number" value={minDollarVolM} onChange={(e) => setMinDollarVolM(Number(e.target.value))} />
              </div>
              <div className="field">
                <label>纳入高流动性 ETF</label>
                <select value={String(includeEtfs)} onChange={(e) => setIncludeEtfs(e.target.value === 'true')}>
                  <option value="true">是 (ETF 自动豁免市值限制)</option>
                  <option value="false">仅个股</option>
                </select>
              </div>
            </div>

            <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', marginBottom: 14, fontSize: 13 }}>
              <label style={{ cursor: 'pointer' }}>
                <input type="checkbox" checked={requireAboveEma50} onChange={(e) => setRequireAboveEma50(e.target.checked)} /> 收盘站稳 EMA50 上方
              </label>
              <label style={{ cursor: 'pointer' }}>
                <input type="checkbox" checked={requirePatternPass} onChange={(e) => setRequirePatternPass(e.target.checked)} /> 历史相似 K 线胜率达标 (硬门禁)
              </label>
              <label style={{ cursor: 'pointer' }}>
                <input type="checkbox" checked={excludeVetoed} onChange={(e) => setExcludeVetoed(e.target.checked)} /> 排除风控一票否决标的（选股阶段建议关闭，留到送入执行队列时把门）
              </label>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 14, padding: '10px 12px', background: 'var(--bg-elevated)', borderRadius: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                <span className="metric-label">必中动态规则：</span>
                {(config?.dynamic_rules.rules || []).map((r) => {
                  const on = selectedRuleIds.includes(r.id);
                  const macroRegime: 'bull' | 'neutral' | 'bear' =
    mtScan?.macro_regime || (mtScan?.spy_above_ma200 ? 'bull' : 'bear');

  return (
                    <button
                      key={r.id}
                      onClick={() =>
                        setSelectedRuleIds((prev) => (prev.includes(r.id) ? prev.filter((x) => x !== r.id) : [...prev, r.id]))
                      }
                      style={{
                        padding: '3px 9px',
                        borderRadius: 6,
                        fontSize: 12,
                        cursor: 'pointer',
                        border: `1px solid ${on ? '#8b5cf6' : 'var(--border)'}`,
                        background: on ? 'rgba(139,92,246,0.22)' : 'transparent',
                        color: on ? '#c4b5fd' : 'var(--text-muted)',
                      }}
                    >
                      {on ? '✓ ' : '+ '}
                      {r.name}
                    </button>
                  );
                })}
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                <span className="metric-label">自定义指标发出 BUY 信号：</span>
                {customIndicators.length === 0 ? (
                  <span className="metric-label">暂无，可点击右上角导入</span>
                ) : (
                  customIndicators.map((c) => {
                    const on = selectedCustomIds.includes(c.id);
                    const macroRegime: 'bull' | 'neutral' | 'bear' =
    mtScan?.macro_regime || (mtScan?.spy_above_ma200 ? 'bull' : 'bear');

  return (
                      <button
                        key={c.id}
                        onClick={() =>
                          setSelectedCustomIds((prev) => (prev.includes(c.id) ? prev.filter((x) => x !== c.id) : [...prev, c.id]))
                        }
                        style={{
                          padding: '3px 9px',
                          borderRadius: 6,
                          fontSize: 12,
                          cursor: 'pointer',
                          border: `1px solid ${on ? '#10b981' : 'var(--border)'}`,
                          background: on ? 'rgba(16,185,129,0.22)' : 'transparent',
                          color: on ? '#6ee7b7' : 'var(--text-muted)',
                        }}
                      >
                        {on ? '✓ ' : '+ '}
                        {c.name}
                      </button>
                    );
                  })
                )}
              </div>
            </div>

            <div className="form-grid">
              <div className="field">
                <label>趋势动量流派最低分 (-5~5)</label>
                <input type="number" step="0.5" value={minTrend} onChange={(e) => setMinTrend(Number(e.target.value))} />
              </div>
              <div className="field">
                <label>价值基本面/ETF 最低分 (-5~5)</label>
                <input type="number" step="0.5" value={minValue} onChange={(e) => setMinValue(Number(e.target.value))} />
              </div>
              <div className="field">
                <label>事件催化流派最低分 (-5~5)</label>
                <input type="number" step="0.5" value={minEvent} onChange={(e) => setMinEvent(Number(e.target.value))} />
              </div>
              <div className="field">
                <label>风控逆向流派最低分 (-5~5)</label>
                <input type="number" step="0.5" value={minRisk} onChange={(e) => setMinRisk(Number(e.target.value))} />
              </div>
              <div className="field">
                <label>4 流派综合分最低门槛</label>
                <input type="number" step="0.2" value={minComposite} onChange={(e) => setMinComposite(Number(e.target.value))} />
              </div>
            </div>
          </div>

          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 10 }}>
              <h2 style={{ margin: 0 }}>2. 候选股票池结果 ({candidates.length} 只)</h2>
              {candidates.length > 0 && (
                <button
                  className="btn btn-success"
                  onClick={() => addToMainPool(candidates.map((c: any) => ({ symbol: c.symbol, asset_type: c.asset_type })))}
                >
                  <Plus size={14} /> 批量全部加入自选股票池
                </button>
              )}
            </div>

            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>标的 / 公司全称</th>
                    <th>市值 / 日均成交额</th>
                    <th>现价 / 形态</th>
                    <th>4 流派独立打分 (趋/价/事/风)</th>
                    <th>综合分</th>
                    <th>动态规则 & 自定义信号</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {candidates.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="metric-label">
                        暂无候选股结果，调整上方组合条件后点击「开始组合选股」。
                      </td>
                    </tr>
                  ) : (
                    candidates.map((c: any) => {
                      const alreadyIn =
                        Boolean(config?.universe.stocks.includes(c.symbol)) || Boolean(config?.universe.etfs.includes(c.symbol));
                      const macroRegime: 'bull' | 'neutral' | 'bear' =
    mtScan?.macro_regime || (mtScan?.spy_above_ma200 ? 'bull' : 'bear');

  return (
                        <tr key={c.symbol} onDoubleClick={() => onOpenChart(c.symbol)} title="双击看 K 线">
                          <td>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                              <b>{c.symbol}</b>
                              <span className={`badge ${c.asset_type === 'etf' ? 'badge-purple' : 'badge-blue'}`}>
                                {c.asset_type.toUpperCase()}
                              </span>
                            </div>
                            <div className="metric-label" style={{ fontSize: 11 }}>{c.name} · {c.sector}</div>
                          </td>
                          <td>
                            <div>{c.market_cap_b ? `$${c.market_cap_b}B` : 'ETF 豁免'}</div>
                            <div className="metric-label" style={{ fontSize: 11 }}>${c.avg_dollar_volume_m}M/日</div>
                          </td>
                          <td>
                            <b>${c.close}</b>
                            <div className="metric-label" style={{ fontSize: 11 }}>
                              10日同型胜率 {(c.pattern_win_rate_10d * 100).toFixed(0)}%
                            </div>
                          </td>
                          <td style={{ fontSize: 12 }}>
                            {c.agent_scores.trend_momentum} / {c.agent_scores.value_fundamental} / {c.agent_scores.event_catalyst} / {c.agent_scores.risk_contrarian}
                          </td>
                          <td>
                            <b className={c.composite_score >= 1.5 ? 'pos' : 'warn'}>{c.composite_score.toFixed(2)}</b>
                          </td>
                          <td>
                            <div className="tag-list">
                              {(c.triggered_rules || []).map((rn: string, idx: number) => (
                                <span key={idx} className="badge badge-blue">{rn}</span>
                              ))}
                              {(c.custom_signals || []).map((cs: any) => (
                                <span
                                  key={cs.id}
                                  className={`badge ${cs.signal === 'buy' ? 'badge-green' : cs.signal === 'sell' ? 'badge-red' : 'badge-amber'}`}
                                  title={cs.reason}
                                >
                                  {cs.name}: {cs.signal.toUpperCase()}
                                </span>
                              ))}
                            </div>
                          </td>
                          <td>
                            <div style={{ display: 'flex', gap: 6 }}>
                              <button className="btn" style={{ padding: '4px 8px', fontSize: 12 }} onClick={() => onOpenChart(c.symbol)}>
                                <CandlestickChart size={12} /> K线
                              </button>
                              <button
                                className={`btn ${alreadyIn ? '' : 'btn-success'}`}
                                disabled={alreadyIn}
                                style={{ padding: '4px 8px', fontSize: 12 }}
                                onClick={() => addToMainPool([{ symbol: c.symbol, asset_type: c.asset_type }])}
                              >
                                {alreadyIn ? '已在池中' : '+ 入池'}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
};
