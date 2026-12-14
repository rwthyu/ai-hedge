import React, { useEffect, useRef, useState } from 'react';
import {
  createChart,
  CandlestickSeries,
  LineSeries,
  HistogramSeries,
  ColorType,
  Time,
} from 'lightweight-charts';
import { Search, Plus, Trash2, RefreshCw } from 'lucide-react';
import { api, StrategyConfig } from '../services/api';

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

const MiniIndexChart: React.FC<{
  indexData: any;
  onSelect: (sym: string) => void;
}> = ({ indexData, onSelect }) => {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !indexData?.candles?.length) return;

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
      timeScale: { borderColor: '#253047', timeVisible: false },
    });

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
      indexData.candles.map((c: any) => ({
        time: c.time as Time,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      })),
    );
    ma20Series.setData(indexData.candles.map((c: any) => ({ time: c.time as Time, value: c.ma20 })));
    ma60Series.setData(indexData.candles.map((c: any) => ({ time: c.time as Time, value: c.ma60 })));
    chart.timeScale().fitContent();

    const onResize = () => {
      if (el) chart.applyOptions({ width: el.clientWidth });
    };
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.remove();
    };
  }, [indexData]);

  const isUp = (indexData?.change_pct ?? 0) >= 0;

  return (
    <div
      className="card"
      style={{ cursor: 'pointer', padding: '12px 14px' }}
      onClick={() => onSelect(indexData.symbol)}
      title="点击在下方主图放大查看"
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 6 }}>
        <b style={{ fontSize: 13 }}>{indexData.label}</b>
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

export const TradingChartPage: React.FC<Props> = ({ config, initialSymbol, onSaveConfig }) => {
  const [indices, setIndices] = useState<any[]>([]);
  const [symbol, setSymbol] = useState<string>(initialSymbol || 'AAPL');
  const [interval, setInterval] = useState<IntervalOpt>('1D');
  const [chartPayload, setChartPayload] = useState<any>(null);
  const [loading, setLoading] = useState(false);

  // Autocomplete search state
  const [query, setQuery] = useState('');
  const [suggestions, setSuggestions] = useState<
    { symbol: string; name: string; asset_type: 'stock' | 'etf'; sector: string }[]
  >([]);
  const [showDropdown, setShowDropdown] = useState(false);

  // Indicator toggles
  const [showMA20, setShowMA20] = useState(true);
  const [showMA60, setShowMA60] = useState(true);
  const [showEMA50, setShowEMA50] = useState(false);
  const [showEMA200, setShowEMA200] = useState(false);
  const [showVolume, setShowVolume] = useState(true);
  const [showMACD, setShowMACD] = useState(true);
  const [showRSI, setShowRSI] = useState(true);
  const [showADX, setShowADX] = useState(false);

  const mainChartRef = useRef<HTMLDivElement | null>(null);
  const macdChartRef = useRef<HTMLDivElement | null>(null);
  const rsiChartRef = useRef<HTMLDivElement | null>(null);
  const adxChartRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (initialSymbol) setSymbol(initialSymbol);
  }, [initialSymbol]);

  useEffect(() => {
    api.getMarketIndices().then((res) => setIndices(res.indices || [])).catch(() => {});
  }, []);

  const loadCandles = async (sym: string, iv: IntervalOpt) => {
    setLoading(true);
    try {
      const data = await api.getMarketCandles(sym, iv);
      setChartPayload(data);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadCandles(symbol, interval);
  }, [symbol, interval]);

  // Debounced ticker autocomplete search
  useEffect(() => {
    const timer = setTimeout(() => {
      if (!showDropdown && !query) return;
      api.searchTickers(query).then((res) => setSuggestions(res.results || [])).catch(() => {});
    }, 150);
    return () => clearTimeout(timer);
  }, [query, showDropdown]);

  // Render Main TradingView Candlestick + MA/EMA + Volume chart
  useEffect(() => {
    const el = mainChartRef.current;
    if (!el || !chartPayload?.candles?.length) return;

    const chart = createChart(el, {
      width: el.clientWidth,
      height: 410,
      layout: {
        background: { type: ColorType.Solid, color: '#0f1523' },
        textColor: '#93a4be',
      },
      grid: {
        vertLines: { color: '#1b2436' },
        horzLines: { color: '#1b2436' },
      },
      crosshair: { mode: 0 },
      rightPriceScale: { borderColor: '#253047' },
      timeScale: {
        borderColor: '#253047',
        timeVisible: Boolean(chartPayload.is_intraday),
      },
    });

    const candles = chartPayload.candles;
    const candleSeries = chart.addSeries(CandlestickSeries, {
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

    if (showVolume) {
      const volSeries = chart.addSeries(HistogramSeries, {
        priceFormat: { type: 'volume' },
        priceScaleId: 'vol',
      });
      chart.priceScale('vol').applyOptions({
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

    if (showMA20) {
      const s = chart.addSeries(LineSeries, { color: '#f59e0b', lineWidth: 2, title: 'MA20' });
      s.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.ma20 })));
    }
    if (showMA60) {
      const s = chart.addSeries(LineSeries, { color: '#8b5cf6', lineWidth: 2, title: 'MA60' });
      s.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.ma60 })));
    }
    if (showEMA50) {
      const s = chart.addSeries(LineSeries, { color: '#38bdf8', lineWidth: 1, title: 'EMA50' });
      s.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.ema50 })));
    }
    if (showEMA200) {
      const s = chart.addSeries(LineSeries, { color: '#ec4899', lineWidth: 1, title: 'EMA200' });
      s.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.ema200 })));
    }

    chart.timeScale().fitContent();
    const onResize = () => {
      if (el) chart.applyOptions({ width: el.clientWidth });
    };
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.remove();
    };
  }, [chartPayload, showMA20, showMA60, showEMA50, showEMA200, showVolume]);

  // Render MACD sub-chart
  useEffect(() => {
    const el = macdChartRef.current;
    if (!showMACD || !el || !chartPayload?.candles?.length) return;
    const chart = createChart(el, {
      width: el.clientWidth,
      height: 150,
      layout: { background: { type: ColorType.Solid, color: '#0f1523' }, textColor: '#93a4be' },
      grid: { vertLines: { color: '#1b2436' }, horzLines: { color: '#1b2436' } },
      rightPriceScale: { borderColor: '#253047' },
      timeScale: { borderColor: '#253047', timeVisible: Boolean(chartPayload.is_intraday) },
    });
    const candles = chartPayload.candles;
    const hist = chart.addSeries(HistogramSeries, {});
    const dif = chart.addSeries(LineSeries, { color: '#3b82f6', lineWidth: 1 });
    const dea = chart.addSeries(LineSeries, { color: '#f59e0b', lineWidth: 1 });
    hist.setData(
      candles.map((c: any) => ({
        time: c.time as Time,
        value: c.macd_hist,
        color: c.macd_hist >= 0 ? 'rgba(16,185,129,0.65)' : 'rgba(239,68,68,0.65)',
      })),
    );
    dif.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.macd })));
    dea.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.macd_signal })));
    chart.timeScale().fitContent();
    const onResize = () => el && chart.applyOptions({ width: el.clientWidth });
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.remove();
    };
  }, [chartPayload, showMACD]);

  // Render RSI(14) sub-chart
  useEffect(() => {
    const el = rsiChartRef.current;
    if (!showRSI || !el || !chartPayload?.candles?.length) return;
    const chart = createChart(el, {
      width: el.clientWidth,
      height: 135,
      layout: { background: { type: ColorType.Solid, color: '#0f1523' }, textColor: '#93a4be' },
      grid: { vertLines: { color: '#1b2436' }, horzLines: { color: '#1b2436' } },
      rightPriceScale: { borderColor: '#253047' },
      timeScale: { borderColor: '#253047', timeVisible: Boolean(chartPayload.is_intraday) },
    });
    const candles = chartPayload.candles;
    const rsi = chart.addSeries(LineSeries, { color: '#a855f7', lineWidth: 2 });
    const ob = chart.addSeries(LineSeries, { color: 'rgba(239,68,68,0.45)', lineWidth: 1, lineStyle: 2 });
    const os = chart.addSeries(LineSeries, { color: 'rgba(16,185,129,0.45)', lineWidth: 1, lineStyle: 2 });
    rsi.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.rsi14 })));
    ob.setData(candles.map((c: any) => ({ time: c.time as Time, value: 70 })));
    os.setData(candles.map((c: any) => ({ time: c.time as Time, value: 30 })));
    chart.timeScale().fitContent();
    const onResize = () => el && chart.applyOptions({ width: el.clientWidth });
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.remove();
    };
  }, [chartPayload, showRSI]);

  // Render ADX(14) sub-chart
  useEffect(() => {
    const el = adxChartRef.current;
    if (!showADX || !el || !chartPayload?.candles?.length) return;
    const chart = createChart(el, {
      width: el.clientWidth,
      height: 135,
      layout: { background: { type: ColorType.Solid, color: '#0f1523' }, textColor: '#93a4be' },
      grid: { vertLines: { color: '#1b2436' }, horzLines: { color: '#1b2436' } },
      rightPriceScale: { borderColor: '#253047' },
      timeScale: { borderColor: '#253047', timeVisible: Boolean(chartPayload.is_intraday) },
    });
    const candles = chartPayload.candles;
    const adx = chart.addSeries(LineSeries, { color: '#22d3ee', lineWidth: 2 });
    const ref25 = chart.addSeries(LineSeries, { color: 'rgba(245,158,11,0.45)', lineWidth: 1, lineStyle: 2 });
    adx.setData(candles.map((c: any) => ({ time: c.time as Time, value: c.adx14 })));
    ref25.setData(candles.map((c: any) => ({ time: c.time as Time, value: 25 })));
    chart.timeScale().fitContent();
    const onResize = () => el && chart.applyOptions({ width: el.clientWidth });
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.remove();
    };
  }, [chartPayload, showADX]);

  const currentSym = (chartPayload?.symbol || symbol).toUpperCase();
  const isIndex = currentSym.startsWith('^');
  const inStocks = Boolean(config?.universe.stocks.includes(currentSym));
  const inEtfs = Boolean(config?.universe.etfs.includes(currentSym));
  const inPool = inStocks || inEtfs;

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
    setSymbol(clean);
    setQuery('');
    setShowDropdown(false);
  };

  return (
    <div className="grid" style={{ gap: 16 }}>
      {/* Upper Section: S&P 500, NASDAQ, PHLX Semiconductor Daily K-Line */}
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <h2 style={{ margin: 0, fontSize: 15 }}>美股三大风向标日 K (标普 500 · 纳斯达克 · 费城半导体)</h2>
          <span className="metric-label">橙线 MA20 · 紫线 MA60 · 点击指数卡片可在下方主图放大</span>
        </div>
        <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 14 }}>
          {indices.map((idx) => (
            <MiniIndexChart key={idx.symbol} indexData={idx} onSelect={selectSymbol} />
          ))}
        </div>
      </div>

      {/* Main TradingView-Style Chart Card */}
      <div className="card" style={{ padding: 16 }}>
        {/* Toolbar Row 1: Search Autocomplete + Company Info + Pool Toggle */}
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 12,
            marginBottom: 14,
            paddingBottom: 12,
            borderBottom: '1px solid var(--border)',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
            {/* Autocomplete Search Input */}
            <div style={{ position: 'relative', width: 290 }}>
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

            {/* Active Ticker Title & Full Company Name */}
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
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
              {chartPayload?.sector && <div className="metric-label">行业/类别：{chartPayload.sector}</div>}
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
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
            <button className="btn" disabled={loading} onClick={() => loadCandles(symbol, interval)}>
              <RefreshCw size={14} /> 刷新
            </button>
          </div>
        </div>

        {/* Toolbar Row 2: Timeframe Selector + Indicator Toggles */}
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 10,
            marginBottom: 12,
          }}
        >
          <div style={{ display: 'flex', gap: 6 }}>
            {INTERVALS.map((iv) => (
              <button
                key={iv.value}
                className={`btn ${interval === iv.value ? 'btn-primary' : ''}`}
                style={{ padding: '5px 11px', fontSize: 12 }}
                onClick={() => setInterval(iv.value)}
              >
                {iv.label}
              </button>
            ))}
          </div>

          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', fontSize: 12, color: 'var(--text-muted)' }}>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showMA20} onChange={(e) => setShowMA20(e.target.checked)} />{' '}
              <span style={{ color: '#f59e0b' }}>MA20</span>
            </label>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showMA60} onChange={(e) => setShowMA60(e.target.checked)} />{' '}
              <span style={{ color: '#8b5cf6' }}>MA60</span>
            </label>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showEMA50} onChange={(e) => setShowEMA50(e.target.checked)} />{' '}
              <span style={{ color: '#38bdf8' }}>EMA50</span>
            </label>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showEMA200} onChange={(e) => setShowEMA200(e.target.checked)} />{' '}
              <span style={{ color: '#ec4899' }}>EMA200</span>
            </label>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showVolume} onChange={(e) => setShowVolume(e.target.checked)} /> 成交量
            </label>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showMACD} onChange={(e) => setShowMACD(e.target.checked)} /> MACD
            </label>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showRSI} onChange={(e) => setShowRSI(e.target.checked)} /> RSI(14)
            </label>
            <label style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={showADX} onChange={(e) => setShowADX(e.target.checked)} /> ADX(14)
            </label>
          </div>
        </div>

        {/* Main Candlestick Chart */}
        <div ref={mainChartRef} style={{ width: '100%', height: 410 }} />

        {/* Sub-Charts */}
        {showMACD && (
          <div style={{ marginTop: 10 }}>
            <div className="metric-label" style={{ marginBottom: 4 }}>MACD (12, 26, 9) · 蓝线 DIF / 橙线 DEA</div>
            <div ref={macdChartRef} style={{ width: '100%', height: 150 }} />
          </div>
        )}
        {showRSI && (
          <div style={{ marginTop: 10 }}>
            <div className="metric-label" style={{ marginBottom: 4 }}>RSI (14) · 虚线 70 超买 / 30 超卖</div>
            <div ref={rsiChartRef} style={{ width: '100%', height: 135 }} />
          </div>
        )}
        {showADX && (
          <div style={{ marginTop: 10 }}>
            <div className="metric-label" style={{ marginBottom: 4 }}>ADX (14) 趋势强度 · 虚线 25 强趋势阈值</div>
            <div ref={adxChartRef} style={{ width: '100%', height: 135 }} />
          </div>
        )}
      </div>
    </div>
  );
};
