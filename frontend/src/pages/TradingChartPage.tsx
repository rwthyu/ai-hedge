import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  createChart,
  createSeriesMarkers,
  BaselineSeries,
  CandlestickSeries,
  LineSeries,
  LineType,
  HistogramSeries,
  ColorType,
  IChartApi,
  LogicalRange,
  SeriesMarker,
  Time,
} from 'lightweight-charts';
import { Search, Plus, Trash2, RefreshCw, PanelRightClose, PanelRightOpen, Code2, CandlestickChart, Newspaper, MessageSquare, ExternalLink, Sparkles, ChevronDown, ChevronUp } from 'lucide-react';
import { api, CouncilDecision, StrategyConfig } from '../services/api';

interface Props {
  config: StrategyConfig | null;
  initialSymbol?: string;
  onSaveConfig: (cfg: StrategyConfig) => Promise<void>;
}

type IntervalOpt = '15m' | '30m' | '1H' | '1D' | '1W' | '1M';

const INTERVALS: { value: IntervalOpt; label: string }[] = [
  { value: '15m', label: '15分' },
  { value: '30m', label: '30分' },
  { value: '1H', label: '1小时' },
  { value: '1D', label: '日K' },
  { value: '1W', label: '周K' },
  { value: '1M', label: '月K' },
];

type OverlayKey =
  | 'MONTHLY_TREND'
  | 'MA5'
  | 'MA10'
  | 'MA20'
  | 'MA50'
  | 'MA60'
  | 'MA120'
  | 'EMA20'
  | 'EMA50'
  | 'EMA200'
  | 'BOLL'
  | 'VWAP'
  | 'VOLUME';

type SubIndicatorKey = 'MACD' | 'OBOS' | 'RSI' | 'KDJ' | 'ADX' | 'ATR' | 'OBV' | 'CCI';

const OVERLAY_OPTIONS: { key: OverlayKey; label: string; color: string }[] = [
  { key: 'MONTHLY_TREND', label: '月线趋势买卖(B/S+止损)', color: '#10b981' },
  { key: 'MA5', label: 'MA5', color: '#e2e8f0' },
  { key: 'MA10', label: 'MA10', color: '#fde047' },
  { key: 'MA20', label: 'MA20', color: '#f59e0b' },
  { key: 'MA50', label: 'MA50', color: '#38bdf8' },
  { key: 'MA60', label: 'MA60', color: '#8b5cf6' },
  { key: 'MA120', label: 'MA120', color: '#f97316' },
  { key: 'EMA20', label: 'EMA20', color: '#34d399' },
  { key: 'EMA50', label: 'EMA50', color: '#38bdf8' },
  { key: 'EMA200', label: 'EMA200', color: '#ec4899' },
  { key: 'BOLL', label: 'BOLL布林带', color: '#60a5fa' },
  { key: 'VWAP', label: 'VWAP', color: '#fb7185' },
  { key: 'VOLUME', label: '成交量', color: '#94a3b8' },
];

const SUB_INDICATOR_OPTIONS: { key: SubIndicatorKey; label: string; subtitle: string }[] = [
  { key: 'MACD', label: 'MACD2双叉', subtitle: 'MACD2双叉 (12, 26, 9) · 红线 DIF / 白线 DEA / 四色能量柱（红涨蓝缩绿跌紫弹）· 零下二金 & KDJ双金叉' },
  { key: 'OBOS', label: '超卖超买', subtitle: '超卖超买 (55日趋势 + RSI21) · 趋势红强(>50)绿弱(<50) / 黄线RSI21红绿带 / 80超买·20超卖·信号标注' },
  { key: 'RSI', label: 'RSI(14)', subtitle: 'RSI (14) · 虚线 70 超买 / 30 超卖' },
  { key: 'KDJ', label: 'KDJ(9,3,3)', subtitle: 'KDJ (9, 3, 3) · 蓝 K / 橙 D / 紫 J' },
  { key: 'ADX', label: 'ADX(14)', subtitle: 'ADX (14) 趋势强度 · 虚线 25 强趋势阈值' },
  { key: 'ATR', label: 'ATR(14)', subtitle: 'ATR (14) 真实波动幅度（止损距离参考）' },
  { key: 'OBV', label: 'OBV', subtitle: 'OBV 能量潮（量价背离监测）' },
  { key: 'CCI', label: 'CCI(20)', subtitle: 'CCI (20) 顺势指标 · 虚线 +100 / -100' },
];

const MiniIndexChart: React.FC<{
  indexData: any;
  intervalLabel: string;
  onDoubleSelect: (sym: string) => void;
}> = ({ indexData, intervalLabel, onDoubleSelect }) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const savedRangeRef = useRef<{ key: string; range: LogicalRange } | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !indexData?.candles?.length) return;

    let disposed = false;
    const ivKey = `${indexData.symbol}_${indexData.interval || '1D'}`;
    if (savedRangeRef.current?.key !== ivKey) {
      savedRangeRef.current = null;
    }

    const chart = createChart(el, {
      width: el.clientWidth,
      height: 145,
      layout: {
        background: { type: ColorType.Solid, color: '#121827' },
        textColor: '#93a4be',
        fontSize: 10,
      },
      grid: {
        vertLines: { color: '#1d273b' },
        horzLines: { color: '#1d273b' },
      },
      rightPriceScale: { borderColor: '#253047' },
      timeScale: { borderColor: '#253047', timeVisible: Boolean(indexData.is_intraday) },
    });

    const candles = indexData.candles;
    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: '#10b981',
      downColor: '#ef4444',
      borderVisible: false,
      wickUpColor: '#10b981',
      wickDownColor: '#ef4444',
    });
    const ma20Series = chart.addSeries(LineSeries, { color: '#f59e0b', lineWidth: 1 });
    const ma60Series = chart.addSeries(LineSeries, { color: '#8b5cf6', lineWidth: 1 });

    candleSeries.setData(
      candles.map((c: any) => ({
        time: c.time as Time,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      })),
    );
    ma20Series.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.ma20 })));
    ma60Series.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.ma60 })));

    const initialRange =
      (savedRangeRef.current?.key === ivKey ? savedRangeRef.current.range : null) ||
      ({
        from: Math.max(0, candles.length - 90),
        to: candles.length + 3,
      } as unknown as LogicalRange);
    try {
      chart.timeScale().setVisibleLogicalRange(initialRange);
    } catch {
      chart.timeScale().fitContent();
    }

    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (!disposed && range) {
        savedRangeRef.current = { key: ivKey, range };
      }
    });

    const onResize = () => {
      if (!disposed && el && el.clientWidth > 0) chart.applyOptions({ width: el.clientWidth });
    };
    window.addEventListener('resize', onResize);
    const ro = new ResizeObserver(() => onResize());
    ro.observe(el);
    return () => {
      disposed = true;
      ro.disconnect();
      window.removeEventListener('resize', onResize);
      chart.remove();
    };
  }, [indexData]);

  const isUp = (indexData?.change_pct ?? 0) >= 0;

  return (
    <div
      className="card"
      style={{ padding: '12px 14px', userSelect: 'none' }}
      onDoubleClick={() => onDoubleSelect(indexData.symbol)}
      title="双击转到下方主图放大查看"
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 6 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <b style={{ fontSize: 13 }}>{indexData.label}</b>
          <span className="badge badge-blue" style={{ fontSize: 10 }}>{intervalLabel}</span>
        </div>
        <div style={{ fontSize: 13 }}>
          <b>{indexData.last_close?.toLocaleString()}</b>{' '}
          <span className={isUp ? 'pos' : 'neg'} style={{ fontWeight: 600 }}>
            {isUp ? '+' : ''}
            {indexData.change_pct}%
          </span>
        </div>
      </div>
      <div ref={containerRef} style={{ width: '100%', height: 145 }} />
    </div>
  );
};

const formatLargeUsd = (val?: number | null): string => {
  if (val == null || !Number.isFinite(val)) return '--';
  if (val >= 1e12) return `$${(val / 1e12).toFixed(2)}T`;
  if (val >= 1e9) return `$${(val / 1e9).toFixed(2)}B`;
  if (val >= 1e6) return `$${(val / 1e6).toFixed(1)}M`;
  return `$${val.toLocaleString()}`;
};

const formatVolume = (val?: number | null): string => {
  if (val == null || !Number.isFinite(val)) return '--';
  if (val >= 1e9) return `${(val / 1e9).toFixed(2)}B`;
  if (val >= 1e6) return `${(val / 1e6).toFixed(2)}M`;
  if (val >= 1e3) return `${(val / 1e3).toFixed(1)}K`;
  return `${Math.round(val)}`;
};

const formatCandleTime = (t: unknown): string => {
  if (typeof t === 'number') {
    const d = new Date(t * 1000);
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  return typeof t === 'string' ? t : '';
};

const AGENT_SHORT_LABELS: Record<string, string> = {
  trend_momentum: '趋势',
  value_fundamental: '基本面',
  event_catalyst: '催化',
  risk_contrarian: '风控',
};

const AGENT_FULL_LABELS: Record<string, string> = {
  trend_momentum: '趋势动量派',
  value_fundamental: '价值基本面/ETF派',
  event_catalyst: '事件催化派',
  risk_contrarian: '首席风控逆向派',
};

const getCouncilAdvice = (d: CouncilDecision): { label: string; badgeClass: string; summary: string } => {
  if (d.consensus_label === 'vetoed' || d.veto_reason) {
    return {
      label: '一票否决·暂避',
      badgeClass: 'badge-red',
      summary: d.veto_reason || '风控触发一票否决，暂不介入',
    };
  }
  if (d.approved && d.consensus_label === 'strong_buy') {
    return {
      label: '强烈看好·可介入',
      badgeClass: 'badge-green',
      summary: `综合分 ${d.composite_score.toFixed(2)}，${d.bullish_count}/4 流派看多，结合日线买点择时介入`,
    };
  }
  if (d.approved) {
    return {
      label: '通过·可择时买入',
      badgeClass: 'badge-green',
      summary: `综合分 ${d.composite_score.toFixed(2)}，${d.bullish_count}/4 流派看多，配合下方买点与止损执行`,
    };
  }
  if (d.consensus_label === 'avoid' || d.composite_score < 0) {
    return {
      label: '偏空·建议回避',
      badgeClass: 'badge-red',
      summary: `综合分 ${d.composite_score.toFixed(2)}，风险收益比不佳，暂不参与`,
    };
  }
  return {
    label: '观望·等待买点',
    badgeClass: 'badge-amber',
    summary: `综合分 ${d.composite_score.toFixed(2)}，未达强买门禁，建议等待回踩或新催化`,
  };
};

export const TradingChartPage: React.FC<Props> = ({ config, initialSymbol, onSaveConfig }) => {
  const [indices, setIndices] = useState<any[]>([]);
  const [symbol, setSymbol] = useState<string>(initialSymbol || 'AAPL');
  const [interval, setIntervalOpt] = useState<IntervalOpt>('1D');
  const [chartPayload, setChartPayload] = useState<any>(null);
  const [hoveredCandle, setHoveredCandle] = useState<any>(null);
  const [activeTab, setActiveTab] = useState<'chart' | 'news' | 'forum'>('chart');
  const [newsData, setNewsData] = useState<{ items: any[]; cached_at?: string } | null>(null);
  const [newsLoading, setNewsLoading] = useState<boolean>(false);
  const [forumData, setForumData] = useState<{ items: any[]; cached_at?: string; sort?: string } | null>(null);
  const [forumLoading, setForumLoading] = useState<boolean>(false);
  const [forumFilter, setForumFilter] = useState<string>('ALL');
  const [forumSort, setForumSort] = useState<'hot' | 'new'>('hot');
  const [newsVisibleCount, setNewsVisibleCount] = useState<number>(10);
  const [forumVisibleCount, setForumVisibleCount] = useState<number>(10);
  const [expandedCards, setExpandedCards] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(false);

  // 4-School Agent Council score & advice strip
  const [agentDecision, setAgentDecision] = useState<CouncilDecision | null>(null);
  const [agentLoading, setAgentLoading] = useState<boolean>(false);
  const [agentError, setAgentError] = useState<string | null>(null);
  const [showAgentDetail, setShowAgentDetail] = useState<boolean>(false);

  // Live auto-refresh state (default 30s)
  const [autoRefreshSec, setAutoRefreshSec] = useState<number>(30);
  const [lastUpdated, setLastUpdated] = useState<string>('');

  // Right-side Stock/ETF Watchlist Pool drawer state (multi-tab groups + pagination)
  const [showPoolPanel, setShowPoolPanel] = useState<boolean>(true);
  const [poolFilter, setPoolFilter] = useState<string>('');
  const [activeGroupId, setActiveGroupId] = useState<string>('stocks');
  const [poolPage, setPoolPage] = useState<number>(1);
  const [poolMetaMap, setPoolMetaMap] = useState<
    Record<string, { symbol: string; name: string; sector: string; asset_type: string; category: string }>
  >(() => {
    try {
      const cached = localStorage.getItem('tv_pool_meta_cache_v1');
      if (cached) return JSON.parse(cached);
    } catch {
      // ignore
    }
    return {};
  });
  const [ctxMenu, setCtxMenu] = useState<{ symbol: string; x: number; y: number } | null>(null);

  useEffect(() => {
    if (!ctxMenu) return;
    const close = () => setCtxMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setCtxMenu(null);
    };
    window.addEventListener('click', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [ctxMenu]);

  const handleMoveToCategory = async (sym: string, targetCategory: string) => {
    setCtxMenu(null);
    setPoolMetaMap((prev) => ({
      ...prev,
      [sym]: {
        symbol: sym,
        name: prev[sym]?.name || sym,
        sector: prev[sym]?.sector || '',
        asset_type: prev[sym]?.asset_type || 'stock',
        category: targetCategory,
      },
    }));
    try {
      await api.setPoolCategory(sym, targetCategory);
    } catch {
      // ignore transient error
    }
  };

  const handleMoveToCustomGroup = (sym: string, targetGroupId: string) => {
    setCtxMenu(null);
    setCustomGroups((prev) =>
      prev.map((g) => {
        if (g.id === targetGroupId) {
          return g.symbols.includes(sym) ? g : { ...g, symbols: [...g.symbols, sym] };
        }
        return g;
      }),
    );
  };

  useEffect(() => {
    api
      .getPoolMetadata()
      .then((res) => {
        const items = res.items || {};
        setPoolMetaMap(items);
        try {
          localStorage.setItem('tv_pool_meta_cache_v1', JSON.stringify(items));
        } catch {
          // ignore
        }
      })
      .catch(() => {});
  }, [config?.universe.stocks.join(','), config?.universe.etfs.join(',')]);
  const [creatingGroup, setCreatingGroup] = useState<boolean>(false);
  const [newGroupName, setNewGroupName] = useState<string>('');
  const [customGroups, setCustomGroups] = useState<{ id: string; name: string; symbols: string[] }[]>(() => {
    try {
      const saved = localStorage.getItem('tv_custom_watchlist_groups');
      if (saved) return JSON.parse(saved);
    } catch {
      // ignore
    }
    return [
      { id: 'ai_semi', name: 'AI半导体', symbols: ['NVDA', 'AMD', 'AVGO', 'TSM', 'ASML', 'SMH'] },
    ];
  });

  useEffect(() => {
    try {
      localStorage.setItem('tv_custom_watchlist_groups', JSON.stringify(customGroups));
    } catch {
      // ignore
    }
  }, [customGroups]);

  useEffect(() => {
    setPoolPage(1);
  }, [activeGroupId, poolFilter]);

  useEffect(() => {
    const t = window.setTimeout(() => window.dispatchEvent(new Event('resize')), 60);
    return () => window.clearTimeout(t);
  }, [showPoolPanel]);

  const PAGE_SIZE = 10;

  const createCustomGroup = () => {
    const name = newGroupName.trim();
    if (!name) return;
    const id = `grp_${Date.now()}`;
    setCustomGroups((prev) => [...prev, { id, name, symbols: [] }]);
    setActiveGroupId(id);
    setNewGroupName('');
    setCreatingGroup(false);
  };

  const deleteCustomGroup = (id: string) => {
    setCustomGroups((prev) => prev.filter((g) => g.id !== id));
    if (activeGroupId === id) setActiveGroupId('stocks');
  };

  const addCurrentToActiveCustomGroup = (sym: string) => {
    const clean = sym.trim().toUpperCase();
    if (!clean || clean.startsWith('^')) return;
    setCustomGroups((prev) =>
      prev.map((g) =>
        g.id === activeGroupId && !g.symbols.includes(clean)
          ? { ...g, symbols: [...g.symbols, clean] }
          : g,
      ),
    );
  };

  const removeFromCustomGroup = (groupId: string, sym: string) => {
    setCustomGroups((prev) =>
      prev.map((g) =>
        g.id === groupId ? { ...g, symbols: g.symbols.filter((x) => x !== sym) } : g,
      ),
    );
  };

  // Custom Formula Sub-Chart Indicators (TradingView / Futu style)
  const [customIndList, setCustomIndList] = useState<any[]>([]);
  const [activeCustomIds, setActiveCustomIds] = useState<string[]>([]);
  const [customPlotData, setCustomPlotData] = useState<Record<string, any>>({});
  const [showFormulaBox, setShowFormulaBox] = useState<boolean>(false);
  const [formulaId, setFormulaId] = useState<string>('my_sub_formula');
  const [formulaName, setFormulaName] = useState<string>('我的自定义副图指标');
  const [formulaCode, setFormulaCode] = useState<string>(
    `def compute(df):\n    dif = EMA(CLOSE, 10) - EMA(CLOSE, 30)\n    sig = EMA(dif, 9)\n    hist = dif - sig\n    return {\n        "signal": "buy" if dif.iloc[-1] > sig.iloc[-1] else "hold",\n        "reason": "自定义 EMA(10)-EMA(30) 动量",\n        "metrics": {"dif": round(float(dif.iloc[-1]), 3)},\n        "plots": [\n            {"name": "DIF", "type": "line", "color": "#38bdf8", "values": dif},\n            {"name": "SIG", "type": "line", "color": "#f59e0b", "values": sig},\n            {"name": "HIST", "type": "histogram", "color": "#10b981", "values": hist},\n        ],\n    }\n`,
  );
  const [formulaErr, setFormulaErr] = useState<string | null>(null);

  const loadCustomIndicatorList = async () => {
    try {
      const res = await api.listCustomIndicators();
      setCustomIndList(res.indicators || []);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    loadCustomIndicatorList();
  }, []);

  // Fetch plot series for every enabled custom sub-chart indicator
  useEffect(() => {
    if (activeCustomIds.length === 0) {
      setCustomPlotData({});
      return;
    }
    let cancelled = false;
    Promise.all(
      activeCustomIds.map((cid) =>
        api
          .previewCustomIndicator({ symbol, interval, indicator_id: cid })
          .then((res) => [cid, res] as const)
          .catch(() => [cid, null] as const),
      ),
    ).then((entries) => {
      if (cancelled) return;
      const next: Record<string, any> = {};
      entries.forEach(([k, v]) => {
        if (v) next[k] = v;
      });
      setCustomPlotData(next);
    });
    return () => {
      cancelled = true;
    };
  }, [activeCustomIds, symbol, interval, chartPayload]);

  const handleSaveAndPlotFormula = async () => {
    setFormulaErr(null);
    try {
      const saved = await api.saveCustomIndicator({
        id: formulaId,
        name: formulaName,
        description: 'K线页贴入公式画副图',
        code: formulaCode,
        enabled: true,
      });
      await loadCustomIndicatorList();
      const newId = saved.indicator.id;
      setActiveCustomIds((prev) => (prev.includes(newId) ? prev : [...prev, newId]));
      setShowFormulaBox(false);
    } catch (e: any) {
      setFormulaErr(e.message);
    }
  };

  const toggleCustomSub = (cid: string) => {
    setActiveCustomIds((prev) => (prev.includes(cid) ? prev.filter((x) => x !== cid) : [...prev, cid]));
  };

  // Autocomplete search state
  const [query, setQuery] = useState('');
  const [suggestions, setSuggestions] = useState<
    { symbol: string; name: string; asset_type: 'stock' | 'etf'; sector: string }[]
  >([]);
  const [showDropdown, setShowDropdown] = useState(false);

  // Customer-selectable Overlays & Sub-Indicators (persisted to localStorage)
  const [activeOverlays, setActiveOverlays] = useState<OverlayKey[]>(() => {
    try {
      const saved = localStorage.getItem('tv_overlays_v3');
      if (saved) return JSON.parse(saved);
    } catch {
      // ignore
    }
    return ['MONTHLY_TREND', 'MA5', 'MA20', 'MA50', 'BOLL', 'VOLUME'];
  });

  const [selectedTrade, setSelectedTrade] = useState<any | null>(null);

  const [activeSubs, setActiveSubs] = useState<SubIndicatorKey[]>(() => {
    try {
      const saved = localStorage.getItem('tv_sub_indicators');
      if (saved) return JSON.parse(saved);
    } catch {
      // ignore
    }
    return ['MACD', 'RSI'];
  });

  useEffect(() => {
    try {
      localStorage.setItem('tv_overlays_v3', JSON.stringify(activeOverlays));
    } catch {
      // ignore
    }
  }, [activeOverlays]);

  useEffect(() => {
    try {
      localStorage.setItem('tv_sub_indicators', JSON.stringify(activeSubs));
    } catch {
      // ignore
    }
  }, [activeSubs]);

    const toggleOverlay = (k: OverlayKey) => {
    setActiveOverlays((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : [...prev, k]));
  };

  const buyPointMetrics = useMemo(() => {
    const candles = chartPayload?.candles || [];
    if (candles.length < 25) return null;
    const last = candles[candles.length - 1];
    const prev20 = candles.slice(-21, -1);
    const prevHigh20 = Math.max(...prev20.map((c: any) => Number(c.high)).filter(Number.isFinite));
    const close = Number(last.close);
    const ma5 = Number(last.ma5);
    const ma20 = Number(last.ma20);
    const ma50 = Number(last.ma50);
    const atr14 = Number(last.atr14);

    // 120-bar BB width percentile
    const widths: number[] = [];
    for (const c of candles.slice(-120)) {
      const u = Number(c.boll_upper);
      const l = Number(c.boll_lower);
      const m = Number(c.boll_mid);
      if (Number.isFinite(u) && Number.isFinite(l) && Number.isFinite(m) && m > 0) {
        widths.push((u - l) / m);
      }
    }
    const lastBbWidth =
      Number.isFinite(Number(last.boll_upper)) &&
      Number.isFinite(Number(last.boll_lower)) &&
      Number.isFinite(Number(last.boll_mid)) &&
      Number(last.boll_mid) > 0
        ? (Number(last.boll_upper) - Number(last.boll_lower)) / Number(last.boll_mid)
        : null;
    let bbPctRank: number | null = null;
    let bbSqueezeOk = false;
    if (lastBbWidth !== null && widths.length >= 20) {
      const sortedW = [...widths].sort((a, b) => a - b);
      const q40 = sortedW[Math.floor(sortedW.length * 0.4)];
      const leCount = sortedW.filter((w) => w <= lastBbWidth).length;
      bbPctRank = Math.round((leCount / sortedW.length) * 100);
      bbSqueezeOk = lastBbWidth <= q40;
    }

    // 20-bar average volume & RVOL
    const vols = candles
      .slice(-20)
      .map((c: any) => Number(c.volume))
      .filter((v: number) => Number.isFinite(v) && v >= 0);
    const avgVol20 = vols.length > 0 ? vols.reduce((a: number, b: number) => a + b, 0) / vols.length : 0;
    const rvol = avgVol20 > 0 && Number.isFinite(Number(last.volume)) ? Number(last.volume) / avgVol20 : 1.0;
    const rvolOk = rvol >= 1.2;

    const breakoutOk = Number.isFinite(prevHigh20) && close > prevHigh20;
    const gapToBreakPct = Number.isFinite(prevHigh20) && prevHigh20 > 0 ? (close / prevHigh20 - 1) * 100 : 0;
    const dist20Pct = Number.isFinite(ma20) && ma20 > 0 ? (close / ma20 - 1) * 100 : 0;
    const dist20Ok = dist20Pct <= 7.0;
    const trendOk = Number.isFinite(ma50) && close > ma50;
    const ma5AboveMa20 = Number.isFinite(ma5) && Number.isFinite(ma20) && ma5 >= ma20;

    const stop3Atr = Number.isFinite(atr14) && atr14 > 0 ? close - 3 * atr14 : null;
    const stopPct = stop3Atr !== null && close > 0 ? ((close - stop3Atr) / close) * 100 : null;

    const prevClose = Number(candles[candles.length - 2].close);
    const openGapPct =
      Number.isFinite(prevClose) && prevClose > 0 && Number.isFinite(Number(last.open))
        ? (Number(last.open) / prevClose - 1) * 100
        : null;
    const isBigOpenGap = openGapPct !== null && openGapPct > 1.5;

    const sectorStr = String(
      chartPayload?.metadata?.sector ||
        (poolMetaMap[symbol] as any)?.sector ||
        (poolMetaMap[symbol] as any)?.category ||
        '',
    );
    const isWeakB1Sector = /financial|energy|health|金融|能源|医药|医疗/i.test(sectorStr);

    const passedCount = [bbSqueezeOk, breakoutOk, rvolOk, dist20Ok, trendOk].filter(Boolean).length;
    const b1Ready = passedCount === 5;

    return {
      prevHigh20,
      breakoutOk,
      gapToBreakPct,
      bbPctRank,
      bbSqueezeOk,
      rvol,
      rvolOk,
      dist20Pct,
      dist20Ok,
      trendOk,
      ma5AboveMa20,
      stop3Atr,
      stopPct,
      openGapPct,
      isBigOpenGap,
      sectorStr,
      isWeakB1Sector,
      passedCount,
      b1Ready,
    };
  }, [chartPayload, poolMetaMap, symbol]);

  const toggleSub = (k: SubIndicatorKey) => {
    setActiveSubs((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : [...prev, k]));
  };

  const mainChartRef = useRef<HTMLDivElement | null>(null);
  const subChartRefs = useRef<Record<string, HTMLDivElement | null>>({});

  // Preserve zoom/pan range ONLY across live refreshes of the exact same (symbol, interval).
  // Switching stocks or clicking a stock in the watchlist always resets to the latest time.
  const savedRangeRef = useRef<{ key: string; range: LogicalRange } | null>(null);
  const latestCandleReqIdRef = useRef<number>(0);
  const candleCacheRef = useRef<Map<string, { ts: number; data: any }>>(new Map());
  const [resetViewNonce, setResetViewNonce] = useState<number>(0);

  useEffect(() => {
    if (initialSymbol) {
      savedRangeRef.current = null;
      setSymbol(initialSymbol);
    }
  }, [initialSymbol]);

  const loadIndices = async (iv: IntervalOpt, forceRefresh = false) => {
    try {
      const res = await api.getMarketIndices(iv, forceRefresh);
      setIndices(res.indices || []);
    } catch {
      // ignore transient error
    }
  };

  const loadCandles = async (sym: string, iv: IntervalOpt, forceRefresh = false) => {
    const reqId = ++latestCandleReqIdRef.current;
    const cacheKey = `${sym.trim().toUpperCase()}__${iv}`;
    if (!forceRefresh) {
      const cached = candleCacheRef.current.get(cacheKey);
      if (cached && Date.now() - cached.ts < 60_000) {
        setChartPayload(cached.data);
        setLoading(false);
        return;
      }
    }
    setLoading(true);
    try {
      const data = await api.getMarketCandles(sym, iv, forceRefresh);
      if (candleCacheRef.current.size >= 60) {
        const oldestKey = candleCacheRef.current.keys().next().value;
        if (oldestKey) candleCacheRef.current.delete(oldestKey);
      }
      candleCacheRef.current.set(cacheKey, { ts: Date.now(), data });
      if (reqId !== latestCandleReqIdRef.current) return;
      setChartPayload(data);
      setLastUpdated(new Date().toLocaleTimeString());
    } finally {
      if (reqId === latestCandleReqIdRef.current) {
        setLoading(false);
      }
    }
  };

  // Sync BOTH main chart and top 3 US indices whenever symbol or timeframe changes
  useEffect(() => {
    savedRangeRef.current = null;
    setSelectedTrade(null);
    loadCandles(symbol, interval, false);
  }, [symbol, interval]);

  useEffect(() => {
    loadIndices(interval, false);
  }, [interval]);

  // Live auto-refresh timer (pulls fresh live bars without resetting zoom)
  useEffect(() => {
    if (autoRefreshSec <= 0) return;
    const timer = window.setInterval(() => {
      loadCandles(symbol, interval, true);
      loadIndices(interval, true);
    }, autoRefreshSec * 1000);
    return () => window.clearInterval(timer);
  }, [symbol, interval, autoRefreshSec]);

  // Debounced ticker autocomplete search
  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (!showDropdown && !query) return;
      api.searchTickers(query).then((res) => setSuggestions(res.results || [])).catch(() => {});
    }, 150);
    return () => window.clearTimeout(timer);
  }, [query, showDropdown]);

  useEffect(() => {
    setNewsData(null);
    setForumData(null);
    setNewsVisibleCount(10);
    setForumVisibleCount(10);
    setExpandedCards({});
  }, [symbol]);

  useEffect(() => {
    if (activeTab === 'news' && !newsData && !newsLoading) {
      setNewsLoading(true);
      api
        .getMarketNews(symbol, false)
        .then((res) => setNewsData(res))
        .catch(() => setNewsData({ items: [] }))
        .finally(() => setNewsLoading(false));
    } else if (activeTab === 'forum' && !forumData && !forumLoading) {
      setForumLoading(true);
      api
        .getMarketForum(symbol, false, forumSort)
        .then((res) => setForumData(res))
        .catch(() => setForumData({ items: [] }))
        .finally(() => setForumLoading(false));
    }
  }, [activeTab, symbol, newsData, forumData, forumSort]);

  // Unified synchronized rendering of Main Candlestick + Customer-Selected Sub-Indicators
  useEffect(() => {
    if (activeTab !== 'chart') return;
    const mainEl = mainChartRef.current;
    if (!mainEl || !chartPayload?.candles?.length) return;

    const candles = chartPayload.candles;
    const isIntraday = Boolean(chartPayload.is_intraday);
    const payloadViewKey = `${chartPayload.symbol || symbol}_${chartPayload.interval || interval}`;
    let disposed = false;
    const activeCharts: { chart: IChartApi; el: HTMLDivElement }[] = [];

    const makeBaseOpts = (el: HTMLDivElement, height: number) => ({
      width: el.clientWidth,
      height,
      layout: {
        background: { type: ColorType.Solid, color: '#0f1523' },
        textColor: '#93a4be',
      },
      grid: {
        vertLines: { color: '#1b2436' },
        horzLines: { color: '#1b2436' },
      },
      crosshair: { mode: 0 },
      rightPriceScale: { borderColor: '#253047', minimumWidth: 72 },
      timeScale: {
        borderColor: '#253047',
        timeVisible: isIntraday,
        rightOffset: 10,
      },
    });

    // 1. Main Candlestick Chart
    const mainChart = createChart(mainEl, makeBaseOpts(mainEl, 410));
    activeCharts.push({ chart: mainChart, el: mainEl });

    const candleSeries = mainChart.addSeries(CandlestickSeries, {
      upColor: '#10b981',
      downColor: '#ef4444',
      borderVisible: false,
      wickUpColor: '#10b981',
      wickDownColor: '#ef4444',
    });
    candleSeries.setData(
      candles.map((c: any) => ({
        time: c.time as Time,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      })),
    );

    const candleByTime = new Map<string, any>();
    candles.forEach((c: any, idx: number) => {
      const prevClose = idx > 0 ? candles[idx - 1].close : c.open;
      const pct = prevClose > 0 ? ((c.close / prevClose - 1) * 100) : 0;
      candleByTime.set(String(c.time), { ...c, pct });
    });

    mainChart.subscribeCrosshairMove((param) => {
      if (!param.time || !param.seriesData || param.seriesData.size === 0) {
        setHoveredCandle(null);
        return;
      }
      const matched = candleByTime.get(String(param.time));
      if (matched) {
        setHoveredCandle(matched);
      } else {
        const bar = param.seriesData.get(candleSeries) as any;
        if (bar && bar.open !== undefined) {
          setHoveredCandle(bar);
        } else {
          setHoveredCandle(null);
        }
      }
    });

    if (activeOverlays.includes('VOLUME')) {
      const volSeries = mainChart.addSeries(HistogramSeries, {
        priceFormat: { type: 'volume' },
        priceScaleId: 'vol',
      });
      mainChart.priceScale('vol').applyOptions({
        scaleMargins: { top: 0.8, bottom: 0 },
      });
      volSeries.setData(
        candles.map((c: any) => ({
          time: c.time as Time,
          value: c.volume,
          color: c.close >= c.open ? 'rgba(16, 185, 129, 0.35)' : 'rgba(239, 68, 68, 0.35)',
        })),
      );
    }

    const lineMap: { key: OverlayKey; field: string; color: string; width?: 1 | 2 }[] = [
      { key: 'MA5', field: 'ma5', color: '#e2e8f0', width: 1 },
      { key: 'MA10', field: 'ma10', color: '#fde047', width: 1 },
      { key: 'MA20', field: 'ma20', color: '#f59e0b', width: 2 },
      { key: 'MA50', field: 'ma50', color: '#38bdf8', width: 2 },
      { key: 'MA60', field: 'ma60', color: '#8b5cf6', width: 2 },
      { key: 'MA120', field: 'ma120', color: '#f97316', width: 1 },
      { key: 'EMA20', field: 'ema20', color: '#34d399', width: 1 },
      { key: 'EMA50', field: 'ema50', color: '#38bdf8', width: 1 },
      { key: 'EMA200', field: 'ema200', color: '#ec4899', width: 1 },
      { key: 'VWAP', field: 'vwap', color: '#fb7185', width: 2 },
    ];
    lineMap.forEach((cfg) => {
      if (activeOverlays.includes(cfg.key)) {
        const s = mainChart.addSeries(LineSeries, {
          color: cfg.color,
          lineWidth: cfg.width || 1,
          title: cfg.key,
          priceLineVisible: false,
        });
        s.setData(
          candles
            .filter((c: any) => typeof c[cfg.field] === 'number' && Number.isFinite(c[cfg.field]))
            .map((c: any) => ({ time: c.time as Time, value: c[cfg.field] })),
        );
      }
    });

    const mtOverlay = chartPayload.monthly_trend_overlay;
    if (activeOverlays.includes('MONTHLY_TREND') && mtOverlay?.enabled) {
      try {
        if (!activeOverlays.includes('MA20')) {
          const m20 = mainChart.addSeries(LineSeries, {
            color: 'rgba(245, 158, 11, 0.7)',
            lineWidth: 1,
            title: 'MA20',
            priceLineVisible: false,
          });
          m20.setData(
            candles
              .filter((c: any) => typeof c.ma20 === 'number' && Number.isFinite(c.ma20))
              .map((c: any) => ({ time: c.time as Time, value: c.ma20 })),
          );
        }
        if (!activeOverlays.includes('MA50')) {
          const m50 = mainChart.addSeries(LineSeries, {
            color: 'rgba(56, 189, 248, 0.7)',
            lineWidth: 1,
            title: 'MA50',
            priceLineVisible: false,
          });
          m50.setData(
            candles
              .filter((c: any) => typeof c.ma50 === 'number' && Number.isFinite(c.ma50))
              .map((c: any) => ({ time: c.time as Time, value: c.ma50 })),
          );
        }

        type StopSeg = { is_open?: boolean; points: { time: string; value: number }[] };
        let segments: StopSeg[] = [];
        if (Array.isArray(mtOverlay.stop_segments) && mtOverlay.stop_segments.length > 0) {
          segments = mtOverlay.stop_segments;
        } else {
          const stopPts = mtOverlay.stop_line || [];
          let curPts: { time: string; value: number }[] = [];
          for (const pt of stopPts) {
            const val =
              pt.value !== undefined && pt.value !== null && Number.isFinite(Number(pt.value))
                ? Number(pt.value)
                : null;
            if (val !== null) {
              curPts.push({ time: String(pt.time), value: val });
            } else if (curPts.length > 0) {
              segments.push({ is_open: false, points: curPts });
              curPts = [];
            }
          }
          if (curPts.length > 0) {
            segments.push({
              is_open: mtOverlay.summary?.active_stop_price != null,
              points: curPts,
            });
          }
        }

        segments.forEach((seg) => {
          const ptMap = new Map<string, number>();
          for (const pt of seg.points || []) {
            const v = Number(pt.value);
            if (Number.isFinite(v)) {
              ptMap.set(String(pt.time), v);
            }
          }
          const pts = Array.from(ptMap.entries())
            .sort((a, b) => a[0].localeCompare(b[0]))
            .map(([t, v]) => ({ time: t as Time, value: v }));
          if (pts.length === 0) return;

          const isOpen = Boolean(seg.is_open);
          const segSeries = mainChart.addSeries(LineSeries, {
            color: isOpen ? '#f43f5e' : 'rgba(244, 63, 94, 0.55)',
            lineWidth: isOpen ? 2 : 1,
            lineStyle: 2,
            lineType: LineType.WithSteps,
            title: isOpen ? '止损位' : '',
            priceLineVisible: false,
            lastValueVisible: isOpen,
            crosshairMarkerVisible: isOpen,
          });
          segSeries.setData(pts);
        });

        const markers: SeriesMarker<Time>[] = (mtOverlay.signals || [])
          .map((sig: any) => {
            const isBuy = sig.kind === 'buy';
            return {
              time: sig.time as Time,
              position: isBuy ? ('belowBar' as const) : ('aboveBar' as const),
              shape: isBuy ? ('arrowUp' as const) : ('arrowDown' as const),
              color: isBuy
                ? sig.entry_tier === 'delayed_pullback_full'
                  ? '#06b6d4'
                  : sig.entry_tier === 'overheated_wait'
                    ? '#f59e0b'
                    : '#10b981'
                : sig.is_stop
                  ? '#ef4444'
                  : '#38bdf8',
              text: sig.text || (isBuy ? '买 B' : '卖 S'),
            };
          })
          .sort((a: any, b: any) => String(a.time).localeCompare(String(b.time)));

        if (markers.length > 0) {
          createSeriesMarkers(candleSeries, markers);
        }

        const tradesList: any[] = mtOverlay.trades || [];
        const timeIndexMap = new Map<string, number>();
        candles.forEach((c: any, idx: number) => timeIndexMap.set(String(c.time), idx));

        mainChart.subscribeClick((param) => {
          if (!param.time || tradesList.length === 0) return;
          const clickedStr = String(param.time);
          const clickedIdx = timeIndexMap.get(clickedStr);

          let matched = tradesList.find((t) => t.entry_time === clickedStr);
          if (!matched && clickedIdx !== undefined) {
            let bestDist = 999;
            for (const t of tradesList) {
              const eIdx = timeIndexMap.get(String(t.entry_time));
              if (eIdx !== undefined) {
                const d = Math.abs(eIdx - clickedIdx);
                if (d <= 3 && d < bestDist) {
                  bestDist = d;
                  matched = t;
                }
              }
            }
          }
          if (!matched) {
            matched =
              tradesList.find((t) => t.exit_time === clickedStr) ||
              tradesList.find(
                (t) =>
                  String(t.entry_time) <= clickedStr &&
                  clickedStr <= String(t.exit_time || '9999-99-99'),
              );
          }
          if (matched) {
            setSelectedTrade(matched);
          }
        });
      } catch (err) {
        console.error('Monthly trend overlay render error:', err);
      }
    }

    if (activeOverlays.includes('BOLL')) {
      const up = mainChart.addSeries(LineSeries, {
        color: 'rgba(96,165,250,0.75)',
        lineWidth: 1,
        lineStyle: 2,
        title: 'BOLL UP',
        priceLineVisible: false,
        lastValueVisible: false,
      });
      const mid = mainChart.addSeries(LineSeries, {
        color: 'rgba(96,165,250,0.45)',
        lineWidth: 1,
        title: 'BOLL MID',
        priceLineVisible: false,
        lastValueVisible: false,
      });
      const dn = mainChart.addSeries(LineSeries, {
        color: 'rgba(96,165,250,0.75)',
        lineWidth: 1,
        lineStyle: 2,
        title: 'BOLL DN',
        priceLineVisible: false,
        lastValueVisible: false,
      });
      up.setData(
        candles
          .filter((c: any) => Number.isFinite(Number(c.boll_upper)))
          .map((c: any) => ({ time: c.time as Time, value: Number(c.boll_upper) })),
      );
      mid.setData(
        candles
          .filter((c: any) => Number.isFinite(Number(c.boll_mid)))
          .map((c: any) => ({ time: c.time as Time, value: Number(c.boll_mid) })),
      );
      dn.setData(
        candles
          .filter((c: any) => Number.isFinite(Number(c.boll_lower)))
          .map((c: any) => ({ time: c.time as Time, value: Number(c.boll_lower) })),
      );
      if (candles.length >= 21) {
        const prevHigh20 = Math.max(
          ...candles
            .slice(-21, -1)
            .map((c: any) => Number(c.high))
            .filter(Number.isFinite),
        );
        if (Number.isFinite(prevHigh20)) {
          candleSeries.createPriceLine({
            price: prevHigh20,
            color: 'rgba(245, 158, 11, 0.8)',
            lineWidth: 1,
            lineStyle: 2,
            axisLabelVisible: true,
            title: '前20日高',
          });
        }
      }
    }

    // 2. Dynamic Customer-Selected Sub-Charts
    activeSubs.forEach((subKey) => {
      const el = subChartRefs.current[subKey];
      if (!el) return;
      const subH = subKey === 'MACD' ? 210 : subKey === 'OBOS' ? 195 : 145;
      const chart = createChart(el, {
        ...makeBaseOpts(el, subH),
        rightPriceScale: {
          borderColor: '#253047',
          minimumWidth: 72,
          scaleMargins: subKey === 'MACD' || subKey === 'OBOS' ? { top: 0.06, bottom: 0.06 } : { top: 0.12, bottom: 0.12 },
        },
      });
      activeCharts.push({ chart, el });

      if (subKey === 'MACD') {
        const hist = chart.addSeries(HistogramSeries, { title: 'MACD2' });
        const dif = chart.addSeries(LineSeries, { color: '#ef4444', lineWidth: 2, title: 'DIF' });
        const dea = chart.addSeries(LineSeries, { color: '#ffffff', lineWidth: 1, title: 'DEA' });
        hist.setData(
          candles.map((c: any, idx: number) => {
            const v = c.macd2 !== undefined ? Number(c.macd2) : Number(c.macd_hist) * 2;
            const prevC = idx > 0 ? candles[idx - 1] : c;
            const prevV = prevC.macd2 !== undefined ? Number(prevC.macd2) : Number(prevC.macd_hist) * 2;
            let color = '#dc2626';
            if (v >= 0 && v >= prevV) {
              color = '#dc2626'; // COLOR0000A5 (红柱放大)
            } else if (v >= 0 && v < prevV) {
              color = '#0078aa'; // COLORAA7800 (零上缩短)
            } else if (v < 0 && v <= prevV) {
              color = '#00a500'; // COLOR00A500 (绿柱放大)
            } else {
              color = '#c026d3'; // COLORA500A5 (零下缩短)
            }
            return {
              time: c.time as Time,
              value: v,
              color,
            };
          }),
        );
        dif.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.macd })));
        dea.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.macd_signal })));

        const macdMarkers: SeriesMarker<Time>[] = [];
        candles.forEach((c: any) => {
          if (c.macd_second_gold_cross) {
            macdMarkers.push({
              time: c.time as Time,
              position: 'belowBar',
              color: '#facc15',
              shape: 'arrowUp',
              text: '零下二金',
            });
          }
          if (c.macd_kdj_gold_cross) {
            macdMarkers.push({
              time: c.time as Time,
              position: 'aboveBar',
              color: '#ffffff',
              shape: 'circle',
              text: '金叉',
            });
          }
        });
        if (macdMarkers.length > 0) {
          createSeriesMarkers(dea, macdMarkers);
        }
      } else if (subKey === 'OBOS') {
        const rsiBand = chart.addSeries(BaselineSeries, {
          baseValue: { type: 'price', price: 50 },
          topFillColor1: 'rgba(155, 50, 50, 0.55)',
          topFillColor2: 'rgba(155, 50, 50, 0.12)',
          bottomFillColor1: 'rgba(0, 100, 50, 0.12)',
          bottomFillColor2: 'rgba(0, 100, 50, 0.55)',
          topLineColor: '#facc15',
          bottomLineColor: '#facc15',
          lineWidth: 2,
          title: 'RSI3(21)',
        });
        rsiBand.setData(
          candles.map((c: any) => ({
            time: c.time as Time,
            value: Number(c.obos_rsi21 ?? 50),
          })),
        );

        const trendLine = chart.addSeries(LineSeries, {
          color: '#ef4444',
          lineWidth: 2,
          title: '趋势1',
        });
        trendLine.setData(
          candles.map((c: any) => {
            const v = Number(c.obos_trend ?? 50);
            return {
              time: c.time as Time,
              value: v,
              color: v >= 50 ? '#ef4444' : '#22c55e',
            };
          }),
        );

        const ob80 = chart.addSeries(LineSeries, {
          color: 'rgba(250, 204, 21, 0.7)',
          lineWidth: 1,
          lineStyle: 2,
          title: '超买80',
        });
        const mid50 = chart.addSeries(LineSeries, {
          color: 'rgba(148, 163, 184, 0.45)',
          lineWidth: 1,
          lineStyle: 2,
        });
        const os20 = chart.addSeries(LineSeries, {
          color: 'rgba(34, 197, 94, 0.7)',
          lineWidth: 1,
          lineStyle: 2,
          title: '超卖20',
        });
        ob80.setData(candles.map((c: any) => ({ time: c.time as Time, value: 80 })));
        mid50.setData(candles.map((c: any) => ({ time: c.time as Time, value: 50 })));
        os20.setData(candles.map((c: any) => ({ time: c.time as Time, value: 20 })));

        const obosMarkers: SeriesMarker<Time>[] = [];
        candles.forEach((c: any) => {
          if (c.obos_oversold_sig) {
            obosMarkers.push({
              time: c.time as Time,
              position: 'belowBar',
              color: '#facc15',
              shape: 'arrowUp',
              text: '超卖',
            });
          }
          if (c.obos_risk_sig) {
            obosMarkers.push({
              time: c.time as Time,
              position: 'aboveBar',
              color: '#facc15',
              shape: 'arrowDown',
              text: '风险',
            });
          }
        });
        if (obosMarkers.length > 0) {
          createSeriesMarkers(trendLine, obosMarkers);
        }
      } else if (subKey === 'RSI') {
        const rsi = chart.addSeries(LineSeries, { color: '#a855f7', lineWidth: 2 });
        const ob = chart.addSeries(LineSeries, { color: 'rgba(239,68,68,0.45)', lineWidth: 1, lineStyle: 2 });
        const os = chart.addSeries(LineSeries, { color: 'rgba(16,185,129,0.45)', lineWidth: 1, lineStyle: 2 });
        rsi.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.rsi14 })));
        ob.setData(candles.map((c: any) => ({ time: c.time as Time, value: 70 })));
        os.setData(candles.map((c: any) => ({ time: c.time as Time, value: 30 })));
      } else if (subKey === 'KDJ') {
        const k = chart.addSeries(LineSeries, { color: '#3b82f6', lineWidth: 1 });
        const d = chart.addSeries(LineSeries, { color: '#f59e0b', lineWidth: 1 });
        const j = chart.addSeries(LineSeries, { color: '#c084fc', lineWidth: 2 });
        k.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.kdj_k })));
        d.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.kdj_d })));
        j.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.kdj_j })));
      } else if (subKey === 'ADX') {
        const adx = chart.addSeries(LineSeries, { color: '#22d3ee', lineWidth: 2 });
        const ref25 = chart.addSeries(LineSeries, { color: 'rgba(245,158,11,0.45)', lineWidth: 1, lineStyle: 2 });
        adx.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.adx14 })));
        ref25.setData(candles.map((c: any) => ({ time: c.time as Time, value: 25 })));
      } else if (subKey === 'ATR') {
        const atr = chart.addSeries(LineSeries, { color: '#fb923c', lineWidth: 2 });
        atr.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.atr14 })));
      } else if (subKey === 'OBV') {
        const obv = chart.addSeries(LineSeries, { color: '#34d399', lineWidth: 2 });
        obv.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.obv })));
      } else if (subKey === 'CCI') {
        const cci = chart.addSeries(LineSeries, { color: '#f472b6', lineWidth: 2 });
        const p100 = chart.addSeries(LineSeries, { color: 'rgba(239,68,68,0.45)', lineWidth: 1, lineStyle: 2 });
        const m100 = chart.addSeries(LineSeries, { color: 'rgba(16,185,129,0.45)', lineWidth: 1, lineStyle: 2 });
        cci.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.cci20 })));
        p100.setData(candles.map((c: any) => ({ time: c.time as Time, value: 100 })));
        m100.setData(candles.map((c: any) => ({ time: c.time as Time, value: -100 })));
      }
    });

    // 3. Custom Formula Sub-Charts (TradingView / Futu style, 100% synced!)
    activeCustomIds.forEach((cid) => {
      const el = subChartRefs.current[`custom_${cid}`];
      const pdata = customPlotData[cid];
      if (!el || !pdata?.times?.length || !pdata?.plots?.length) return;
      const chart = createChart(el, makeBaseOpts(el, 150));
      activeCharts.push({ chart, el });
      pdata.plots.forEach((pl: any) => {
        if (pl.type === 'histogram') {
          const hs = chart.addSeries(HistogramSeries, { title: pl.name });
          hs.setData(
            pdata.times.map((t: any, idx: number) => {
              const v = Number(pl.values[idx] ?? 0);
              const barColor =
                Array.isArray(pl.colors) && pl.colors[idx]
                  ? pl.colors[idx]
                  : v >= 0
                    ? 'rgba(16,185,129,0.65)'
                    : 'rgba(239,68,68,0.65)';
              return {
                time: t as Time,
                value: v,
                color: barColor,
              };
            }),
          );
        } else {
          const ls = chart.addSeries(LineSeries, {
            color: pl.color || '#38bdf8',
            lineWidth: 2,
            title: pl.name,
          });
          ls.setData(
            pdata.times.map((t: any, idx: number) => ({
              time: t as Time,
              value: Number(pl.values[idx] ?? 0),
            })),
          );
        }
      });
    });

    // Apply preserved range ONLY if it belongs to the exact same (symbol, interval);
    // otherwise always anchor the right edge to the latest/current candle.
    const preserved = savedRangeRef.current?.key === payloadViewKey ? savedRangeRef.current.range : null;
    const initialRange =
      preserved ||
      ({
        from: Math.max(0, candles.length - 140),
        to: candles.length + 10,
      } as unknown as LogicalRange);
    activeCharts.forEach(({ chart }) => {
      try {
        chart.timeScale().setVisibleLogicalRange(initialRange);
      } catch {
        chart.timeScale().fitContent();
      }
    });

    // Bidirectional real-time TimeScale sync across Main + ALL selected sub-charts
    let isSyncing = false;
    activeCharts.forEach(({ chart: srcChart }) => {
      srcChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
        if (disposed || isSyncing || !range) return;
        isSyncing = true;
        savedRangeRef.current = { key: payloadViewKey, range };
        activeCharts.forEach(({ chart: target }) => {
          if (target !== srcChart) {
            try {
              target.timeScale().setVisibleLogicalRange(range);
            } catch {
              // ignore transient range
            }
          }
        });
        isSyncing = false;
      });
    });

    const onResize = () => {
      if (disposed) return;
      activeCharts.forEach(({ chart, el }) => {
        if (el && el.clientWidth > 0) chart.applyOptions({ width: el.clientWidth });
      });
    };
    window.addEventListener('resize', onResize);

    const ro = new ResizeObserver(() => onResize());
    ro.observe(mainEl);

    return () => {
      disposed = true;
      ro.disconnect();
      window.removeEventListener('resize', onResize);
      activeCharts.forEach(({ chart }) => chart.remove());
    };
  }, [activeTab, chartPayload, activeOverlays, activeSubs, activeCustomIds, customPlotData, resetViewNonce]);

  const currentSym = (chartPayload?.symbol || symbol).toUpperCase();
  const isIndex = currentSym.startsWith('^');

  useEffect(() => {
    setAgentDecision(null);
    setAgentError(null);
    setShowAgentDetail(false);
    if (isIndex || !symbol.trim()) return;
    let active = true;
    api
      .getCachedAgentScore(symbol.trim().toUpperCase())
      .then((res) => {
        if (active && res.cached && res.decision) {
          setAgentDecision(res.decision);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [symbol, isIndex]);

  const handleEvaluateAgents = async (forceRefresh = false) => {
    if (isIndex || !currentSym) return;
    setAgentLoading(true);
    setAgentError(null);
    try {
      const res = await api.evaluateStockAgents(currentSym, forceRefresh);
      setAgentDecision(res.decision);
    } catch (e: any) {
      setAgentError(e?.message || '打分失败');
    } finally {
      setAgentLoading(false);
    }
  };
  const inStocks = Boolean(config?.universe.stocks.includes(currentSym));
  const inEtfs = Boolean(config?.universe.etfs.includes(currentSym));
  const inPool = inStocks || inEtfs;
  const intervalLabel = INTERVALS.find((x) => x.value === interval)?.label || interval;

  const handleTogglePool = async () => {
    if (!config || isIndex) return;
    const isEtf = chartPayload?.asset_type === 'etf';
    if (inPool) {
      await onSaveConfig({
        ...config,
        universe: {
          ...config.universe,
          stocks: config.universe.stocks.filter((s) => s !== currentSym),
          etfs: config.universe.etfs.filter((s) => s !== currentSym),
        },
      });
    } else {
      const bucket = isEtf ? 'etfs' : 'stocks';
      await onSaveConfig({
        ...config,
        universe: {
          ...config.universe,
          [bucket]: [...config.universe[bucket], currentSym],
        },
      });
    }
  };

  const selectSymbol = (sym: string) => {
    const clean = sym.trim().toUpperCase();
    if (!clean) return;
    savedRangeRef.current = null;
    if (clean === symbol) {
      setResetViewNonce((n) => n + 1);
    } else {
      setSymbol(clean);
    }
    setQuery('');
    setShowDropdown(false);
  };

  return (
    <div className="grid" style={{ gap: 16 }}>
      {/* Upper Section: S&P 500, NASDAQ, PHLX Semiconductor synced with timeframe */}
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
          <h2 style={{ margin: 0, fontSize: 15 }}>
            美股三大风向标（同步当前周期：{intervalLabel}）
          </h2>
          <span className="metric-label">橙线 MA20 · 紫线 MA60 · 支持滚轮缩放 · <b>双击任意指数转到下方主图放大</b></span>
        </div>
        <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 14 }}>
          {indices.map((idx) => (
            <MiniIndexChart
              key={idx.symbol}
              indexData={idx}
              intervalLabel={intervalLabel}
              onDoubleSelect={selectSymbol}
            />
          ))}
        </div>
      </div>

      {/* Main TradingView-Style Chart Card */}
      <div className="card" style={{ padding: 16 }}>
        {/* Toolbar Row 1: Search Autocomplete + Company Info + Live Refresh + Pool Toggle */}
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 12,
            marginBottom: 12,
            paddingBottom: 12,
            borderBottom: '1px solid var(--border)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
            <div style={{ position: 'relative', width: 280 }}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  background: 'var(--bg-elevated)',
                  border: '1px solid var(--border)',
                  borderRadius: 8,
                  padding: '0 10px',
                }}
              >
                <Search size={14} color="#93a4be" />
                <input
                  value={query}
                  onFocus={() => setShowDropdown(true)}
                  onBlur={() => setTimeout(() => setShowDropdown(false), 180)}
                  onChange={(e) => {
                    setQuery(e.target.value);
                    setShowDropdown(true);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      if (suggestions.length > 0 && query.trim()) {
                        selectSymbol(suggestions[0].symbol);
                      } else if (query.trim()) {
                        selectSymbol(query);
                      }
                    }
                  }}
                  placeholder="输入代码或公司名 (如 NVDA / Apple)"
                  style={{
                    border: 'none',
                    background: 'transparent',
                    color: 'var(--text)',
                    padding: '8px 8px',
                    width: '100%',
                    outline: 'none',
                    fontSize: 13,
                  }}
                />
              </div>
              {showDropdown && suggestions.length > 0 && (
                <div
                  style={{
                    position: 'absolute',
                    top: '100%',
                    left: 0,
                    right: 0,
                    marginTop: 4,
                    background: '#161f33',
                    border: '1px solid var(--border)',
                    borderRadius: 8,
                    zIndex: 50,
                    maxHeight: 280,
                    overflowY: 'auto',
                    boxShadow: '0 12px 28px rgba(0,0,0,0.45)',
                  }}
                >
                  {suggestions.map((item) => (
                    <div
                      key={item.symbol}
                      onMouseDown={() => selectSymbol(item.symbol)}
                      style={{
                        padding: '8px 12px',
                        cursor: 'pointer',
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        borderBottom: '1px solid rgba(37,48,71,0.5)',
                      }}
                    >
                      <div>
                        <b style={{ fontSize: 13 }}>{item.symbol}</b>{' '}
                        <span style={{ fontSize: 12, color: '#cbd5e1' }}>{item.name}</span>
                      </div>
                      <span className={`badge ${item.asset_type === 'etf' ? 'badge-purple' : 'badge-blue'}`}>
                        {item.asset_type.toUpperCase()}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 20, fontWeight: 700 }}>{currentSym}</span>
                <span style={{ fontSize: 14, color: '#cbd5e1' }}>{chartPayload?.name || ''}</span>
                {chartPayload?.asset_type && !isIndex && (
                  <span className={`badge ${chartPayload.asset_type === 'etf' ? 'badge-purple' : 'badge-blue'}`}>
                    {chartPayload.asset_type.toUpperCase()}
                  </span>
                )}
                {chartPayload && (
                  <span style={{ fontSize: 15, fontWeight: 700, marginLeft: 4 }}>
                    ${chartPayload.last_close?.toLocaleString()}{' '}
                    <span className={chartPayload.change_pct >= 0 ? 'pos' : 'neg'} style={{ fontSize: 13 }}>
                      {chartPayload.change_pct >= 0 ? '+' : ''}
                      {chartPayload.change_pct}%
                    </span>
                  </span>
                )}
              </div>
              <div className="metric-label">
                {chartPayload?.sector ? `行业/类别：${chartPayload.sector} · ` : ''}
                已加载 {chartPayload?.candles?.length || 0} 根 K 线
                {lastUpdated ? ` · 更新于 ${lastUpdated}` : ''}
              </div>
            </div>

            {chartPayload?.fundamentals && !isIndex && (
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 14,
                  flexWrap: 'wrap',
                  background: 'rgba(15, 21, 35, 0.72)',
                  border: '1px solid var(--border)',
                  borderRadius: 8,
                  padding: '6px 12px',
                  fontSize: 12,
                }}
              >
                <div>
                  <span className="metric-label" style={{ marginRight: 5 }}>
                    {chartPayload.asset_type === 'etf' ? '资产规模' : '总市值'}
                  </span>
                  <b>
                    {formatLargeUsd(
                      chartPayload.asset_type === 'etf'
                        ? chartPayload.fundamentals.aum_usd
                        : chartPayload.fundamentals.market_cap_usd,
                    )}
                  </b>
                </div>
                <div>
                  <span className="metric-label" style={{ marginRight: 5 }}>PE</span>
                  <b>
                    {chartPayload.fundamentals.pe_ratio != null
                      ? Number(chartPayload.fundamentals.pe_ratio).toFixed(2)
                      : '--'}
                  </b>
                </div>
                {chartPayload.asset_type !== 'etf' && (
                  <div>
                    <span className="metric-label" style={{ marginRight: 5 }}>PB</span>
                    <b>
                      {chartPayload.fundamentals.pb_ratio != null
                        ? Number(chartPayload.fundamentals.pb_ratio).toFixed(2)
                        : '--'}
                    </b>
                  </div>
                )}
                <div>
                  <span className="metric-label" style={{ marginRight: 5 }}>股息率</span>
                  <b>
                    {chartPayload.fundamentals.dividend_yield != null
                      ? `${(Number(chartPayload.fundamentals.dividend_yield) * 100).toFixed(2)}%`
                      : '--'}
                  </b>
                </div>
                {chartPayload.asset_type === 'etf' && chartPayload.fundamentals.expense_ratio != null && (
                  <div>
                    <span className="metric-label" style={{ marginRight: 5 }}>费率</span>
                    <b>{(Number(chartPayload.fundamentals.expense_ratio) * 100).toFixed(2)}%</b>
                  </div>
                )}
                {(chartPayload.fundamentals.week52_high != null || chartPayload.fundamentals.week52_low != null) && (
                  <div>
                    <span className="metric-label" style={{ marginRight: 5 }}>52周高/低</span>
                    <b>
                      ${chartPayload.fundamentals.week52_high != null ? Number(chartPayload.fundamentals.week52_high).toFixed(2) : '--'}
                      {' / '}
                      ${chartPayload.fundamentals.week52_low != null ? Number(chartPayload.fundamentals.week52_low).toFixed(2) : '--'}
                    </b>
                  </div>
                )}
                {chartPayload.asset_type !== 'etf' && (
                  <div>
                    <span className="metric-label" style={{ marginRight: 5 }}>换手率</span>
                    <b>
                      {chartPayload.fundamentals.turnover_rate != null
                        ? `${(Number(chartPayload.fundamentals.turnover_rate) * 100).toFixed(2)}%`
                        : '--'}
                    </b>
                  </div>
                )}
                <div>
                  <span className="metric-label" style={{ marginRight: 5 }}>成交量</span>
                  <b>{formatVolume(chartPayload.fundamentals.latest_volume)}</b>
                </div>
                <div>
                  <span className="metric-label" style={{ marginRight: 5 }}>成交额</span>
                  <b>{formatLargeUsd(chartPayload.fundamentals.latest_dollar_volume)}</b>
                </div>
              </div>
            )}
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', width: '100%' }}>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
              <select
                value={autoRefreshSec}
                onChange={(e) => setAutoRefreshSec(Number(e.target.value))}
                style={{
                  background: 'var(--bg-elevated)',
                  border: '1px solid var(--border)',
                  color: autoRefreshSec > 0 ? '#6ee7b7' : 'var(--text-muted)',
                  padding: '7px 10px',
                  borderRadius: 8,
                  fontSize: 12,
                }}
              >
                <option value={15}>● 实时刷新 15s</option>
                <option value={30}>● 实时刷新 30s</option>
                <option value={60}>● 实时刷新 60s</option>
                <option value={0}>○ 自动刷新关闭</option>
              </select>

              {!isIndex && config && (
                <button
                  className={`btn ${inPool ? 'btn-danger' : 'btn-success'}`}
                  onClick={handleTogglePool}
                >
                  {inPool ? (
                    <>
                      <Trash2 size={14} /> 移出股票池
                    </>
                  ) : (
                    <>
                      <Plus size={14} /> 添加到{chartPayload?.asset_type === 'etf' ? ' ETF 池' : '股票池'}
                    </>
                  )}
                </button>
              )}
              <button
                className="btn"
                disabled={loading}
                onClick={() => {
                  loadCandles(symbol, interval, true);
                  loadIndices(interval, true);
                }}
              >
                <RefreshCw size={14} /> 立即刷新实时数据
              </button>
              <button
                className="btn"
                onClick={() => setShowPoolPanel((v) => !v)}
                title={showPoolPanel ? '收起右侧股票池' : '展开右侧股票池'}
              >
                {showPoolPanel ? <PanelRightClose size={14} /> : <PanelRightOpen size={14} />} 股票池
              </button>
            </div>

            {!isIndex && (() => {
              const advice = agentDecision ? getCouncilAdvice(agentDecision) : null;
              return (
                <div
                  style={{
                    background: 'rgba(15, 21, 35, 0.72)',
                    border: '1px solid var(--border)',
                    borderRadius: 8,
                    padding: '6px 12px',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 10,
                    flexWrap: 'wrap',
                    fontSize: 12,
                  }}
                >
                  {agentLoading ? (
                    <span style={{ color: '#93c5fd', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                      <Sparkles size={13} /> 正在运行 4流派 + Gemini 评估...
                    </span>
                  ) : !agentDecision ? (
                    <>
                      <span className="metric-label">4流派打分</span>
                      <span style={{ color: 'var(--text-muted)' }}>当日未缓存</span>
                      <button
                        className="btn btn-primary"
                        style={{ padding: '4px 10px', fontSize: 12 }}
                        onClick={() => handleEvaluateAgents(false)}
                      >
                        <Sparkles size={13} /> 立即 4流派打分
                      </button>
                      {agentError && <span className="neg">{agentError}</span>}
                    </>
                  ) : (
                    <>
                      <span className="metric-label">4流派</span>
                      <b className={agentDecision.composite_score >= 1.5 ? 'pos' : agentDecision.composite_score < 0 ? 'neg' : 'warn'}>
                        {agentDecision.composite_score.toFixed(2)}/5
                      </b>
                      {advice && <span className={`badge ${advice.badgeClass}`}>{advice.label}</span>}
                      <span style={{ color: 'var(--text-muted)' }}>看多 {agentDecision.bullish_count}/4</span>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        {agentDecision.verdicts.map((v) => {
                          const cls = v.score >= 0.8 ? 'pos' : v.score <= -0.8 ? 'neg' : 'warn';
                          return (
                            <span key={v.agent_name} style={{ color: '#cbd5e1' }}>
                              {AGENT_SHORT_LABELS[v.agent_name] || v.agent_name}{' '}
                              <b className={cls}>
                                {v.score > 0 ? `+${v.score.toFixed(1)}` : v.score.toFixed(1)}
                              </b>
                            </span>
                          );
                        })}
                      </div>
                      <button
                        className="btn"
                        style={{ padding: '3px 8px', fontSize: 11 }}
                        onClick={() => setShowAgentDetail((v) => !v)}
                      >
                        {showAgentDetail ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                        {showAgentDetail ? '收起' : '详情'}
                      </button>
                      <button
                        className="btn"
                        style={{ padding: '3px 7px', fontSize: 12 }}
                        title="强制重新打分 (刷新新闻+Gemini)"
                        onClick={() => handleEvaluateAgents(true)}
                      >
                        ↻
                      </button>
                      {agentError && <span className="neg">{agentError}</span>}
                    </>
                  )}
                </div>
              );
            })()}
          </div>
        </div>

        {showAgentDetail && agentDecision && !isIndex && (() => {
          const advice = getCouncilAdvice(agentDecision);
          return (
            <div
              style={{
                background: 'rgba(15, 21, 35, 0.85)',
                border: '1px solid var(--border)',
                borderRadius: 10,
                padding: 12,
                marginBottom: 12,
              }}
            >
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 8,
                  marginBottom: 10,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 13 }}>
                  <span className={`badge ${advice.badgeClass}`}>{advice.label}</span>
                  <span style={{ color: '#e2e8f0', fontWeight: 500 }}>{advice.summary}</span>
                </div>
                <span className="metric-label" style={{ fontSize: 11 }}>
                  评估时间：{agentDecision.as_of}
                </span>
              </div>
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
                  gap: 10,
                }}
              >
                {agentDecision.verdicts.map((v) => {
                  const scoreCls = v.score >= 0.8 ? 'pos' : v.score <= -0.8 ? 'neg' : 'warn';
                  return (
                    <div
                      key={v.agent_name}
                      style={{
                        background: 'var(--bg-elevated)',
                        border: '1px solid var(--border)',
                        borderRadius: 8,
                        padding: 10,
                        fontSize: 12,
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 6 }}>
                        <b>{AGENT_FULL_LABELS[v.agent_name] || v.agent_name}</b>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                          <span className={`badge ${v.fallback_used ? 'badge-amber' : 'badge-purple'}`} style={{ fontSize: 10 }}>
                            {v.fallback_used ? '规则兜底' : 'Gemini'}
                          </span>
                          <b className={scoreCls}>
                            {v.score > 0 ? `+${v.score.toFixed(1)}` : v.score.toFixed(1)}
                          </b>
                        </div>
                      </div>
                      <div style={{ color: 'var(--text-muted)', fontSize: 11, marginBottom: 6 }}>
                        立场：{v.stance} · 置信度：{(v.confidence * 100).toFixed(0)}%
                        {v.veto && <span className="neg" style={{ marginLeft: 6, fontWeight: 700 }}>[一票否决]</span>}
                      </div>
                      <div style={{ color: '#cbd5e1', lineHeight: 1.45, marginBottom: 6 }}>
                        {v.reasoning}
                      </div>
                      {v.key_signals?.slice(0, 2).map((s, idx) => (
                        <div key={`sig-${idx}`} className="pos" style={{ fontSize: 11, lineHeight: 1.4 }}>
                          + {s}
                        </div>
                      ))}
                      {v.key_risks?.slice(0, 2).map((r, idx) => (
                        <div key={`risk-${idx}`} className="neg" style={{ fontSize: 11, lineHeight: 1.4 }}>
                          ! {r}
                        </div>
                      ))}
                    </div>
                  );
                })}
              </div>
            </div>
          );
        })()}

        {/* Sub-Page Tab Bar: K线图 / 主流新闻 / 论坛热帖 */}
        <div
          style={{
            display: 'flex',
            gap: 8,
            alignItems: 'center',
            borderBottom: '1px solid var(--border)',
            paddingBottom: 10,
            marginBottom: 12,
            flexWrap: 'wrap',
          }}
        >
          <button
            className={`btn ${activeTab === 'chart' ? 'btn-primary' : ''}`}
            onClick={() => setActiveTab('chart')}
            style={{ padding: '6px 14px', fontSize: 13 }}
          >
            <CandlestickChart size={14} /> K线图
          </button>
          <button
            className={`btn ${activeTab === 'news' ? 'btn-primary' : ''}`}
            onClick={() => setActiveTab('news')}
            style={{ padding: '6px 14px', fontSize: 13 }}
          >
            <Newspaper size={14} /> 主流新闻 (Yahoo Finance / Bloomberg)
          </button>
          <button
            className={`btn ${activeTab === 'forum' ? 'btn-primary' : ''}`}
            onClick={() => setActiveTab('forum')}
            style={{ padding: '6px 14px', fontSize: 13 }}
          >
            <MessageSquare size={14} /> 论坛热帖 (Seeking Alpha / Reddit / Investing / Motley Fool / Substack / 中文社区)
          </button>
        </div>

        {activeTab === 'news' && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <div className="metric-label">
                {currentSym} 主流财经新闻（来源：Yahoo Finance、Bloomberg、Reuters、CNBC · 英文内容已自动翻译为中文）
                {newsData?.cached_at ? ` · 更新于 ${newsData.cached_at}` : ''}
              </div>
              <button
                className="btn"
                disabled={newsLoading}
                onClick={() => {
                  setNewsLoading(true);
                  api
                    .getMarketNews(symbol, true)
                    .then((res) => setNewsData(res))
                    .finally(() => setNewsLoading(false));
                }}
              >
                <RefreshCw size={14} /> {newsLoading ? '翻译加载中...' : '刷新新闻'}
              </button>
            </div>
            {newsLoading && !newsData ? (
              <div className="metric-label" style={{ padding: 24, textAlign: 'center' }}>
                正在拉取 {currentSym} 主流新闻并翻译为中文...
              </div>
            ) : (() => {
              const allNews = newsData?.items || [];
              const shownNews = allNews.slice(0, newsVisibleCount);
              const hasMoreNews = newsVisibleCount < allNews.length;
              return (
                <div>
                  <div
                    onScroll={(e) => {
                      const el = e.currentTarget;
                      if (hasMoreNews && el.scrollTop + el.clientHeight >= el.scrollHeight - 40) {
                        setNewsVisibleCount((c) => Math.min(allNews.length, c + 10));
                      }
                    }}
                    style={{
                      maxHeight: 680,
                      overflowY: 'auto',
                      paddingRight: 6,
                    }}
                  >
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(420px, 1fr))', gap: 12 }}>
                      {shownNews.map((item, idx) => {
                        const cardKey = `news_${idx}`;
                        const fullSummary = item.summary_zh || item.summary || '';
                        const isLong = fullSummary.length > 110;
                        const isExpanded = Boolean(expandedCards[cardKey]);
                        return (
                          <div
                            key={idx}
                            style={{
                              background: '#0f1523',
                              border: '1px solid var(--border)',
                              borderRadius: 10,
                              padding: 14,
                              display: 'flex',
                              flexDirection: 'column',
                              justifyContent: 'space-between',
                              gap: 8,
                            }}
                          >
                            <div>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                  <span className="badge badge-blue">{item.platform || item.publisher}</span>
                                  {item.publisher && item.publisher !== item.platform && (
                                    <span className="metric-label">{item.publisher}</span>
                                  )}
                                  {item.translated && <span className="badge badge-purple">已译中文</span>}
                                </div>
                                <span
                                  className={`badge ${
                                    item.sentiment_hint === 'positive'
                                      ? 'badge-green'
                                      : item.sentiment_hint === 'negative'
                                        ? 'badge-red'
                                        : 'badge-amber'
                                  }`}
                                >
                                  {item.sentiment_hint === 'positive' ? '偏利多' : item.sentiment_hint === 'negative' ? '偏利空' : '中性'}
                                </span>
                              </div>
                              <div style={{ fontSize: 14, fontWeight: 600, lineHeight: 1.45, color: '#f8fafc', marginBottom: 4 }}>
                                {item.title_zh || item.title}
                              </div>
                              {item.translated && item.title && item.title_zh !== item.title && (
                                <div className="metric-label" style={{ fontSize: 11, marginBottom: 6 }}>
                                  原文：{item.title}
                                </div>
                              )}
                              {fullSummary && (
                                <div style={{ fontSize: 12, color: '#cbd5e1', lineHeight: 1.55 }}>
                                  {isLong && !isExpanded ? `${fullSummary.slice(0, 110)}...` : fullSummary}
                                  {isLong && (
                                    <button
                                      onClick={() => setExpandedCards((p) => ({ ...p, [cardKey]: !isExpanded }))}
                                      style={{
                                        background: 'none',
                                        border: 'none',
                                        color: '#60a5fa',
                                        cursor: 'pointer',
                                        fontSize: 12,
                                        marginLeft: 6,
                                        padding: 0,
                                      }}
                                    >
                                      {isExpanded ? '收起' : '展开更多'}
                                    </button>
                                  )}
                                </div>
                              )}
                            </div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4 }}>
                              <span className="metric-label">{item.published_at || ''}</span>
                              {item.url && (
                                <a
                                  href={item.url}
                                  target="_blank"
                                  rel="noreferrer"
                                  style={{ color: '#60a5fa', fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4, textDecoration: 'none' }}
                                >
                                  查看原文 <ExternalLink size={12} />
                                </a>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 12, marginTop: 12 }}>
                    <span className="metric-label">
                      已显示 {shownNews.length} / {allNews.length} 条新闻
                    </span>
                    {hasMoreNews && (
                      <button
                        className="btn"
                        style={{ padding: '5px 14px', fontSize: 12 }}
                        onClick={() => setNewsVisibleCount((c) => Math.min(allNews.length, c + 10))}
                      >
                        点击加载更多（还有 {allNews.length - shownNews.length} 条，也可滚动鼠标加载）
                      </button>
                    )}
                  </div>
                </div>
              );
            })()}
          </div>
        )}

        {activeTab === 'forum' && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <div
                  style={{
                    display: 'inline-flex',
                    background: '#0f1523',
                    border: '1px solid var(--border)',
                    borderRadius: 999,
                    padding: 3,
                    gap: 3,
                  }}
                >
                  {[
                    { key: 'new' as const, label: '新帖' },
                    { key: 'hot' as const, label: '热帖' },
                  ].map((opt) => (
                    <button
                      key={opt.key}
                      onClick={() => {
                        if (forumSort === opt.key) return;
                        setForumSort(opt.key);
                        setForumLoading(true);
                        api
                          .getMarketForum(symbol, false, opt.key)
                          .then((res) => setForumData(res))
                          .catch(() => setForumData({ items: [] }))
                          .finally(() => setForumLoading(false));
                      }}
                      style={{
                        border: 'none',
                        borderRadius: 999,
                        padding: '4px 12px',
                        fontSize: 12,
                        fontWeight: 600,
                        cursor: 'pointer',
                        background: forumSort === opt.key ? 'rgba(59, 130, 246, 0.25)' : 'transparent',
                        color: forumSort === opt.key ? '#60a5fa' : 'var(--text-muted)',
                      }}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
                <span className="metric-label">
                  {forumSort === 'new' ? '近30天按时间最新' : '近半年高观点热帖'}（已过滤空水帖/分页/无关吐槽）
                </span>
                {['ALL', 'Seeking Alpha', 'Reddit 投研', 'Investing.com', 'Motley Fool', 'Substack 专栏', '富途牛牛', '雪球', '老虎社区', 'X (Twitter)'].map((pf) => (
                  <button
                    key={pf}
                    className={`btn ${forumFilter === pf ? 'btn-primary' : ''}`}
                    style={{ padding: '4px 10px', fontSize: 12 }}
                    onClick={() => {
                      setForumFilter(pf);
                      setForumVisibleCount(10);
                    }}
                  >
                    {pf === 'ALL' ? '全部平台' : pf}
                  </button>
                ))}
              </div>
              <button
                className="btn"
                disabled={forumLoading}
                onClick={() => {
                  setForumLoading(true);
                  api
                    .getMarketForum(symbol, true, forumSort)
                    .then((res) => setForumData(res))
                    .finally(() => setForumLoading(false));
                }}
              >
                <RefreshCw size={14} /> {forumLoading ? '拉取翻译中...' : '刷新热帖'}
              </button>
            </div>
            {forumLoading && !forumData ? (
              <div className="metric-label" style={{ padding: 24, textAlign: 'center' }}>
                正在聚合 Seeking Alpha、Reddit 投研、Investing.com、Motley Fool、Substack 及中文社区高观点讨论并翻译中文...
              </div>
            ) : (() => {
              const allForum = (forumData?.items || []).filter(
                (it) => forumFilter === 'ALL' || it.platform === forumFilter,
              );
              const shownForum = allForum.slice(0, forumVisibleCount);
              const hasMoreForum = forumVisibleCount < allForum.length;
              return (
                <div>
                  <div
                    onScroll={(e) => {
                      const el = e.currentTarget;
                      if (hasMoreForum && el.scrollTop + el.clientHeight >= el.scrollHeight - 40) {
                        setForumVisibleCount((c) => Math.min(allForum.length, c + 10));
                      }
                    }}
                    style={{
                      maxHeight: 680,
                      overflowY: 'auto',
                      paddingRight: 6,
                    }}
                  >
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(420px, 1fr))', gap: 12 }}>
                      {shownForum.map((item, idx) => {
                        const cardKey = `forum_${forumSort}_${idx}`;
                        const fullSummary = item.summary_zh || item.summary || '';
                        const isLong = fullSummary.length > 110;
                        const isExpanded = Boolean(expandedCards[cardKey]);
                        return (
                          <div
                            key={idx}
                            style={{
                              background: '#0f1523',
                              border: '1px solid var(--border)',
                              borderRadius: 10,
                              padding: 14,
                              display: 'flex',
                              flexDirection: 'column',
                              justifyContent: 'space-between',
                              gap: 8,
                            }}
                          >
                            <div>
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                                  <span
                                    className={`badge ${
                                      item.platform === '雪球'
                                        ? 'badge-amber'
                                        : item.platform === 'Seeking Alpha'
                                          ? 'badge-green'
                                          : item.platform === '富途牛牛'
                                            ? 'badge-purple'
                                            : item.platform === '老虎社区'
                                              ? 'badge-red'
                                              : 'badge-blue'
                                    }`}
                                  >
                                    {item.platform}
                                  </span>
                                  {item.translated && <span className="badge badge-purple">已译中文</span>}
                                </div>
                                <span
                                  className={`badge ${
                                    item.sentiment_hint === 'positive'
                                      ? 'badge-green'
                                      : item.sentiment_hint === 'negative'
                                        ? 'badge-red'
                                        : 'badge-amber'
                                  }`}
                                >
                                  {item.sentiment_hint === 'positive' ? '看多' : item.sentiment_hint === 'negative' ? '看空' : '讨论'}
                                </span>
                              </div>
                              <div style={{ fontSize: 14, fontWeight: 600, lineHeight: 1.45, color: '#f8fafc', marginBottom: 4 }}>
                                {item.title_zh || item.title}
                              </div>
                              {item.translated && item.title && item.title_zh !== item.title && (
                                <div className="metric-label" style={{ fontSize: 11, marginBottom: 6 }}>
                                  原文：{item.title}
                                </div>
                              )}
                              {fullSummary && (
                                <div style={{ fontSize: 12, color: '#cbd5e1', lineHeight: 1.55 }}>
                                  {isLong && !isExpanded ? `${fullSummary.slice(0, 110)}...` : fullSummary}
                                  {isLong && (
                                    <button
                                      onClick={() => setExpandedCards((p) => ({ ...p, [cardKey]: !isExpanded }))}
                                      style={{
                                        background: 'none',
                                        border: 'none',
                                        color: '#60a5fa',
                                        cursor: 'pointer',
                                        fontSize: 12,
                                        marginLeft: 6,
                                        padding: 0,
                                      }}
                                    >
                                      {isExpanded ? '收起' : '展开更多'}
                                    </button>
                                  )}
                                </div>
                              )}
                            </div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4 }}>
                              <span className="metric-label">{item.published_at || ''}</span>
                              {item.url && (
                                <a
                                  href={item.url}
                                  target="_blank"
                                  rel="noreferrer"
                                  style={{ color: '#60a5fa', fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4, textDecoration: 'none' }}
                                >
                                  前往原帖 <ExternalLink size={12} />
                                </a>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 12, marginTop: 12 }}>
                    <span className="metric-label">
                      已显示 {shownForum.length} / {allForum.length} 条讨论
                    </span>
                    {hasMoreForum && (
                      <button
                        className="btn"
                        style={{ padding: '5px 14px', fontSize: 12 }}
                        onClick={() => setForumVisibleCount((c) => Math.min(allForum.length, c + 10))}
                      >
                        点击加载更多（还有 {allForum.length - shownForum.length} 条，也可滚动鼠标加载）
                      </button>
                    )}
                  </div>
                </div>
              );
            })()}
          </div>
        )}

        {activeTab === 'chart' && (
          <>
        {/* Toolbar Row 2: Timeframe Selector (syncs BOTH Main + Top 3 Indices) */}
        <div style={{ display: 'flex', gap: 6, marginBottom: 10, flexWrap: 'wrap', alignItems: 'center' }}>
          <span className="metric-label" style={{ marginRight: 4 }}>周期联动：</span>
          {INTERVALS.map((iv) => (
            <button
              key={iv.value}
              className={`btn ${interval === iv.value ? 'btn-primary' : ''}`}
              style={{ padding: '5px 11px', fontSize: 12 }}
              onClick={() => setIntervalOpt(iv.value)}
            >
              {iv.label}
            </button>
          ))}
        </div>

        {/* Toolbar Row 3: Customer-Selectable Main Overlays & Sub-Indicators */}
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: 8,
            marginBottom: 12,
            padding: '10px 12px',
            background: 'var(--bg-elevated)',
            borderRadius: 8,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
            <span className="metric-label" style={{ minWidth: 62 }}>主图自选：</span>
            {OVERLAY_OPTIONS.map((opt) => {
              const on = activeOverlays.includes(opt.key);
              return (
                <button
                  key={opt.key}
                  onClick={() => toggleOverlay(opt.key)}
                  style={{
                    padding: '3px 9px',
                    borderRadius: 6,
                    border: `1px solid ${on ? opt.color : 'var(--border)'}`,
                    background: on ? 'rgba(59,130,246,0.16)' : 'transparent',
                    color: on ? opt.color : 'var(--text-muted)',
                    fontSize: 12,
                    cursor: 'pointer',
                  }}
                >
                  {on ? '✓ ' : '+ '}
                  {opt.label}
                </button>
              );
            })}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
            <span className="metric-label" style={{ minWidth: 62 }}>副图自选：</span>
            {SUB_INDICATOR_OPTIONS.map((opt) => {
              const on = activeSubs.includes(opt.key);
              return (
                <button
                  key={opt.key}
                  onClick={() => toggleSub(opt.key)}
                  style={{
                    padding: '3px 9px',
                    borderRadius: 6,
                    border: `1px solid ${on ? '#3b82f6' : 'var(--border)'}`,
                    background: on ? 'rgba(59,130,246,0.2)' : 'transparent',
                    color: on ? '#93c5fd' : 'var(--text-muted)',
                    fontSize: 12,
                    cursor: 'pointer',
                  }}
                >
                  {on ? '✓ ' : '+ '}
                  {opt.label}
                </button>
              );
            })}
            {customIndList.map((ci) => {
              const on = activeCustomIds.includes(ci.id);
              return (
                <button
                  key={ci.id}
                  onClick={() => toggleCustomSub(ci.id)}
                  style={{
                    padding: '3px 9px',
                    borderRadius: 6,
                    border: `1px solid ${on ? '#10b981' : 'var(--border)'}`,
                    background: on ? 'rgba(16,185,129,0.2)' : 'transparent',
                    color: on ? '#6ee7b7' : 'var(--text-muted)',
                    fontSize: 12,
                    cursor: 'pointer',
                  }}
                  title="自定义导入公式副图"
                >
                  {on ? '✓ ' : '+ '}
                  {ci.name}
                </button>
              );
            })}
            <button
              onClick={() => setShowFormulaBox((v) => !v)}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 4,
                padding: '3px 9px',
                borderRadius: 6,
                border: '1px dashed #38bdf8',
                background: showFormulaBox ? 'rgba(56,189,248,0.18)' : 'transparent',
                color: '#38bdf8',
                fontSize: 12,
                cursor: 'pointer',
              }}
            >
              <Code2 size={12} /> 贴入公式画副图
            </button>
          </div>
        </div>

        {/* Inline TradingView / Futu Style Formula Plotter Drawer */}
        {showFormulaBox && (
          <div
            style={{
              marginBottom: 12,
              padding: 12,
              borderRadius: 8,
              border: '1px solid #38bdf8',
              background: '#0f1523',
            }}
          >
            <div style={{ display: 'flex', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
              <input
                value={formulaId}
                onChange={(e) => setFormulaId(e.target.value)}
                placeholder="公式 ID (英文)"
                style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '6px 8px', borderRadius: 6, fontSize: 12 }}
              />
              <input
                value={formulaName}
                onChange={(e) => setFormulaName(e.target.value)}
                placeholder="副图显示名称"
                style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '6px 8px', borderRadius: 6, fontSize: 12, minWidth: 200 }}
              />
              <button className="btn btn-primary" style={{ padding: '5px 12px', fontSize: 12 }} onClick={handleSaveAndPlotFormula}>
                保存并画到副图
              </button>
            </div>
            <textarea
              rows={8}
              value={formulaCode}
              onChange={(e) => setFormulaCode(e.target.value)}
              style={{
                width: '100%',
                background: 'var(--bg-elevated)',
                border: '1px solid var(--border)',
                color: 'var(--text)',
                borderRadius: 6,
                padding: 8,
                fontFamily: 'Consolas, Menlo, monospace',
                fontSize: 12,
              }}
            />
            {formulaErr && <div className="neg" style={{ fontSize: 12, marginTop: 6 }}>{formulaErr}</div>}
          </div>
        )}

        {/* Monthly Trend Main-Chart Strategy Summary & Click-to-Inspect Buy-Point Panel */}
        {activeOverlays.includes('MONTHLY_TREND') && (
          <div style={{ marginBottom: 10 }}>
            {interval !== '1D' ? (
              <div className="metric-label" style={{ padding: '6px 10px', background: '#0f1523', borderRadius: 8, border: '1px solid var(--border)' }}>
                ℹ️ 「月线趋势买卖 (B/S+止损)」主图指标仅在 <b>日K</b> 周期下显示，请点击上方「日K」查看买卖箭头、动态止损线及点击买点查看胜率与盈亏比。
              </div>
            ) : chartPayload?.monthly_trend_overlay?.enabled ? (() => {
              const ov = chartPayload.monthly_trend_overlay;
              const sum = ov.summary || {};
              const tradesArr: any[] = ov.trades || [];
              const recentTrades = [...tradesArr].reverse().slice(0, 6);
              return (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                      flexWrap: 'wrap',
                      background: '#0f1523',
                      border: '1px solid rgba(16, 185, 129, 0.35)',
                      borderRadius: 8,
                      padding: '8px 12px',
                      fontSize: 12,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                      <span
                        className={`badge ${
                          sum.current_monthly_grade === 'A_M3'
                            ? 'badge-green'
                            : sum.current_monthly_grade === 'B_M4'
                              ? 'badge-purple'
                              : 'badge-amber'
                        }`}
                      >
                        月线MACD: {sum.current_monthly_label || '-'}
                      </span>
                      <span>
                        全周期胜率: <b className="pos">{((sum.win_rate || 0) * 100).toFixed(1)}%</b>
                      </span>
                      <span>
                        盈亏比 PF: <b style={{ color: '#38bdf8' }}>{sum.profit_factor ?? 0}</b>
                      </span>
                      <span>
                        均盈/均亏:{' '}
                        <b className="pos">+{((sum.avg_win_pct || 0) * 100).toFixed(1)}%</b> /{' '}
                        <b className="neg">{((sum.avg_loss_pct || 0) * 100).toFixed(1)}%</b>
                      </span>
                      <span>
                        样本: <b>{sum.closed_trades ?? 0}笔</b> (均持 {sum.avg_hold_days ?? 0}天)
                      </span>
                      {sum.active_stop_price != null && (
                        <span>
                          当前止损位: <b className="neg">${sum.active_stop_price}</b>
                        </span>
                      )}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <span className="metric-label">点击买点查胜率/盈亏比:</span>
                      {recentTrades.map((t: any) => (
                        <button
                          key={t.id}
                          onClick={() => setSelectedTrade(t)}
                          className={`btn ${selectedTrade?.id === t.id ? 'btn-primary' : ''}`}
                          style={{ padding: '2px 8px', fontSize: 11 }}
                        >
                          {t.entry_time} 买B
                        </button>
                      ))}
                    </div>
                  </div>

                  {selectedTrade && (
                    <div
                      style={{
                        background: 'rgba(15, 23, 42, 0.92)',
                        border: '1px solid #38bdf8',
                        borderRadius: 8,
                        padding: '10px 14px',
                        fontSize: 12,
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <b style={{ fontSize: 13, color: '#38bdf8' }}>
                            买点信号详情 · {selectedTrade.entry_time} @ ${selectedTrade.entry_price}
                          </b>
                          <span className={`badge ${selectedTrade.monthly_grade === 'A_M3' ? 'badge-green' : 'badge-purple'}`}>
                            {selectedTrade.monthly_label}
                          </span>
                          <span
                            className={`badge ${
                              selectedTrade.entry_tier === 'comfort_full' || selectedTrade.entry_tier === 'delayed_pullback_full'
                                ? 'badge-green'
                                : selectedTrade.entry_tier === 'momentum_half'
                                  ? 'badge-amber'
                                  : 'badge-red'
                            }`}
                          >
                            {selectedTrade.tier_label} (乖离 {(selectedTrade.dist_to_ma20_pct * 100).toFixed(1)}%)
                          </span>
                        </div>
                        <button
                          onClick={() => setSelectedTrade(null)}
                          style={{ background: 'none', border: 'none', color: '#94a3b8', cursor: 'pointer', fontSize: 14 }}
                        >
                          ✕
                        </button>
                      </div>
                      <div className="grid grid-2" style={{ gap: 12 }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <div>
                            <span className="metric-label">初始 2×ATR 止损位：</span>
                            <b className="neg">${selectedTrade.initial_stop} ({(selectedTrade.stop_pct * 100).toFixed(1)}%)</b>
                            <span className="metric-label" style={{ marginLeft: 10 }}>+2R 保本触发价：</span>
                            <b>${selectedTrade.breakeven_trigger_price}</b>
                            {selectedTrade.breakeven_reached && <span className="badge badge-green" style={{ marginLeft: 6 }}>已触发保本</span>}
                          </div>
                          <div>
                            <span className="metric-label">当前/最终止损位：</span>
                            <b className="neg">${selectedTrade.current_stop}</b>
                            <span className="metric-label" style={{ marginLeft: 10 }}>持仓天数：</span>
                            <b>{selectedTrade.hold_days} 交易日</b>
                          </div>
                          <div>
                            {selectedTrade.status === 'open' ? (
                              <span>
                                <span className="metric-label">状态：</span>
                                <span className="badge badge-blue">当前持仓中</span>{' '}
                                <b className={(selectedTrade.unrealized_pct || 0) >= 0 ? 'pos' : 'neg'}>
                                  浮盈 {((selectedTrade.unrealized_pct || 0) * 100).toFixed(2)}% ({selectedTrade.unrealized_r >= 0 ? '+' : ''}{selectedTrade.unrealized_r}R)
                                </b>
                              </span>
                            ) : (
                              <span>
                                <span className="metric-label">卖出结果：</span>
                                <b>{selectedTrade.exit_time} @ ${selectedTrade.exit_price}</b> ({selectedTrade.exit_reason}) ·{' '}
                                <b className={(selectedTrade.return_pct || 0) >= 0 ? 'pos' : 'neg'}>
                                  {((selectedTrade.return_pct || 0) * 100).toFixed(2)}% ({selectedTrade.r_multiple >= 0 ? '+' : ''}{selectedTrade.r_multiple}R)
                                </b>
                              </span>
                            )}
                          </div>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <div>
                            <span className="metric-label">本股全周期统计：</span>
                            胜率 <b className="pos">{((sum.win_rate || 0) * 100).toFixed(1)}%</b> · 盈亏比 PF{' '}
                            <b style={{ color: '#38bdf8' }}>{sum.profit_factor ?? 0}</b> · 单笔期望{' '}
                            <b className={(sum.avg_return_pct || 0) >= 0 ? 'pos' : 'neg'}>
                              {((sum.avg_return_pct || 0) * 100).toFixed(2)}%
                            </b>{' '}
                            ({sum.closed_trades ?? 0} 笔)
                          </div>
                          <div>
                            <span className="metric-label">截至该买点前（严格因果）统计：</span>
                            {selectedTrade.prior_trades_count > 0 ? (
                              <>
                                历史 {selectedTrade.prior_trades_count} 笔 · 胜率{' '}
                                <b>{((selectedTrade.prior_win_rate || 0) * 100).toFixed(1)}%</b> · 盈亏比 PF{' '}
                                <b>{selectedTrade.prior_profit_factor}</b>
                              </>
                            ) : (
                              <span>本股首个历史样本买点</span>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              );
            })() : null}
          </div>
        )}

        {/* Split Area: Left = Main Candlestick + Sub-Charts, Right = Stock/ETF Watchlist Pool */}
        <div style={{ display: 'flex', gap: 14, alignItems: 'flex-start', width: '100%', minWidth: 0, maxWidth: '100%' }}>
          <div style={{ flex: 1, minWidth: 0, overflow: 'hidden' }}>
            {/* Main Candlestick Chart + Floating OHLC Crosshair Legend */}
            <div style={{ position: 'relative', width: '100%', height: 410 }}>
              {(() => {
                const candlesArr = chartPayload?.candles || [];
                const latestBar = candlesArr.length > 0 ? candlesArr[candlesArr.length - 1] : null;
                const prevBar = candlesArr.length > 1 ? candlesArr[candlesArr.length - 2] : latestBar;
                const latestPct =
                  latestBar && prevBar && prevBar.close > 0
                    ? (latestBar.close / prevBar.close - 1) * 100
                    : 0;
                const bar = hoveredCandle || (latestBar ? { ...latestBar, pct: latestPct } : null);
                if (!bar) return null;
                const isUp = bar.close >= bar.open;
                const valColor = isUp ? '#10b981' : '#ef4444';
                return (
                  <div
                    style={{
                      position: 'absolute',
                      top: 8,
                      left: 10,
                      zIndex: 10,
                      pointerEvents: 'none',
                      display: 'flex',
                      alignItems: 'center',
                      gap: 12,
                      flexWrap: 'wrap',
                      background: 'rgba(11, 16, 28, 0.78)',
                      border: '1px solid rgba(37, 48, 71, 0.85)',
                      borderRadius: 6,
                      padding: '4px 10px',
                      fontSize: 12,
                      backdropFilter: 'blur(4px)',
                    }}
                  >
                    <span style={{ color: '#94a3b8' }}>
                      {hoveredCandle ? '' : '最新 '}
                      {formatCandleTime(bar.time)}
                    </span>
                    <span>
                      <span style={{ color: '#94a3b8', marginRight: 3 }}>开</span>
                      <b style={{ color: valColor }}>{Number(bar.open).toFixed(2)}</b>
                    </span>
                    <span>
                      <span style={{ color: '#94a3b8', marginRight: 3 }}>高</span>
                      <b style={{ color: valColor }}>{Number(bar.high).toFixed(2)}</b>
                    </span>
                    <span>
                      <span style={{ color: '#94a3b8', marginRight: 3 }}>低</span>
                      <b style={{ color: valColor }}>{Number(bar.low).toFixed(2)}</b>
                    </span>
                    <span>
                      <span style={{ color: '#94a3b8', marginRight: 3 }}>收</span>
                      <b style={{ color: valColor }}>{Number(bar.close).toFixed(2)}</b>
                    </span>
                    {bar.pct !== undefined && (
                      <span style={{ color: bar.pct >= 0 ? '#10b981' : '#ef4444', fontWeight: 600 }}>
                        {bar.pct >= 0 ? '+' : ''}
                        {Number(bar.pct).toFixed(2)}%
                      </span>
                    )}
                    {bar.volume !== undefined && (
                      <span>
                        <span style={{ color: '#94a3b8', marginRight: 3 }}>量</span>
                        <span style={{ color: '#cbd5e1' }}>{formatVolume(bar.volume)}</span>
                      </span>
                    )}
                  </div>
                );
              })()}
              {buyPointMetrics && (
                <div
                  style={{
                    display: 'flex',
                    flexWrap: 'wrap',
                    alignItems: 'center',
                    gap: 8,
                    padding: '6px 10px',
                    marginBottom: 8,
                    borderRadius: 6,
                    border: buyPointMetrics.b1Ready
                      ? '1px solid rgba(16, 185, 129, 0.45)'
                      : '1px solid rgba(148, 163, 184, 0.2)',
                    background: buyPointMetrics.b1Ready
                      ? 'rgba(16, 185, 129, 0.1)'
                      : 'rgba(15, 23, 42, 0.55)',
                    fontSize: 12,
                  }}
                >
                  <span
                    style={{
                      fontWeight: 600,
                      color: buyPointMetrics.b1Ready ? '#34d399' : '#fbbf24',
                    }}
                  >
                    {buyPointMetrics.b1Ready
                      ? '🚀 B1 买点就绪 (5/5)'
                      : `👀 B1 监控 (${buyPointMetrics.passedCount}/5)`}
                  </span>
                  <span style={{ color: buyPointMetrics.bbSqueezeOk ? '#34d399' : '#94a3b8' }}>
                    {buyPointMetrics.bbSqueezeOk ? '✓' : '✕'} 布林收口(q40):{' '}
                    <b>{buyPointMetrics.bbPctRank !== null ? `${buyPointMetrics.bbPctRank}%分位` : '--'}</b>
                  </span>
                  <span style={{ color: buyPointMetrics.breakoutOk ? '#34d399' : '#94a3b8' }}>
                    {buyPointMetrics.breakoutOk ? '✓' : '✕'} 破20日高:{' '}
                    <b>
                      ${buyPointMetrics.prevHigh20.toFixed(2)} (
                      {buyPointMetrics.gapToBreakPct >= 0 ? '+' : ''}
                      {buyPointMetrics.gapToBreakPct.toFixed(1)}%)
                    </b>
                  </span>
                  <span style={{ color: buyPointMetrics.rvolOk ? '#34d399' : '#94a3b8' }}>
                    {buyPointMetrics.rvolOk ? '✓' : '✕'} 量比RVOL:{' '}
                    <b>{buyPointMetrics.rvol.toFixed(2)}x</b>
                  </span>
                  <span style={{ color: buyPointMetrics.dist20Ok ? '#34d399' : '#f87171' }}>
                    {buyPointMetrics.dist20Ok ? '✓' : '✕'} 距MA20:{' '}
                    <b>
                      {buyPointMetrics.dist20Pct >= 0 ? '+' : ''}
                      {buyPointMetrics.dist20Pct.toFixed(1)}%
                    </b>
                  </span>
                  <span style={{ color: buyPointMetrics.trendOk ? '#34d399' : '#f87171' }}>
                    {buyPointMetrics.trendOk ? '✓' : '✕'}{' '}
                    <b>
                      {buyPointMetrics.ma5AboveMa20 ? 'MA5≥MA20' : 'MA5<MA20'} ·{' '}
                      {buyPointMetrics.trendOk ? '站稳MA50' : '低于MA50'}
                    </b>
                  </span>
                  {buyPointMetrics.isWeakB1Sector && (
                    <span
                      style={{
                        color: '#fbbf24',
                        background: 'rgba(245, 158, 11, 0.14)',
                        border: '1px solid rgba(245, 158, 11, 0.4)',
                        borderRadius: 4,
                        padding: '1px 6px',
                      }}
                    >
                      ⚠️ B1弱势行业({buyPointMetrics.sectorStr})
                    </span>
                  )}
                  {buyPointMetrics.isBigOpenGap && buyPointMetrics.openGapPct !== null && (
                    <span
                      style={{
                        color: '#fbbf24',
                        background: 'rgba(245, 158, 11, 0.14)',
                        border: '1px solid rgba(245, 158, 11, 0.4)',
                        borderRadius: 4,
                        padding: '1px 6px',
                      }}
                    >
                      ⚠️ 开盘高开 +{buyPointMetrics.openGapPct.toFixed(1)}% (&gt;1.5%)
                    </span>
                  )}
                  {buyPointMetrics.stop3Atr !== null && buyPointMetrics.stopPct !== null && (
                    <span style={{ color: '#f87171', marginLeft: 'auto' }}>
                      3×ATR止损参考:{' '}
                      <b>
                        ${buyPointMetrics.stop3Atr.toFixed(2)} (-{buyPointMetrics.stopPct.toFixed(1)}%)
                      </b>
                    </span>
                  )}
                </div>
              )}
              <div ref={mainChartRef} style={{ width: '100%', height: 410 }} />
            </div>

            {/* Dynamic Customer-Selected Sub-Charts (100% synced with Main Chart) */}
            {activeSubs.map((subKey) => {
              const meta = SUB_INDICATOR_OPTIONS.find((x) => x.key === subKey);
              return (
                <div key={subKey} style={{ marginTop: 10 }}>
                  <div className="metric-label" style={{ marginBottom: 4 }}>
                    {meta?.subtitle}（已与主图双向同步缩放）
                  </div>
                  <div
                    ref={(el) => {
                      subChartRefs.current[subKey] = el;
                    }}
                    style={{ width: '100%', height: subKey === 'MACD' ? 210 : subKey === 'OBOS' ? 195 : 145 }}
                  />
                </div>
              );
            })}

            {/* Custom Formula Sub-Charts */}
            {activeCustomIds.map((cid) => {
              const ciMeta = customIndList.find((x) => x.id === cid);
              const pdata = customPlotData[cid];
              return (
                <div key={`custom_${cid}`} style={{ marginTop: 10 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                    <div className="metric-label">
                      自定义公式副图：{ciMeta?.name || cid}（已与主图双向同步缩放）
                    </div>
                    {pdata && (
                      <span className={`badge ${pdata.signal === 'buy' ? 'badge-green' : pdata.signal === 'sell' ? 'badge-red' : 'badge-amber'}`}>
                        信号: {String(pdata.signal).toUpperCase()} · {pdata.reason}
                      </span>
                    )}
                  </div>
                  <div
                    ref={(el) => {
                      subChartRefs.current[`custom_${cid}`] = el;
                    }}
                    style={{ width: '100%', height: 150 }}
                  />
                </div>
              );
            })}
          </div>

          {showPoolPanel && config && (() => {
            const AUTO_CATEGORIES = ['软件', '半导体', '金融', '医药', '科技', '传统行业', '中概股'] as const;
            const isSystemStocks = activeGroupId === 'stocks';
            const isSystemEtfs = activeGroupId === 'etfs';
            const isAutoCategory = activeGroupId.startsWith('cat:');
            const activeCatName = isAutoCategory ? activeGroupId.slice(4) : '';
            const activeCustom = customGroups.find((g) => g.id === activeGroupId);

            // Group stocks by auto-classified industry
            const catBuckets: Record<string, string[]> = {};
            AUTO_CATEGORIES.forEach((c) => {
              catBuckets[c] = [];
            });
            config.universe.stocks.forEach((sym) => {
              const cat = poolMetaMap[sym]?.category;
              if (cat && catBuckets[cat]) {
                catBuckets[cat].push(sym);
              }
            });

            const rawSymbols = isSystemStocks
              ? config.universe.stocks
              : isSystemEtfs
                ? config.universe.etfs
                : isAutoCategory
                  ? catBuckets[activeCatName] || []
                  : activeCustom?.symbols || [];

            const qFilter = poolFilter.trim().toLowerCase();
            const filtered = rawSymbols.filter((s) => {
              if (!qFilter) return true;
              const cname = (poolMetaMap[s]?.name || '').toLowerCase();
              return s.toLowerCase().includes(qFilter) || cname.includes(qFilter);
            });
            const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
            const safePage = Math.min(poolPage, totalPages);
            const pagedSymbols = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

            return (
              <aside
                style={{
                  width: 245,
                  minWidth: 245,
                  flexShrink: 0,
                  background: '#0f1523',
                  border: '1px solid var(--border)',
                  borderRadius: 10,
                  padding: 10,
                  userSelect: 'none',
                  display: 'flex',
                  flexDirection: 'column',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                  <b style={{ fontSize: 13 }}>自选股票池</b>
                  <button
                    onClick={() => setCreatingGroup((v) => !v)}
                    style={{
                      background: 'var(--bg-elevated)',
                      border: '1px solid var(--border)',
                      color: '#93c5fd',
                      borderRadius: 6,
                      padding: '2px 7px',
                      fontSize: 11,
                      cursor: 'pointer',
                    }}
                    title="新建自定义股票分组标签"
                  >
                    + 新建标签
                  </button>
                </div>

                {creatingGroup && (
                  <div style={{ display: 'flex', gap: 4, marginBottom: 8 }}>
                    <input
                      value={newGroupName}
                      onChange={(e) => setNewGroupName(e.target.value)}
                      onKeyDown={(e) => e.key === 'Enter' && createCustomGroup()}
                      placeholder="组名如: 财报观察"
                      style={{
                        flex: 1,
                        minWidth: 0,
                        background: 'var(--bg-elevated)',
                        border: '1px solid var(--accent)',
                        borderRadius: 6,
                        color: 'var(--text)',
                        padding: '4px 7px',
                        fontSize: 12,
                      }}
                    />
                    <button className="btn btn-primary" style={{ padding: '4px 8px', fontSize: 11 }} onClick={createCustomGroup}>
                      确定
                    </button>
                  </div>
                )}

                {/* Watchlist Group Tabs: Default US Stocks + ETF + Auto Industry Categories + Custom */}
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginBottom: 8 }}>
                  <button
                    onClick={() => setActiveGroupId('stocks')}
                    style={{
                      padding: '3px 7px',
                      borderRadius: 6,
                      fontSize: 11,
                      cursor: 'pointer',
                      border: `1px solid ${isSystemStocks ? '#3b82f6' : 'var(--border)'}`,
                      background: isSystemStocks ? 'rgba(59,130,246,0.22)' : 'var(--bg-elevated)',
                      color: isSystemStocks ? '#93c5fd' : 'var(--text-muted)',
                    }}
                  >
                    美股 ({config.universe.stocks.length})
                  </button>
                  <button
                    onClick={() => setActiveGroupId('etfs')}
                    style={{
                      padding: '3px 7px',
                      borderRadius: 6,
                      fontSize: 11,
                      cursor: 'pointer',
                      border: `1px solid ${isSystemEtfs ? '#8b5cf6' : 'var(--border)'}`,
                      background: isSystemEtfs ? 'rgba(139,92,246,0.22)' : 'var(--bg-elevated)',
                      color: isSystemEtfs ? '#c4b5fd' : 'var(--text-muted)',
                    }}
                  >
                    ETF ({config.universe.etfs.length})
                  </button>
                  {AUTO_CATEGORIES.map((cat) => {
                    const cnt = catBuckets[cat].length;
                    if (cnt === 0) return null;
                    const active = activeGroupId === `cat:${cat}`;
                    return (
                      <button
                        key={cat}
                        onClick={() => setActiveGroupId(`cat:${cat}`)}
                        style={{
                          padding: '3px 7px',
                          borderRadius: 6,
                          fontSize: 11,
                          cursor: 'pointer',
                          border: `1px solid ${active ? '#f59e0b' : 'var(--border)'}`,
                          background: active ? 'rgba(245,158,11,0.2)' : 'var(--bg-elevated)',
                          color: active ? '#fcd34d' : 'var(--text-muted)',
                        }}
                      >
                        {cat} ({cnt})
                      </button>
                    );
                  })}
                  {customGroups.map((g) => {
                    const active = activeGroupId === g.id;
                    return (
                      <span
                        key={g.id}
                        onClick={() => setActiveGroupId(g.id)}
                        style={{
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: 4,
                          padding: '3px 7px',
                          borderRadius: 6,
                          fontSize: 11,
                          cursor: 'pointer',
                          border: `1px solid ${active ? '#10b981' : 'var(--border)'}`,
                          background: active ? 'rgba(16,185,129,0.2)' : 'var(--bg-elevated)',
                          color: active ? '#6ee7b7' : 'var(--text-muted)',
                        }}
                      >
                        {g.name} ({g.symbols.length})
                        <span
                          onClick={(e) => {
                            e.stopPropagation();
                            deleteCustomGroup(g.id);
                          }}
                          title="删除该分组"
                          style={{ opacity: 0.7, fontWeight: 700 }}
                        >
                          ×
                        </span>
                      </span>
                    );
                  })}
                </div>

                {/* Quick Add Current Ticker to Active Custom Group */}
                {activeCustom && !isIndex && (
                  <button
                    className="btn"
                    style={{ width: '100%', justifyContent: 'center', padding: '5px 8px', fontSize: 11, marginBottom: 8 }}
                    onClick={() => addCurrentToActiveCustomGroup(currentSym)}
                  >
                    + 将 {currentSym} 加入「{activeCustom.name}」
                  </button>
                )}

                <input
                  value={poolFilter}
                  onChange={(e) => setPoolFilter(e.target.value)}
                  placeholder="筛选代码或公司名..."
                  style={{
                    width: '100%',
                    background: 'var(--bg-elevated)',
                    border: '1px solid var(--border)',
                    borderRadius: 6,
                    color: 'var(--text)',
                    padding: '5px 8px',
                    fontSize: 12,
                    marginBottom: 8,
                  }}
                />

                {/* Paginated Symbol Rows with Full Company Name & Category */}
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4, minHeight: 360 }}>
                  {pagedSymbols.length === 0 ? (
                    <div className="metric-label" style={{ textAlign: 'center', padding: '24px 6px' }}>
                      当前分组暂无标的
                    </div>
                  ) : (
                    pagedSymbols.map((s) => {
                      const active = s === currentSym;
                      const meta = poolMetaMap[s];
                      const fullName = meta?.name && meta.name !== s ? meta.name : '';
                      const catTag = meta?.category;
                      const accentColor = isSystemEtfs
                        ? '#8b5cf6'
                        : isAutoCategory
                          ? '#f59e0b'
                          : activeCustom
                            ? '#10b981'
                            : '#3b82f6';
                      return (
                        <div
                          key={s}
                          onClick={() => selectSymbol(s)}
                          onContextMenu={(e) => {
                            e.preventDefault();
                            const x = Math.min(e.clientX, window.innerWidth - 210);
                            const y = Math.min(e.clientY, window.innerHeight - 320);
                            setCtxMenu({ symbol: s, x: Math.max(8, x), y: Math.max(8, y) });
                          }}
                          title={`${s}${fullName ? ` - ${fullName}` : ''}${catTag ? ` [${catTag}]` : ''}（点击看K线 · 右键转到其他组）`}
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            gap: 6,
                            padding: '5px 8px',
                            borderRadius: 6,
                            cursor: 'pointer',
                            background: active ? 'rgba(59,130,246,0.22)' : 'var(--bg-elevated)',
                            border: `1px solid ${active ? accentColor : 'transparent'}`,
                            fontSize: 12,
                          }}
                        >
                          <div style={{ minWidth: 0, flex: 1 }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                              <span style={{ fontWeight: active ? 700 : 600, color: active ? '#fff' : 'var(--text)' }}>
                                {s}
                              </span>
                              {catTag && catTag !== 'ETF' && catTag !== '美股' && !isAutoCategory && (
                                <span
                                  style={{
                                    fontSize: 9.5,
                                    padding: '0 4px',
                                    borderRadius: 4,
                                    background: 'rgba(245,158,11,0.14)',
                                    color: '#fcd34d',
                                    whiteSpace: 'nowrap',
                                  }}
                                >
                                  {catTag}
                                </span>
                              )}
                            </div>
                            {fullName && (
                              <div
                                style={{
                                  fontSize: 10.5,
                                  color: 'var(--text-muted)',
                                  whiteSpace: 'nowrap',
                                  overflow: 'hidden',
                                  textOverflow: 'ellipsis',
                                  marginTop: 1,
                                }}
                              >
                                {fullName}
                              </div>
                            )}
                          </div>
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              if (isSystemStocks || isAutoCategory) {
                                onSaveConfig({
                                  ...config,
                                  universe: {
                                    ...config.universe,
                                    stocks: config.universe.stocks.filter((x) => x !== s),
                                  },
                                });
                              } else if (isSystemEtfs) {
                                onSaveConfig({
                                  ...config,
                                  universe: {
                                    ...config.universe,
                                    etfs: config.universe.etfs.filter((x) => x !== s),
                                  },
                                });
                              } else if (activeCustom) {
                                removeFromCustomGroup(activeCustom.id, s);
                              }
                            }}
                            title={`从当前组移出 ${s}`}
                            style={{ background: 'none', border: 'none', color: 'var(--text-muted)', cursor: 'pointer', padding: '0 2px', flexShrink: 0 }}
                          >
                            ×
                          </button>
                        </div>
                      );
                    })
                  )}
                </div>

                {/* Pagination Bar */}
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    marginTop: 10,
                    paddingTop: 8,
                    borderTop: '1px solid var(--border)',
                    fontSize: 11,
                  }}
                >
                  <button
                    className="btn"
                    style={{ padding: '3px 8px', fontSize: 11 }}
                    disabled={safePage <= 1}
                    onClick={() => setPoolPage((p) => Math.max(1, p - 1))}
                  >
                    上一页
                  </button>
                  <span className="metric-label">
                    {safePage} / {totalPages} 页 (共 {filtered.length})
                  </span>
                  <button
                    className="btn"
                    style={{ padding: '3px 8px', fontSize: 11 }}
                    disabled={safePage >= totalPages}
                    onClick={() => setPoolPage((p) => Math.min(totalPages, p + 1))}
                  >
                    下一页
                  </button>
                </div>

                {/* Right-Click Context Menu to Move Stock to Another Category or Custom Group */}
                {ctxMenu && (
                  <div
                    onClick={(e) => e.stopPropagation()}
                    style={{
                      position: 'fixed',
                      top: ctxMenu.y,
                      left: ctxMenu.x,
                      width: 196,
                      background: '#161f33',
                      border: '1px solid var(--accent)',
                      borderRadius: 8,
                      padding: 6,
                      zIndex: 999,
                      boxShadow: '0 14px 32px rgba(0,0,0,0.6)',
                      fontSize: 12,
                    }}
                  >
                    <div
                      style={{
                        padding: '4px 8px 6px',
                        borderBottom: '1px solid var(--border)',
                        marginBottom: 4,
                        fontWeight: 700,
                        color: '#93c5fd',
                      }}
                    >
                      转移 {ctxMenu.symbol} 到分组
                    </div>
                    <div style={{ fontSize: 10.5, color: 'var(--text-muted)', padding: '2px 8px' }}>
                      行业分类
                    </div>
                    {AUTO_CATEGORIES.map((cat) => {
                      const isCur = poolMetaMap[ctxMenu.symbol]?.category === cat;
                      return (
                        <div
                          key={cat}
                          onClick={() => handleMoveToCategory(ctxMenu.symbol, cat)}
                          style={{
                            padding: '5px 8px',
                            borderRadius: 5,
                            cursor: 'pointer',
                            display: 'flex',
                            justifyContent: 'space-between',
                            background: isCur ? 'rgba(245,158,11,0.18)' : 'transparent',
                            color: isCur ? '#fcd34d' : 'var(--text)',
                          }}
                        >
                          <span>→ {cat}</span>
                          {isCur && <span>✓</span>}
                        </div>
                      );
                    })}
                    {customGroups.length > 0 && (
                      <>
                        <div
                          style={{
                            fontSize: 10.5,
                            color: 'var(--text-muted)',
                            padding: '6px 8px 2px',
                            borderTop: '1px solid var(--border)',
                            marginTop: 4,
                          }}
                        >
                          加入自定义组
                        </div>
                        {customGroups.map((g) => {
                          const hasIt = g.symbols.includes(ctxMenu.symbol);
                          return (
                            <div
                              key={g.id}
                              onClick={() => handleMoveToCustomGroup(ctxMenu.symbol, g.id)}
                              style={{
                                padding: '5px 8px',
                                borderRadius: 5,
                                cursor: 'pointer',
                                display: 'flex',
                                justifyContent: 'space-between',
                                color: hasIt ? '#6ee7b7' : 'var(--text)',
                              }}
                            >
                              <span>+ {g.name}</span>
                              {hasIt && <span>✓</span>}
                            </div>
                          );
                        })}
                      </>
                    )}
                  </div>
                )}
              </aside>
            );
          })()}
        </div>
          </>
        )}
      </div>
    </div>
  );
};
