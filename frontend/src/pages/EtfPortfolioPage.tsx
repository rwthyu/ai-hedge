import React, { useEffect, useId, useState } from 'react';
import { Shield, TrendingUp, RefreshCw, Save, ArrowUpRight, ArrowDownRight } from 'lucide-react';
import { ResponsiveContainer, PieChart, Pie, Cell, Tooltip, Legend } from 'recharts';
import { api } from '../services/api';
import { etfStaticApi } from '../services/etfStaticAdapter';

const etfApi = import.meta.env.VITE_STANDALONE_ETF === 'true' ? etfStaticApi : api;

interface Props {
  onOpenChart: (symbol: string) => void;
}

const REGIME_META: Record<
  'bull' | 'neutral' | 'bear',
  { label: string; color: string; desc: string }
> = {
  bull: {
    label: '牛市模式 (Bull)',
    color: '#10b981',
    desc: '防守类 50% · 权益大盘 ≤ 40% · 现金 ≥ 10%',
  },
  neutral: {
    label: '震荡市模式 (Neutral)',
    color: '#f59e0b',
    desc: '防守类 55% · 权益大盘 ≤ 25% · 现金 ≥ 20%',
  },
  bear: {
    label: '熊市保守模式 (Bear)',
    color: '#ef4444',
    desc: '防守类 60% · 权益大盘 ≤ 15% · 现金 ≥ 25%',
  },
};

const TemperatureGauge: React.FC<{ value: number; label: string }> = ({ value, label }) => {
  const clamped = Math.max(0, Math.min(100, Number(value || 0)));
  // Map 0..100 to angle -135deg .. +135deg
  const angleDeg = -135 + (clamped / 100) * 270;
  const rad = ((angleDeg - 90) * Math.PI) / 180;
  const cx = 90;
  const cy = 92;
  const needleLen = 54;
  const nx = cx + needleLen * Math.cos(rad);
  const ny = cy + needleLen * Math.sin(rad);

  const rawId = useId();
  const gradId = `gaugeGrad_${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const valColor = clamped < 35 ? '#10b981' : clamped < 68 ? '#f59e0b' : '#ef4444';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', minWidth: 170 }}>
      <svg viewBox="0 0 180 142" width="176" height="138">
        <defs>
          <linearGradient id={gradId} x1="0%" y1="100%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="#10b981" />
            <stop offset="50%" stopColor="#f59e0b" />
            <stop offset="100%" stopColor="#ef4444" />
          </linearGradient>
        </defs>
        {/* Background track */}
        <path
          d="M 38 134 A 66 66 0 1 1 142 134"
          fill="none"
          stroke="#1e293b"
          strokeWidth="12"
          strokeLinecap="round"
        />
        {/* Colored arc */}
        <path
          d="M 38 134 A 66 66 0 1 1 142 134"
          fill="none"
          stroke={`url(#${gradId})`}
          strokeWidth="12"
          strokeLinecap="round"
        />
        {/* Scale labels */}
        <text x="24" y="138" fontSize="9" fill="#64748b">0</text>
        <text x="16" y="76" fontSize="9" fill="#64748b">20</text>
        <text x="84" y="18" fontSize="9" fill="#64748b">50</text>
        <text x="150" y="76" fontSize="9" fill="#64748b">80</text>
        <text x="144" y="138" fontSize="9" fill="#64748b">100</text>
        {/* Needle */}
        <line x1={cx} y1={cy} x2={nx} y2={ny} stroke="#f8fafc" strokeWidth="3" strokeLinecap="round" />
        <circle cx={cx} cy={cy} r="5" fill="#f8fafc" />
        {/* Value */}
        <text x={cx} y="124" textAnchor="middle" fontSize="22" fontWeight="700" fill={valColor}>
          {clamped.toFixed(1)}
          <tspan fontSize="11" fill="#94a3b8">°C</tspan>
        </text>
      </svg>
      <div style={{ fontSize: 12.5, fontWeight: 600, color: '#cbd5e1', marginTop: -4 }}>{label}</div>
    </div>
  );
};

export const EtfPortfolioPage: React.FC<Props> = ({ onOpenChart }) => {
  const [status, setStatus] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // Editable Dual-Sleeve Capital Inputs
  const [totalCap, setTotalCap] = useState<number>(300000);
  const [stockCap, setStockCap] = useState<number>(100000);
  const [etfCap, setEtfCap] = useState<number>(200000);

  // Editable Inverted Pyramid & Monthly DCA Plan State
  const [pyrDraft, setPyrDraft] = useState<any>(null);
  const [dcaDraft, setDcaDraft] = useState<any>(null);

  // Order Ticket State
  const [bucket, setBucket] = useState<'defensive' | 'equity_broad'>('defensive');
  const [symbol, setSymbol] = useState<string>('TLT');
  const [side, setSide] = useState<'buy' | 'sell'>('buy');
  const [amountUsd, setAmountUsd] = useState<number>(20000);

  const syncFromStatus = (data: any) => {
    setStatus(data);
    setTotalCap(data.total_capital_usd);
    setStockCap(data.stock_sleeve.cap_usd);
    setEtfCap(data.etf_sleeve.capital_base_usd);
    if (data.plan?.pyramid) setPyrDraft(data.plan.pyramid);
    if (data.plan?.dca) setDcaDraft(data.plan.dca);
  };

  const loadStatus = async (forceRefresh = false) => {
    setLoading(true);
    setErr(null);
    try {
      const data = await etfApi.getEtfSleeveStatus(forceRefresh);
      syncFromStatus(data);
      if (forceRefresh) {
        setMsg(`已完成增量行情更新（最新行情日：${data.latest_market_date || '-'}），双温度计与诊断已刷新。`);
      }
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleSavePlan = async (resetAnchor = false) => {
    setLoading(true);
    setErr(null);
    try {
      const next = await etfApi.updateEtfSleevePlan({
        pyramid: pyrDraft
          ? {
              enabled: pyrDraft.enabled,
              budget_usd: Number(pyrDraft.budget_usd),
              anchor_price: Number(pyrDraft.anchor_price),
              voo_symbol: pyrDraft.voo_symbol,
              voo_weight: Number(pyrDraft.voo_weight),
              qqq_symbol: pyrDraft.qqq_symbol,
              qqq_weight: Number(pyrDraft.qqq_weight),
              tiers: pyrDraft.tiers.map((t: any) => ({
                tier: t.tier,
                label: t.label,
                drop_pct: Number(t.drop_pct),
                weight: Number(t.weight),
                executed: Boolean(t.executed),
              })),
            }
          : undefined,
        dca: dcaDraft
          ? {
              enabled: dcaDraft.enabled,
              monthly_amount_usd: Number(dcaDraft.monthly_amount_usd),
              dca_day_of_month: Number(dcaDraft.dca_day_of_month),
              rebalance_band_pct: Number(dcaDraft.rebalance_band_pct),
              defensive_symbol: dcaDraft.defensive_symbol,
              equity_symbol: dcaDraft.equity_symbol,
              cash_etf_symbol: dcaDraft.cash_etf_symbol,
              last_dca_month: dcaDraft.last_dca_month || '',
            }
          : undefined,
        reset_anchor_to_live: resetAnchor,
      });
      syncFromStatus(next);
      setMsg(resetAnchor ? '已将倒金字塔基准价重置为今日 SPY 现价并刷新每日建议！' : '倒金字塔与每月定投计划已保存并立即生效！');
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleExecuteSuggestion = async (sug: any) => {
    setLoading(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await etfApi.executeEtfSuggestion({
        symbol: sug.symbol,
        side: sug.side,
        amount_usd: sug.amount_usd,
        bucket: sug.bucket,
        source: sug.source,
        tier: sug.tier,
        inject_cashflow: Boolean(sug.inject_cashflow),
        reason: sug.reason,
        source_label: sug.source_label,
      });
      syncFromStatus(res.status);
      setMsg(
        `已执行「${sug.source_label}」：${sug.side === 'buy' ? '买入' : '卖出'} ${res.order.symbol} ${res.order.qty} 股 @ $${res.order.price}（$${res.order.amount_usd.toLocaleString()}）`,
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleAutoExecute = async (resetFirst = false) => {
    setLoading(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await etfApi.autoExecuteEtf({
        sync_to_alpaca: true,
        sides: ['buy', 'sell'],
        reset_ledger_first: resetFirst,
      });
      syncFromStatus(res.status);
      const count = (res.executed || []).length;
      const skipCount = (res.skipped || []).length;
      setMsg(
        `策略自动执行完成：成功执行 ${count} 笔并同步至 ${status.broker_connected ? 'Alpaca Paper' : '本地账本'}` +
          (skipCount > 0 ? `（跳过 ${skipCount} 笔）` : '') +
          '，已写入买入理由与交易日志。',
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleResetLedger = async () => {
    if (!window.confirm('确认重置本地 ETF 账本为空仓现金状态（以对齐 Alpaca 模拟盘）？')) return;
    setLoading(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await etfApi.resetEtfLedger();
      syncFromStatus(res.status);
      setMsg('已重置本地 ETF 账本为空仓现金状态。');
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleHistoryYearsChange = async (years: 10 | 15) => {
    setLoading(true);
    setErr(null);
    setMsg(null);
    try {
      const next = await etfApi.updateEtfSleeveConfig({ market_temp_history_years: years });
      syncFromStatus(next);
      setMsg(
        `已切换至 ${years} 年历史周期（本地已补齐 ${next.data_start_date || '-'} ~ ${next.latest_market_date || '-'} 共 ${next.data_bars || 0} 交易日，后续刷新将自动智能补齐）。`,
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadStatus(false);
  }, []);

  const handleSwitchStrategyMode = async (mode: 'strategy_a' | 'strategy_b' | 'strategy_c', label: string) => {
    setLoading(true);
    setErr(null);
    try {
      const next = await etfApi.updateEtfSleevePlan({ strategy_mode: mode });
      syncFromStatus(next);
      const adjNote = next?.strategy_guidance?.rule_adjustment_note || '';
      setMsg(`已切换至「${label}」${adjNote ? `：${adjNote}` : ''}`);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleSwitchRegime = async (regime: 'bull' | 'neutral' | 'bear') => {
    setLoading(true);
    setErr(null);
    try {
      const next = await etfApi.updateEtfSleeveConfig({ active_regime: regime });
      syncFromStatus(next);
      setMsg(`已切换至「${REGIME_META[regime].label}」：${REGIME_META[regime].desc}`);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleSaveCapital = async () => {
    setLoading(true);
    setErr(null);
    try {
      const next = await etfApi.updateEtfSleeveConfig({
        total_capital_usd: totalCap,
        stock_sleeve_cap_usd: stockCap,
        etf_sleeve_capital_usd: etfCap,
      });
      syncFromStatus(next);
      setMsg(`双仓资金配额已更新：总资金 $${totalCap.toLocaleString()} = 股票仓上限 $${stockCap.toLocaleString()} + ETF 仓 $${etfCap.toLocaleString()}`);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  const handleSubmitOrder = async () => {
    setLoading(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await etfApi.submitEtfSleeveOrder({
        symbol,
        side,
        amount_usd: amountUsd,
        bucket_override: bucket,
      });
      syncFromStatus(res.status);
      setMsg(
        `ETF 仓${side === 'buy' ? '买入' : '卖出'}成交：${res.order.symbol} ${res.order.qty} 股 @ $${res.order.price}（$${res.order.amount_usd.toLocaleString()}）`,
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  };

  if (!status) {
    return <div className="card">加载 ETF 配置仓中...</div>;
  }

  const etf = status.etf_sleeve;
  const stock = status.stock_sleeve;
  const rules = status.regime_rules;
  const reb = status.rebalance;
  const diag = status.market_diagnostic;
  const activeRegime: 'bull' | 'neutral' | 'bear' = status.active_regime;

  const pieData = [
    { name: '防守类 ETF (债/金)', value: Math.max(0, etf.defensive_usd), color: '#38bdf8' },
    { name: '权益大盘 ETF', value: Math.max(0, etf.equity_broad_usd), color: '#10b981' },
    { name: '现金储备', value: Math.max(0, etf.cash_usd), color: '#64748b' },
  ];

  const catalogList =
    bucket === 'defensive' ? status.catalog?.defensive || [] : status.catalog?.equity_broad || [];

  const etfInfoMap: Record<string, { name: string; bucket: 'defensive' | 'equity_broad' }> = {};
  (status.catalog?.defensive || []).forEach((c: any) => {
    etfInfoMap[c.symbol] = { name: c.name, bucket: 'defensive' };
  });
  (status.catalog?.equity_broad || []).forEach((c: any) => {
    etfInfoMap[c.symbol] = { name: c.name, bucket: 'equity_broad' };
  });

  const renderEtfTitle = (sym: string, bucketHint?: string, clickable = true) => {
    const clean = (sym || '').toUpperCase();
    const info = etfInfoMap[clean];
    const b = bucketHint || info?.bucket;
    const tagLabel =
      b === 'defensive' ? '防守债/金' : b === 'equity_broad' ? '权益大盘' : b === 'cash' ? '现金流' : 'ETF';
    const tagBg =
      b === 'defensive'
        ? 'rgba(56,189,248,0.16)'
        : b === 'equity_broad'
          ? 'rgba(16,185,129,0.16)'
          : 'rgba(148,163,184,0.18)';
    const tagColor = b === 'defensive' ? '#7dd3fc' : b === 'equity_broad' ? '#6ee7b7' : '#cbd5e1';

    return (
      <div style={{ minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <b
            style={{
              cursor: clickable && clean !== 'CASH' ? 'pointer' : 'default',
              textDecoration: clickable && clean !== 'CASH' ? 'underline' : 'none',
            }}
            onClick={() => clickable && clean !== 'CASH' && onOpenChart(clean)}
          >
            {clean}
          </b>
          <span
            style={{
              fontSize: 10,
              padding: '1px 5px',
              borderRadius: 4,
              background: tagBg,
              color: tagColor,
              fontWeight: 600,
              whiteSpace: 'nowrap',
            }}
          >
            {tagLabel}
          </span>
        </div>
        {info?.name && (
          <div
            style={{
              fontSize: 11,
              color: 'var(--text-muted)',
              marginTop: 2,
              lineHeight: 1.35,
            }}
          >
            {info.name}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>大盘与债券 ETF 核心配置仓（双仓隔离 · 牛熊动态配比）</h1>
          <div className="metric-label">
            总资金 ${status.total_capital_usd.toLocaleString()} = 股票波段仓上限 ${stock.cap_usd.toLocaleString()} + ETF 稳健仓 ${etf.capital_base_usd.toLocaleString()}
          </div>
          {!status.snapshot_meta?.is_static && (
            <div className="metric-label" style={{ marginTop: 3, fontSize: 11.5, color: '#94a3b8' }}>
              本地行情覆盖：{status.data_start_date || '-'} ~ {status.latest_market_date || '-'}（{status.data_bars || 0} 交易日 ·{' '}
              {status.history_years || 10}年周期，后续智能补齐） · 更新时间：
              {status.data_updated_at
                ? new Date(status.data_updated_at).toLocaleString('zh-CN', { hour12: false })
                : '-'}
            </div>
          )}
          {status.snapshot_meta?.is_static && (
            <div style={{ marginTop: 6, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <span className="badge badge-blue" style={{ fontSize: 11 }}>
                ☁️ 每日自动更新 · 数据截至 {status.snapshot_meta.as_of_date}（{status.snapshot_meta.generated_at_cn}）
              </span>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                隐私保护：你的策略选择与模拟仓位仅保存在本机浏览器
              </span>
            </div>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <select
            value={status.history_years || 10}
            disabled={loading}
            onChange={(e) => handleHistoryYearsChange(Number(e.target.value) as 10 | 15)}
            title="新用户首次或切换周期时自动拉取完整历史至今日，之后每次刷新仅智能补齐最新交易日"
            style={{
              background: 'var(--bg-elevated)',
              border: '1px solid var(--border)',
              color: 'var(--text)',
              padding: '7px 10px',
              borderRadius: 8,
              fontSize: 12.5,
              cursor: 'pointer',
            }}
          >
            <option value={10}>10年历史数据</option>
            <option value={15}>15年历史数据</option>
          </select>
          <button className="btn" disabled={loading} onClick={() => loadStatus(true)}>
            <RefreshCw size={14} /> {loading ? '正在增量刷新...' : '刷新净值与诊断'}
          </button>
        </div>
      </div>

      {msg && <div className="toast">{msg}</div>}
      {err && (
        <div
          className="toast"
          style={{ borderColor: 'var(--red)', background: 'rgba(239,68,68,0.14)', color: '#fca5a5' }}
        >
          {err}
        </div>
      )}

      {/* US Market Temperature Dashboard (ETF Dashboard Style) */}
      {status.market_temperature && (() => {
        const mt = status.market_temperature;
        const barColor = (pct: number, tone?: string) =>
          tone === 'yield_info'
            ? '#38bdf8'
            : tone === 'fear_info'
              ? '#a855f7'
              : pct < 35
                ? '#10b981'
                : pct < 68
                  ? '#f59e0b'
                  : '#ef4444';
        const barBg = (pct: number, tone?: string) =>
          tone === 'yield_info'
            ? 'rgba(56,189,248,0.16)'
            : tone === 'fear_info'
              ? 'rgba(168,85,247,0.18)'
              : pct < 35
                ? 'rgba(16,185,129,0.14)'
                : pct < 68
                  ? 'rgba(245,158,11,0.14)'
                  : 'rgba(239,68,68,0.14)';

        return (
          <div className="card" style={{ padding: '18px 20px' }}>
            <div className="grid grid-2" style={{ alignItems: 'center', gap: 22 }}>
              {/* Left: Dual Temperature Gauges + Market Status */}
              <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
                <div style={{ display: 'flex', justifyContent: 'center', gap: 24, flexWrap: 'wrap' }}>
                  <TemperatureGauge value={mt.us_market_temp} label="趋势情绪温度" />
                  <TemperatureGauge value={mt.erp_temp} label="股债估值温度 (ERP)" />
                </div>
                <div style={{ marginTop: 12, textAlign: 'center' }}>
                  <div style={{ fontSize: 14 }}>
                    全市场状态：
                    <b
                      style={{
                        color:
                          mt.status_tone === 'cold'
                            ? '#10b981'
                            : mt.status_tone === 'hot'
                              ? '#ef4444'
                              : '#fcd34d',
                      }}
                    >
                      {mt.status_label}
                    </b>
                  </div>
                  <div className="metric-label" style={{ marginTop: 4, fontSize: 12 }}>
                    {mt.action_hint}
                  </div>
                  <div className="metric-label" style={{ marginTop: 4, fontSize: 11, color: '#94a3b8' }}>
                    SPY ETF PE {mt.spy_pe_used}（{mt.spy_pe_source || '估算'}，接近远期 PE 口径）· 盈利收益率 {mt.earnings_yield_pct}%
                  </div>
                  <div className="metric-label" style={{ marginTop: 3, fontSize: 11, color: '#64748b' }}>
                    基于 {mt.window_years || 10} 年跨牛熊周期（含 2016–2021 低利率基数 · MA200 去趋势偏离 · 52周回撤 · SPY/TLT 强弱 · VIX）
                  </div>
                  {mt.backtest_note && (
                    <div className="metric-label" style={{ marginTop: 3, fontSize: 11, color: '#64748b' }}>
                      {mt.backtest_note}
                    </div>
                  )}
                </div>
              </div>

              {/* Right: 6 Horizontal Temperature / Percentile Bars */}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                {(mt.bars || []).map((b: any) => {
                  const pct = Math.max(4, Math.min(100, Number(b.pct || 0)));
                  return (
                    <div key={b.label} style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                      <div style={{ width: 112, textAlign: 'right', fontSize: 12, color: '#cbd5e1', flexShrink: 0 }}>
                        {b.label}
                      </div>
                      <div
                        style={{
                          flex: 1,
                          height: 24,
                          borderRadius: 999,
                          background: barBg(pct, b.tone),
                          position: 'relative',
                          overflow: 'hidden',
                        }}
                      >
                        <div
                          style={{
                            width: `${pct}%`,
                            height: '100%',
                            borderRadius: 999,
                            background: barColor(pct, b.tone),
                            opacity: 0.78,
                            transition: 'width 0.35s ease',
                          }}
                        />
                        <div
                          style={{
                            position: 'absolute',
                            inset: 0,
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            fontSize: 12,
                            fontWeight: 700,
                            color: '#f8fafc',
                            textShadow: '0 1px 3px rgba(0,0,0,0.65)',
                          }}
                        >
                          {b.value_text}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        );
      })()}

      {/* Strategy A / B / C Selector + Live Thermometer Guidance */}
      {status.strategy_guidance && (() => {
        const sg = status.strategy_guidance;
        const modes: any[] = sg.modes || [];
        return (
          <div className="card" style={{ borderColor: 'rgba(16,185,129,0.42)' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 10, marginBottom: 12 }}>
              <div>
                <h2 style={{ margin: '0 0 4px' }}>ETF 核心策略方案选择（策略 A / B / C · 20 年历史回测联动）</h2>
                <div className="metric-label" style={{ color: '#cbd5e1' }}>
                  💡 {sg.recommended_reason}
                </div>
              </div>
              <span className="badge badge-green" style={{ fontSize: 11.5, padding: '4px 10px' }}>
                当前生效：{sg.active_meta?.name || sg.active_mode}
              </span>
            </div>

            <div className="grid grid-3" style={{ gap: 12 }}>
              {modes.map((m: any) => {
                const isActive = sg.active_mode === m.id;
                const isRec = sg.recommended_mode === m.id;
                return (
                  <div
                    key={m.id}
                    onClick={() => !loading && handleSwitchStrategyMode(m.id, m.name)}
                    style={{
                      cursor: loading ? 'wait' : 'pointer',
                      borderRadius: 10,
                      padding: '13px 14px',
                      border: isActive ? `2px solid ${m.color}` : '1px solid var(--border)',
                      background: isActive ? `${m.color}18` : 'var(--bg-elevated)',
                      transition: 'all 0.2s ease',
                      display: 'flex',
                      flexDirection: 'column',
                      justifyContent: 'space-between',
                      gap: 8,
                    }}
                  >
                    <div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 6 }}>
                        <b style={{ fontSize: 13.5, color: isActive ? '#fff' : '#e2e8f0' }}>{m.name}</b>
                        <div style={{ display: 'flex', gap: 4, flexShrink: 0 }}>
                          {isRec && (
                            <span
                              style={{
                                fontSize: 10,
                                padding: '1px 6px',
                                borderRadius: 999,
                                background: 'rgba(250,204,21,0.18)',
                                color: '#fde047',
                                fontWeight: 700,
                              }}
                            >
                              ★ 推荐
                            </span>
                          )}
                          {isActive && (
                            <span
                              style={{
                                fontSize: 10,
                                padding: '1px 6px',
                                borderRadius: 999,
                                background: m.color,
                                color: '#0f172a',
                                fontWeight: 700,
                              }}
                            >
                              已启用
                            </span>
                          )}
                        </div>
                      </div>
                      <div style={{ fontSize: 11.5, color: '#cbd5e1', lineHeight: 1.45, marginBottom: 6 }}>
                        {m.subtitle}
                      </div>
                      <div
                        style={{
                          fontSize: 11,
                          padding: '4px 8px',
                          borderRadius: 6,
                          background: 'rgba(15,23,42,0.55)',
                          color: m.color,
                          fontWeight: 600,
                          marginBottom: 6,
                        }}
                      >
                        📊 {m.backtest_20y}
                      </div>
                      <div style={{ fontSize: 11, color: 'var(--text-muted)', lineHeight: 1.4 }}>
                        {m.fit_scene}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn"
                      disabled={loading || isActive}
                      style={{
                        width: '100%',
                        justifyContent: 'center',
                        padding: '5px 10px',
                        fontSize: 11.5,
                        borderColor: isActive ? m.color : 'var(--border)',
                        background: isActive ? `${m.color}30` : 'transparent',
                        color: isActive ? '#fff' : '#cbd5e1',
                      }}
                    >
                      {isActive ? `当前正在执行策略 ${m.code}` : `切换至策略 ${m.code}`}
                    </button>
                  </div>
                );
              })}
            </div>

            {/* Live Thermometer Actionable Prompts */}
            <div
              style={{
                marginTop: 14,
                padding: '12px 14px',
                borderRadius: 8,
                background: 'rgba(15, 23, 42, 0.65)',
                border: '1px solid rgba(56, 189, 248, 0.3)',
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
                fontSize: 12,
                lineHeight: 1.5,
              }}
            >
              <div style={{ fontWeight: 700, color: '#38bdf8', fontSize: 12.5 }}>
                🌡️ 双温度计实时联动策略提示（随当前温度与所选 A/B/C 方案自动计算）
              </div>
              <div style={{ color: '#f8fafc' }}>
                • <b>动态配比边界：</b>{sg.rule_adjustment_note}
                {' '}（当前生效：防守目标 <b>{(rules.defensive_target_pct * 100).toFixed(0)}%</b> · 权益上限 ≤ <b>{(rules.max_equity_pct * 100).toFixed(0)}%</b> · 现金底线 ≥ <b>{(rules.min_cash_pct * 100).toFixed(0)}%</b>）
              </div>
              {sg.mode_specific_tip && (
                <div style={{ color: '#e2e8f0' }}>
                  • <b>象限仓位指引：</b>{sg.mode_specific_tip}
                </div>
              )}
              {sg.pyramid_spacing_tip && (
                <div style={{ color: '#fcd34d' }}>
                  • <b>分批节奏提示：</b>{sg.pyramid_spacing_tip}
                </div>
              )}
              {sg.bond_duration_tip && (
                <div style={{ color: '#7dd3fc' }}>
                  • <b>债券久期防守：</b>{sg.bond_duration_tip}
                </div>
              )}
            </div>
          </div>
        );
      })()}

      {/* Market Regime Switcher + Auto SPY Diagnostic */}
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h2 style={{ margin: '0 0 6px' }}>1. 市场周期切换（牛市 / 震荡 / 熊市保守规则）</h2>
            <div className="metric-label">
              SPY 均线自动诊断建议：
              <b style={{ color: REGIME_META[diag.suggested_regime as 'bull' | 'neutral' | 'bear']?.color || '#fff' }}>
                {' '}
                {REGIME_META[diag.suggested_regime as 'bull' | 'neutral' | 'bear']?.label}
              </b>
              {diag.reason ? ` — ${diag.reason}` : ''}
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {(['bull', 'neutral', 'bear'] as const).map((r) => {
              const active = activeRegime === r;
              return (
                <button
                  key={r}
                  className="btn"
                  disabled={loading}
                  onClick={() => handleSwitchRegime(r)}
                  style={{
                    borderColor: active ? REGIME_META[r].color : 'var(--border)',
                    background: active ? `${REGIME_META[r].color}28` : 'var(--bg-elevated)',
                    color: active ? '#fff' : 'var(--text-muted)',
                    fontWeight: active ? 700 : 500,
                  }}
                >
                  {REGIME_META[r].label}
                </button>
              );
            })}
          </div>
        </div>

        <div className="grid grid-4" style={{ marginTop: 14 }}>
          <div className="card" style={{ background: 'var(--bg-elevated)' }}>
            <div className="metric-label">防守类 ETF (债/金) 占比</div>
            <div className="metric-val" style={{ color: '#38bdf8' }}>
              {(etf.defensive_pct * 100).toFixed(1)}%
            </div>
            <div className="metric-label">
              目标 {(rules.defensive_target_pct * 100).toFixed(0)}% · 持仓 ${etf.defensive_usd.toLocaleString()}
            </div>
          </div>
          <div className="card" style={{ background: 'var(--bg-elevated)' }}>
            <div className="metric-label">权益大盘 ETF 占比</div>
            <div
              className="metric-val"
              style={{ color: etf.equity_broad_pct > rules.max_equity_pct ? '#ef4444' : '#10b981' }}
            >
              {(etf.equity_broad_pct * 100).toFixed(1)}%
            </div>
            <div className="metric-label">
              上限 ≤ {(rules.max_equity_pct * 100).toFixed(0)}% · 持仓 ${etf.equity_broad_usd.toLocaleString()}
            </div>
          </div>
          <div className="card" style={{ background: 'var(--bg-elevated)' }}>
            <div className="metric-label">ETF 仓现金储备</div>
            <div
              className="metric-val"
              style={{ color: etf.cash_pct < rules.min_cash_pct ? '#ef4444' : '#e2e8f0' }}
            >
              {(etf.cash_pct * 100).toFixed(1)}%
            </div>
            <div className="metric-label">
              底线 ≥ {(rules.min_cash_pct * 100).toFixed(0)}% · 可用 ${etf.cash_usd.toLocaleString()}
            </div>
          </div>
          <div className="card" style={{ background: 'var(--bg-elevated)' }}>
            <div className="metric-label">股票波段仓配额隔离</div>
            <div className="metric-val" style={{ fontSize: 20 }}>
              ${stock.invested_usd.toLocaleString()} / ${stock.cap_usd.toLocaleString()}
            </div>
            <div className="metric-label">
              当前周期建议股票总仓位 ≤ {(stock.max_exposure_hint_pct * 100).toFixed(0)}%
            </div>
          </div>
        </div>
      </div>

      {/* Daily Review Actionable Suggestions (One-Click Buy / Sell) */}
      <div className="card" style={{ borderColor: 'rgba(59,130,246,0.55)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
          <div>
            <h2 style={{ margin: '0 0 4px', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span>每日 ETF 审核建议中心 ({(status.daily_review || []).length} 条可执行建议)</span>
              <span className={`badge ${status.broker_connected ? 'badge-green' : 'badge-blue'}`}>
                {status.broker_connected ? 'Alpaca Paper 已连通' : '本地模拟盘'}
              </span>
            </h2>
            <div className="metric-label">
              自动汇总：倒金字塔触发档位 + ±5% 偏离硬再平衡 + 本月定投免税补短板（点击按钮即按当前风控规则执行并记录买入理由）
            </div>
          </div>
          {import.meta.env.VITE_STANDALONE_ETF !== 'true' && (
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button
                className="btn btn-primary"
                disabled={loading || (status.daily_review || []).length === 0}
                onClick={() => handleAutoExecute(false)}
              >
                <ArrowUpRight size={13} /> 一键按策略自动执行并同步 Alpaca
              </button>
              <button
                className="btn"
                disabled={loading}
                onClick={handleResetLedger}
                title="清空本地 ETF 离线账本，重新以当前 ETF 资金基数对齐 Alpaca 模拟盘"
              >
                重置本地账本对齐 Alpaca
              </button>
            </div>
          )}
        </div>
        {(status.daily_review || []).length === 0 ? (
          <div className="metric-label">当前配比均衡且暂无新触发档位，继续持有观察即可。</div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>来源 / 级别</th>
                  <th>标的 / 方向</th>
                  <th>建议金额 / 约股数</th>
                  <th>触发理由</th>
                  <th>一键执行</th>
                </tr>
              </thead>
              <tbody>
                {(status.daily_review || []).map((sug: any) => (
                  <tr key={sug.id}>
                    <td>
                      <span
                        className={`badge ${
                          sug.source === 'pyramid'
                            ? 'badge-purple'
                            : sug.source === 'dca'
                              ? 'badge-blue'
                              : 'badge-amber'
                        }`}
                      >
                        {sug.source_label}
                      </span>
                      {sug.valuation_scaled && (
                        <div style={{ marginTop: 4 }}>
                          <span className="badge badge-amber" style={{ fontSize: 10 }}>
                            ERP 估值偏贵 · 50% 轻仓
                          </span>
                        </div>
                      )}
                    </td>
                    <td>
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                        {renderEtfTitle(sug.symbol, sug.bucket)}
                        <div>
                          <span className={`badge ${sug.side === 'buy' ? 'badge-green' : 'badge-red'}`}>
                            {sug.side === 'buy' ? '建议买入' : '建议卖出'}
                          </span>
                        </div>
                      </div>
                    </td>
                    <td>
                      <b>${sug.amount_usd.toLocaleString()}</b>
                      {sug.valuation_scaled && sug.base_amount_usd && (
                        <div className="metric-label" style={{ fontSize: 10.5, color: '#fbbf24' }}>
                          原计划 ${sug.base_amount_usd.toLocaleString()} × 50%
                        </div>
                      )}
                      <div className="metric-label" style={{ fontSize: 11 }}>
                        约 {sug.est_qty} 股 @ ${sug.price}
                      </div>
                    </td>
                    <td style={{ fontSize: 12, color: '#cbd5e1', maxWidth: 380 }}>{sug.reason}</td>
                    <td>
                      <button
                        className={`btn ${sug.side === 'buy' ? 'btn-success' : 'btn-danger'}`}
                        disabled={loading}
                        onClick={() => handleExecuteSuggestion(sug)}
                      >
                        {sug.side === 'buy' ? <ArrowUpRight size={13} /> : <ArrowDownRight size={13} />}
                        {sug.source === 'dca'
                          ? '注入现金流并买入'
                          : sug.side === 'buy'
                            ? '一键买入'
                            : '一键卖出'}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Editable Part 1 (Inverted Pyramid) + Part 2 (Monthly DCA & Rebalance Plan) */}
      {pyrDraft && dcaDraft && (
        <div className="grid grid-2">
          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
              <h2 style={{ margin: 0 }}>倒金字塔 4 档买入计划（跌得越多买得越多）</h2>
              <div style={{ display: 'flex', gap: 6 }}>
                <button className="btn" style={{ padding: '4px 9px', fontSize: 11 }} disabled={loading} onClick={() => handleSavePlan(true)}>
                  重置基准为今日 SPY (${pyrDraft.current_spy_price})
                </button>
                <button className="btn btn-primary" style={{ padding: '4px 9px', fontSize: 11 }} disabled={loading} onClick={() => handleSavePlan(false)}>
                  <Save size={12} /> 保存计划
                </button>
              </div>
            </div>
            {pyrDraft.erp_guardrail_active && (
              <div
                style={{
                  marginBottom: 10,
                  padding: '8px 10px',
                  borderRadius: 6,
                  background: 'rgba(245, 158, 11, 0.12)',
                  border: '1px solid rgba(245, 158, 11, 0.38)',
                  color: '#fcd34d',
                  fontSize: 11.5,
                  lineHeight: 1.45,
                }}
              >
                ⚠️ {pyrDraft.erp_guardrail_note}
              </div>
            )}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
              <span style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>档位间距模板：</span>
              <button
                type="button"
                className="btn"
                style={{ padding: '3px 8px', fontSize: 11 }}
                disabled={loading}
                onClick={() => {
                  const anchor = Math.max(Number(pyrDraft.anchor_price || pyrDraft.current_spy_price || 1), 1);
                  const preset = [
                    { tier: 1, label: '第1档 · 现价轻仓试探', drop_pct: 0.0, weight: 0.1 },
                    { tier: 2, label: '第2档 · 再跌 -5% 加仓', drop_pct: -0.05, weight: 0.2 },
                    { tier: 3, label: '第3档 · 跌 -10% 恐慌重仓', drop_pct: -0.1, weight: 0.3 },
                    { tier: 4, label: '第4档 · 暴跌 -15% 黄金坑', drop_pct: -0.15, weight: 0.4 },
                  ];
                  const scale = pyrDraft.erp_guardrail_active ? Number(pyrDraft.erp_scale_factor || 0.5) : 1.0;
                  const nextTiers = preset.map((p, idx) => {
                    const prev = (pyrDraft.tiers || [])[idx] || {};
                    const baseAmt = Math.round(Number(pyrDraft.budget_usd || 0) * p.weight);
                    return {
                      ...prev,
                      ...p,
                      executed: Boolean(prev.executed),
                      trigger_spy_price: Number((anchor * (1 + p.drop_pct)).toFixed(2)),
                      base_amount_usd: baseAmt,
                      amount_usd: Math.round(baseAmt * scale),
                    };
                  });
                  setPyrDraft({ ...pyrDraft, tiers: nextTiers });
                  setMsg('已载入「标准回调模板 (0% / -5% / -10% / -15%)」，请点击「保存计划」生效。');
                }}
              >
                标准回调 (0/-5/-10/-15%)
              </button>
              <button
                type="button"
                className="btn"
                style={{
                  padding: '3px 8px',
                  fontSize: 11,
                  borderColor: 'rgba(245, 158, 11, 0.5)',
                  color: '#fcd34d',
                }}
                disabled={loading}
                onClick={() => {
                  const anchor = Math.max(Number(pyrDraft.anchor_price || pyrDraft.current_spy_price || 1), 1);
                  const preset = [
                    { tier: 1, label: '第1档 · 加息回调 -5% 试探', drop_pct: -0.05, weight: 0.1 },
                    { tier: 2, label: '第2档 · 跌 -10% 稳步加仓', drop_pct: -0.1, weight: 0.2 },
                    { tier: 3, label: '第3档 · 深跌 -18% 恐慌重仓', drop_pct: -0.18, weight: 0.3 },
                    { tier: 4, label: '第4档 · 熊市 -25% 终极黄金坑', drop_pct: -0.25, weight: 0.4 },
                  ];
                  const scale = pyrDraft.erp_guardrail_active ? Number(pyrDraft.erp_scale_factor || 0.5) : 1.0;
                  const nextTiers = preset.map((p, idx) => {
                    const prev = (pyrDraft.tiers || [])[idx] || {};
                    const baseAmt = Math.round(Number(pyrDraft.budget_usd || 0) * p.weight);
                    return {
                      ...prev,
                      ...p,
                      executed: Boolean(prev.executed),
                      trigger_spy_price: Number((anchor * (1 + p.drop_pct)).toFixed(2)),
                      base_amount_usd: baseAmt,
                      amount_usd: Math.round(baseAmt * scale),
                    };
                  });
                  setPyrDraft({ ...pyrDraft, tiers: nextTiers });
                  setMsg('已载入「加息/深熊宽间距模板 (-5% / -10% / -18% / -25%)」，请点击「保存计划」生效。');
                }}
              >
                加息/深熊宽间距 (-5/-10/-18/-25%)
              </button>
            </div>
            <div className="form-grid" style={{ marginBottom: 10 }}>
              <div className="field">
                <label>倒金字塔总预算 ($)</label>
                <input
                  type="number"
                  step="5000"
                  value={pyrDraft.budget_usd}
                  onChange={(e) => setPyrDraft({ ...pyrDraft, budget_usd: Number(e.target.value) })}
                />
              </div>
              <div className="field">
                <label>SPY 基准锚定价 (当前 ${pyrDraft.current_spy_price})</label>
                <input
                  type="number"
                  step="1"
                  value={pyrDraft.anchor_price}
                  onChange={(e) => setPyrDraft({ ...pyrDraft, anchor_price: Number(e.target.value) })}
                />
              </div>
              <div className="field">
                <label>主力宽基 / 权重</label>
                <div style={{ display: 'flex', gap: 6 }}>
                  <input
                    value={pyrDraft.voo_symbol}
                    onChange={(e) => setPyrDraft({ ...pyrDraft, voo_symbol: e.target.value.toUpperCase() })}
                    style={{ width: 70 }}
                  />
                  <input
                    type="number"
                    step="0.05"
                    value={pyrDraft.voo_weight}
                    onChange={(e) => setPyrDraft({ ...pyrDraft, voo_weight: Number(e.target.value) })}
                  />
                </div>
                {etfInfoMap[pyrDraft.voo_symbol]?.name && (
                  <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                    {etfInfoMap[pyrDraft.voo_symbol].name}
                  </span>
                )}
              </div>
              <div className="field">
                <label>成长宽基 / 权重</label>
                <div style={{ display: 'flex', gap: 6 }}>
                  <input
                    value={pyrDraft.qqq_symbol}
                    onChange={(e) => setPyrDraft({ ...pyrDraft, qqq_symbol: e.target.value.toUpperCase() })}
                    style={{ width: 70 }}
                  />
                  <input
                    type="number"
                    step="0.05"
                    value={pyrDraft.qqq_weight}
                    onChange={(e) => setPyrDraft({ ...pyrDraft, qqq_weight: Number(e.target.value) })}
                  />
                </div>
                {etfInfoMap[pyrDraft.qqq_symbol]?.name && (
                  <span style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                    {etfInfoMap[pyrDraft.qqq_symbol].name}
                  </span>
                )}
              </div>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>档位</th>
                    <th>跌幅 %</th>
                    <th>权重 %</th>
                    <th>触发价 (SPY)</th>
                    <th>本档金额</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {(pyrDraft.tiers || []).map((t: any, idx: number) => (
                    <tr key={t.tier}>
                      <td>第 {t.tier} 档</td>
                      <td>
                        <input
                          type="number"
                          step="1"
                          value={Math.round(t.drop_pct * 100)}
                          onChange={(e) => {
                            const next = [...pyrDraft.tiers];
                            next[idx] = { ...t, drop_pct: Number(e.target.value) / 100 };
                            setPyrDraft({ ...pyrDraft, tiers: next });
                          }}
                          style={{ width: 58, background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '3px 5px', borderRadius: 4, fontSize: 12 }}
                        />
                      </td>
                      <td>
                        <input
                          type="number"
                          step="5"
                          value={Math.round(t.weight * 100)}
                          onChange={(e) => {
                            const next = [...pyrDraft.tiers];
                            next[idx] = { ...t, weight: Number(e.target.value) / 100 };
                            setPyrDraft({ ...pyrDraft, tiers: next });
                          }}
                          style={{ width: 54, background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '3px 5px', borderRadius: 4, fontSize: 12 }}
                        />
                      </td>
                      <td>${t.trigger_spy_price}</td>
                      <td>
                        <b>${(t.amount_usd || 0).toLocaleString()}</b>
                        {t.valuation_scaled && t.base_amount_usd && (
                          <div style={{ fontSize: 10, color: '#fbbf24' }}>
                            原 ${t.base_amount_usd.toLocaleString()} · 50%
                          </div>
                        )}
                      </td>
                      <td>
                        <span
                          className={`badge ${
                            t.status === 'executed'
                              ? 'badge-green'
                              : t.status === 'triggered'
                                ? 'badge-amber'
                                : 'badge-blue'
                          }`}
                        >
                          {t.status === 'executed' ? '已执行' : t.status === 'triggered' ? '已触发待买' : '等待下跌'}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <h2 style={{ margin: 0 }}>每月定投 & 现金流再平衡计划</h2>
              <button className="btn btn-primary" style={{ padding: '4px 9px', fontSize: 11 }} disabled={loading} onClick={() => handleSavePlan(false)}>
                <Save size={12} /> 保存定投计划
              </button>
            </div>
            <div className="form-grid" style={{ marginBottom: 12 }}>
              <div className="field">
                <label>每月定投新增现金流 ($)</label>
                <input
                  type="number"
                  step="500"
                  value={dcaDraft.monthly_amount_usd}
                  onChange={(e) => setDcaDraft({ ...dcaDraft, monthly_amount_usd: Number(e.target.value) })}
                />
              </div>
              <div className="field">
                <label>每月定投日 (1~28号)</label>
                <input
                  type="number"
                  min="1"
                  max="28"
                  value={dcaDraft.dca_day_of_month}
                  onChange={(e) => setDcaDraft({ ...dcaDraft, dca_day_of_month: Number(e.target.value) })}
                />
              </div>
              <div className="field">
                <label>硬再平衡偏离阈值 (±%)</label>
                <input
                  type="number"
                  step="1"
                  min="1"
                  max="20"
                  value={Math.round((dcaDraft.rebalance_band_pct ?? 0.05) * 100)}
                  onChange={(e) => setDcaDraft({ ...dcaDraft, rebalance_band_pct: Number(e.target.value) / 100 })}
                />
              </div>
              <div className="field">
                <label>首选防守定投 ETF</label>
                <select
                  value={dcaDraft.defensive_symbol}
                  onChange={(e) => setDcaDraft({ ...dcaDraft, defensive_symbol: e.target.value })}
                >
                  {(status.catalog?.defensive || []).map((c: any) => (
                    <option key={c.symbol} value={c.symbol}>{c.symbol} — {c.name}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>首选权益定投 ETF</label>
                <select
                  value={dcaDraft.equity_symbol}
                  onChange={(e) => setDcaDraft({ ...dcaDraft, equity_symbol: e.target.value })}
                >
                  {(status.catalog?.equity_broad || []).map((c: any) => (
                    <option key={c.symbol} value={c.symbol}>{c.symbol} — {c.name}</option>
                  ))}
                </select>
              </div>
            </div>
            <div className="metric-label" style={{ background: 'var(--bg-elevated)', padding: '10px 12px', borderRadius: 8, lineHeight: 1.6 }}>
              <b>智能再平衡逻辑：</b><br/>
              1. 每月新增定投资金优先 100% 买入当前缺口最大的类别（只买不卖，减少税费与摩擦）；<br/>
              2. 当防守类或权益大盘偏离当前周期目标超过 <b>±{Math.round((dcaDraft.rebalance_band_pct ?? 0.05) * 100)}%</b> 时，上方「每日审核建议中心」会自动生成一键买入/卖出调仓建议；<br/>
              3. 最近定投月份：<b>{dcaDraft.last_dca_month || '尚未执行'}</b>。
            </div>
          </div>
        </div>
      )}

      {/* Allocation Pie + Rebalance Guidance & Dual-Sleeve Capital Settings */}
      <div className="grid grid-2">
        <div className="card">
          <h2>2. ETF 仓实际分布与再平衡空间</h2>
          <div style={{ width: '100%', height: 220 }}>
            <ResponsiveContainer>
              <PieChart>
                <Pie data={pieData} dataKey="value" nameKey="name" cx="50%" cy="50%" innerRadius={52} outerRadius={84}>
                  {pieData.map((entry, idx) => (
                    <Cell key={idx} fill={entry.color} />
                  ))}
                </Pie>
                <Tooltip
                  formatter={(v: any) => `$${Number(v).toLocaleString()}`}
                  contentStyle={{ background: '#121827', border: '1px solid #253047' }}
                />
                <Legend />
              </PieChart>
            </ResponsiveContainer>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 12.5, marginTop: 8 }}>
            <div>
              <Shield size={13} style={{ verticalAlign: 'middle', color: '#38bdf8' }} />{' '}
              防守类目标差额：
              <b className={reb.defensive_delta_usd >= 0 ? 'pos' : 'warn'}>
                {reb.defensive_delta_usd >= 0
                  ? `还可增配 $${reb.defensive_delta_usd.toLocaleString()}`
                  : `超配 $${Math.abs(reb.defensive_delta_usd).toLocaleString()}`}
              </b>
            </div>
            <div>
              <TrendingUp size={13} style={{ verticalAlign: 'middle', color: '#10b981' }} />{' '}
              权益大盘剩余额度：
              <b className={reb.equity_remaining_room_usd >= 0 ? 'pos' : 'neg'}>
                {reb.equity_remaining_room_usd >= 0
                  ? `最多还可买 $${reb.equity_remaining_room_usd.toLocaleString()}`
                  : `已超上限 $${Math.abs(reb.equity_remaining_room_usd).toLocaleString()}（建议减仓）`}
              </b>
            </div>
            <div className="metric-label">
              最低保留现金底线：${reb.min_cash_usd.toLocaleString()}（当前富余可动用缓冲：${reb.cash_buffer_usd.toLocaleString()}）
            </div>
          </div>
        </div>

        <div className="card">
          <h2>3. 双仓资金配额与 ETF 独立调仓下单</h2>
          <div className="form-grid" style={{ marginBottom: 14 }}>
            <div className="field">
              <label>总资金 ($)</label>
              <input type="number" step="10000" value={totalCap} onChange={(e) => setTotalCap(Number(e.target.value))} />
            </div>
            <div className="field">
              <label>股票波段仓上限 ($)</label>
              <input type="number" step="10000" value={stockCap} onChange={(e) => setStockCap(Number(e.target.value))} />
            </div>
            <div className="field">
              <label>ETF 配置仓资金 ($)</label>
              <input type="number" step="10000" value={etfCap} onChange={(e) => setEtfCap(Number(e.target.value))} />
            </div>
          </div>
          <button className="btn" style={{ marginBottom: 16 }} disabled={loading} onClick={handleSaveCapital}>
            <Save size={14} /> 保存双仓资金配额
          </button>

          <div style={{ borderTop: '1px solid var(--border)', paddingTop: 14 }}>
            <div className="form-grid" style={{ marginBottom: 12 }}>
              <div className="field">
                <label>ETF 类别</label>
                <select
                  value={bucket}
                  onChange={(e) => {
                    const nextB = e.target.value as 'defensive' | 'equity_broad';
                    setBucket(nextB);
                    setSymbol(nextB === 'defensive' ? 'TLT' : 'SPY');
                  }}
                >
                  <option value="defensive">防守类 ETF (债券 / 短债 / 黄金)</option>
                  <option value="equity_broad">权益大盘 ETF (标普 / 纳指 / 行业)</option>
                </select>
              </div>
              <div className="field">
                <label>选择标的</label>
                <select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
                  {catalogList.map((c: any) => (
                    <option key={c.symbol} value={c.symbol}>
                      {c.symbol} — {c.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>方向</label>
                <select value={side} onChange={(e) => setSide(e.target.value as 'buy' | 'sell')}>
                  <option value="buy">买入建仓 / 加仓</option>
                  <option value="sell">卖出减仓</option>
                </select>
              </div>
              <div className="field">
                <label>交易金额 ($)</label>
                <input
                  type="number"
                  step="5000"
                  value={amountUsd}
                  onChange={(e) => setAmountUsd(Number(e.target.value))}
                />
              </div>
            </div>
            <button
              className={`btn ${side === 'buy' ? 'btn-success' : 'btn-danger'}`}
              disabled={loading}
              onClick={handleSubmitOrder}
            >
              {side === 'buy' ? <ArrowUpRight size={14} /> : <ArrowDownRight size={14} />}
              执行 ETF 仓{side === 'buy' ? '买入' : '卖出'}（受当前周期配比硬校验）
            </button>
          </div>
        </div>
      </div>

      {/* ETF Sleeve Positions & Order History */}
      <div className="grid grid-2">
        <div className="card">
          <h2>4. ETF 仓当前持仓 ({status.positions.length} 只)</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>标的 / 类别</th>
                  <th>股数</th>
                  <th>成本 / 现价</th>
                  <th>市值</th>
                  <th>浮盈</th>
                </tr>
              </thead>
              <tbody>
                {status.positions.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="metric-label">暂无 ETF 持仓，可在上方按当前牛/熊市配比建仓。</td>
                  </tr>
                ) : (
                  status.positions.map((p: any) => (
                    <tr key={p.symbol} style={{ cursor: 'pointer' }} onClick={() => onOpenChart(p.symbol)}>
                      <td>{renderEtfTitle(p.symbol, p.bucket, false)}</td>
                      <td>{p.qty}</td>
                      <td>${p.avg_price} / ${p.current_price}</td>
                      <td>${p.market_value.toLocaleString()}</td>
                      <td className={p.unrealized_pnl >= 0 ? 'pos' : 'neg'}>
                        ${p.unrealized_pnl} ({p.unrealized_pnl_pct}%)
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="card">
          <h2>5. ETF 仓调仓记录（含买入理由与双温度计快照）</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>时间</th>
                  <th>标的 / 方向</th>
                  <th>股数 @ 价格 / 金额</th>
                  <th>券商 / 状态</th>
                  <th>买入 / 卖出理由与温度快照</th>
                </tr>
              </thead>
              <tbody>
                {status.orders.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="metric-label">暂无调仓记录</td>
                  </tr>
                ) : (
                  status.orders.slice(0, 20).map((o: any) => (
                    <tr key={o.id}>
                      <td style={{ fontSize: 11 }}>{o.created_at?.slice(5, 19).replace('T', ' ')}</td>
                      <td>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                          {renderEtfTitle(o.symbol, o.bucket)}
                          <div>
                            <span
                              className={`badge ${
                                o.side === 'buy'
                                  ? 'badge-green'
                                  : o.side === 'deposit' || o.side === 'reset'
                                    ? 'badge-blue'
                                    : 'badge-red'
                              }`}
                            >
                              {o.side === 'buy' ? '买入' : o.side === 'deposit' ? '现金流注入' : o.side === 'reset' ? '账本重置' : '卖出'}
                            </span>
                          </div>
                        </div>
                      </td>
                      <td>
                        <div>{o.qty} @ ${o.price}</div>
                        <div className="metric-label" style={{ fontSize: 11 }}>
                          ${o.amount_usd.toLocaleString()} ({o.regime})
                        </div>
                      </td>
                      <td>
                        <span className={`badge ${o.broker === 'alpaca' ? 'badge-green' : 'badge-blue'}`}>
                          {o.broker === 'alpaca' ? 'Alpaca' : '本地账本'}
                        </span>
                        {o.broker_order_id && (
                          <div className="metric-label" style={{ fontSize: 10, marginTop: 3 }}>
                            {String(o.broker_order_id).slice(0, 10)}…
                          </div>
                        )}
                      </td>
                      <td style={{ fontSize: 12, color: '#cbd5e1', maxWidth: 360 }}>
                        <div>{o.reason || o.note || '-'}</div>
                        {o.market_temp_snapshot && (
                          <div className="metric-label" style={{ fontSize: 10.5, marginTop: 3 }}>
                            趋势情绪 {o.market_temp_snapshot.us_market_temp}°C / ERP {o.market_temp_snapshot.erp_temp}°C
                            {o.source_label ? ` · ${o.source_label}` : ''}
                          </div>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
};
