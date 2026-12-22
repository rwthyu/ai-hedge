import React, { useEffect, useState } from 'react';
import { ShieldAlert, Play, TrendingUp, AlertTriangle } from 'lucide-react';
import { TemperatureGauge } from '../components/TemperatureGauge';
import { api } from '../services/api';
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  PieChart,
  Pie,
  Cell,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  ReferenceLine,
} from 'recharts';

interface Props {
  risk: any;
  latestRun: any;
  watchlist: any;
  backtest: any;
  loading: boolean;
  onScan: () => void;
  onBacktest: () => void;
  onToggleHalt: (halted: boolean) => void;
  onFlattenAll: () => void;
  onNavigate: (tab: 'overview' | 'etf' | 'config' | 'pattern' | 'agents' | 'execution' | 'chart', symbol?: string) => void;
}

const formatLocalTime = (iso?: string) => {
  if (!iso) return '尚未扫描';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
};

export const OverviewPage: React.FC<Props> = ({
  risk,
  latestRun,
  watchlist,
  backtest,
  loading,
  onScan,
  onBacktest,
  onToggleHalt,
  onFlattenAll,
  onNavigate,
}) => {
  const summary = latestRun?.summary;
  const isHalted = risk?.circuit_breaker_level && risk.circuit_breaker_level !== 'normal';

  const [curvePeriod, setCurvePeriod] = useState<string>('auto');
  const [curveData, setCurveData] = useState<any>(null);
  const [curveLoading, setCurveLoading] = useState<boolean>(false);

  useEffect(() => {
    let cancelled = false;
    setCurveLoading(true);
    api
      .getPortfolioCurve(curvePeriod)
      .then((res) => {
        if (!cancelled) {
          setCurveData(res);
          if (curvePeriod === 'auto' && res?.period) {
            setCurvePeriod(res.period);
          }
        }
      })
      .catch(() => {
        if (!cancelled) setCurveData(null);
      })
      .finally(() => {
        if (!cancelled) setCurveLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [curvePeriod, risk?.equity]);

  const details = summary?.details || {};
  const indicatorSyms: string[] =
    details.indicator_symbols ||
    Object.values(latestRun?.indicators || {})
      .filter((x: any) => x.passed_filters)
      .map((x: any) => x.symbol);
  const patternSyms: string[] =
    details.pattern_symbols ||
    Object.values(latestRun?.patterns || {})
      .filter((x: any) => x.passed)
      .map((x: any) => x.symbol);
  const approvedSyms: string[] =
    details.council_approved_symbols ||
    (latestRun?.council || []).filter((c: any) => c.approved).map((c: any) => c.symbol);
  const signalSyms: string[] =
    details.intraday_signal_symbols ||
    (watchlist?.signals || [])
      .filter((s: any) => s.signal_type !== 'watch_only')
      .map((s: any) => s.symbol);

  return (
    <div className="grid" style={{ gap: 20 }}>
      <div className="header-bar">
        <div>
          <h1>策略总览与风控指挥台</h1>
          <div className="metric-label" style={{ marginTop: 2, fontSize: 11.5, color: '#94a3b8' }}>
            数据源：{summary?.data_source || '未运行'} · {summary?.details?.timeframe || '15m'} · 模式：
            {summary?.details?.execution_mode || 'semi_auto'} · 更新时间：
            {formatLocalTime(summary?.details?.data_updated_at || summary?.run_at)} · 最新行情日：
            {summary?.details?.latest_market_date || '-'}
          </div>
        </div>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <button className="btn btn-primary" disabled={loading} onClick={onScan}>
            <Play size={14} /> {loading ? '正在更新行情并扫描...' : '立即执行今日选股扫描'}
          </button>
          <button className="btn" disabled={loading} onClick={onBacktest}>
            <TrendingUp size={14} /> 运行策略历史回测
          </button>
          <button
            className={`btn ${risk?.manual_halt ? 'btn-success' : 'btn-danger'}`}
            disabled={loading}
            onClick={() => onToggleHalt(!risk?.manual_halt)}
          >
            <ShieldAlert size={14} /> {risk?.manual_halt ? '解除手动熔断' : '一键交易熔断'}
          </button>
          <button className="btn btn-danger" disabled={loading} onClick={onFlattenAll}>
            <AlertTriangle size={14} /> 紧急全平
          </button>
        </div>
      </div>

      {(() => {
        const dsTop = watchlist?.dual_sleeve_summary;
        const equityVal = risk?.equity ?? dsTop?.total_equity ?? 100000;
        const totPnlUsd = dsTop?.total_pnl_usd ?? (equityVal - 100000);
        const totPnlPct = dsTop?.total_pnl_pct ?? (totPnlUsd / 100000);
        const dayPnlPct = risk?.daily_pnl_pct ?? dsTop?.daily_pnl_pct ?? 0;
        const dayPnlUsd = dsTop?.daily_pnl_usd ?? (1 + dayPnlPct !== 0 ? (equityVal * dayPnlPct) / (1 + dayPnlPct) : 0);
        const uplUsd = dsTop?.unrealized_pnl_usd ?? 0;
        const fmtSignedUsd = (v: number) => `${v >= 0 ? '+' : '-'}$${Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
        const fmtSignedPct = (v: number) => `${v >= 0 ? '+' : ''}${(v * 100).toFixed(2)}%`;
        return (
          <div className="grid grid-4">
            <div className="card">
              <div className="metric-label">总资产 ({risk?.broker || 'local_paper'} · {risk?.broker_mode || 'paper'})</div>
              <div className="metric-val">${Number(equityVal).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
              <div className="metric-label">
                可用现金 ${(risk?.cash ?? 100000).toLocaleString()} ({((risk?.cash_reserve_pct ?? 1) * 100).toFixed(1)}%)
              </div>
              <div className="metric-label" style={{ marginTop: 4 }}>
                总仓位 <b>{((risk?.total_exposure_pct ?? 0) * 100).toFixed(1)}%</b> / 上限{' '}
                {((risk?.max_total_exposure_pct ?? 0.7) * 100).toFixed(0)}%
                {risk?.allow_exceed_exposure_override && (
                  <span className="badge badge-amber" style={{ marginLeft: 6 }}>特殊突破已开</span>
                )}
              </div>
            </div>

            <div className="card">
              <div className="metric-label">总盈利 (累计收益)</div>
              <div className={`metric-val ${totPnlUsd >= 0 ? 'pos' : 'neg'}`} style={{ fontSize: 22 }}>
                {fmtSignedUsd(totPnlUsd)}
                <span style={{ fontSize: 15, marginLeft: 6 }}>({fmtSignedPct(totPnlPct)})</span>
              </div>
              <div className="metric-label" style={{ marginTop: 4 }}>
                当前持仓浮盈 {fmtSignedUsd(uplUsd)} · 共 {dsTop?.total_positions_count ?? risk?.open_positions_count ?? 0} 只（股 {dsTop?.stock_sleeve?.count ?? 0} / ETF {dsTop?.etf_sleeve?.count ?? 0}）
              </div>
            </div>

            <div className="card">
              <div className="metric-label">当日盈利</div>
              <div className={`metric-val ${dayPnlPct >= 0 ? 'pos' : 'neg'}`} style={{ fontSize: 22 }}>
                {fmtSignedUsd(dayPnlUsd)}
                <span style={{ fontSize: 15, marginLeft: 6 }}>({fmtSignedPct(dayPnlPct)})</span>
              </div>
              <div className="metric-label" style={{ marginTop: 4 }}>
                组合回撤 {((risk?.portfolio_drawdown_pct ?? 0) * 100).toFixed(2)}%
              </div>
            </div>

            <div className="card">
              <div className="metric-label">风控熔断状态</div>
              <div style={{ marginTop: 8 }}>
                <span className={`badge ${isHalted ? 'badge-red' : 'badge-green'}`}>
                  {risk?.circuit_breaker_level || 'normal'}
                </span>
              </div>
              <div className="metric-label" style={{ marginTop: 8 }}>
                单日 -3% 冻结开仓 · 总回撤 -10% 收紧止损至 1.5×ATR
              </div>
            </div>
          </div>
        );
      })()}

      {watchlist?.dual_sleeve_summary && (() => {
        const ds = watchlist.dual_sleeve_summary;
        const st = ds.stock_sleeve || {};
        const etf = ds.etf_sleeve || {};
        const ov = ds.overall_risk || {};
        const mt = ds.market_temperature;
        const badgeForStatus = (s: string) =>
          s === 'appropriate' ? 'badge-green' : s === 'overweight' || s === 'high' ? 'badge-red' : 'badge-amber';
        const riskBadge =
          ov.level === 'low' || ov.level === 'moderate'
            ? 'badge-green'
            : ov.level === 'high'
              ? 'badge-red'
              : 'badge-amber';
        const pieSlices = [
          { name: '个股波段仓', value: Math.max(0, st.market_value ?? 0), color: '#3b82f6' },
          { name: '权益宽基 ETF', value: Math.max(0, etf.equity_etf_value ?? 0), color: '#f59e0b' },
          { name: '防守债/现金 ETF', value: Math.max(0, etf.defensive_etf_value ?? 0), color: '#10b981' },
          { name: '可用现金', value: Math.max(0, ds.available_cash ?? 0), color: '#334155' },
        ].filter((s) => s.value > 0);
        const totalEq = Math.max(1, ds.total_equity ?? 1);
        const riskColor =
          ov.level === 'low' || ov.level === 'moderate'
            ? '#10b981'
            : ov.level === 'high'
              ? '#ef4444'
              : '#f59e0b';
        return (
          <div className="card" style={{ padding: '16px 20px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 8 }}>
              <div>
                <h2 style={{ margin: 0 }}>总资金分布 · 股票 / ETF 双仓比例与风险暴露</h2>
                <div className="metric-label" style={{ marginTop: 2 }}>{ov.summary}</div>
              </div>
              <span className={`badge ${riskBadge}`}>整体风险：{ov.label || '稳健可控'}</span>
            </div>

            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'minmax(230px, 270px) 1fr',
                gap: 20,
                alignItems: 'center',
              }}
            >
              {/* Donut Chart with Center Risk Exposure */}
              <div style={{ position: 'relative', width: '100%', height: 220 }}>
                <ResponsiveContainer width="100%" height="100%">
                  <PieChart>
                    <Pie
                      data={pieSlices}
                      dataKey="value"
                      nameKey="name"
                      cx="50%"
                      cy="50%"
                      innerRadius={64}
                      outerRadius={92}
                      paddingAngle={2}
                      stroke="none"
                    >
                      {pieSlices.map((entry) => (
                        <Cell key={entry.name} fill={entry.color} />
                      ))}
                    </Pie>
                    <Tooltip
                      formatter={(val: any, name: any) => [
                        `$${Number(val).toLocaleString()} (${((Number(val) / totalEq) * 100).toFixed(1)}%)`,
                        name,
                      ]}
                      contentStyle={{
                        background: '#0f172a',
                        border: '1px solid #334155',
                        borderRadius: 8,
                        fontSize: 12,
                      }}
                    />
                  </PieChart>
                </ResponsiveContainer>
                <div
                  style={{
                    position: 'absolute',
                    inset: 0,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    justifyContent: 'center',
                    pointerEvents: 'none',
                  }}
                >
                  <div className="metric-label" style={{ fontSize: 11 }}>净权益风险暴露</div>
                  <div style={{ fontSize: 24, fontWeight: 700, color: riskColor, lineHeight: 1.15 }}>
                    {((ds.net_equity_exposure_pct ?? 0) * 100).toFixed(1)}%
                  </div>
                  <div className="metric-label" style={{ fontSize: 11, marginTop: 2 }}>
                    上限 {((ds.effective_max_exposure_pct ?? 0.7) * 100).toFixed(0)}%
                  </div>
                </div>
              </div>

              {/* Right: Total + Stock Sleeve + ETF Sleeve */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
                <div style={{ padding: '12px 14px', borderRadius: 10, background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span className="metric-label">总资金与现金储备</span>
                    <span className="badge badge-blue">名义仓位 {((ds.total_exposure_pct ?? 0) * 100).toFixed(1)}%</span>
                  </div>
                  <div style={{ fontSize: 20, fontWeight: 700, marginTop: 4 }}>
                    ${(ds.total_equity ?? 0).toLocaleString()}
                  </div>
                  <div className="metric-label" style={{ marginTop: 4, fontSize: 12 }}>
                    总持仓 <b>${(ds.total_invested ?? 0).toLocaleString()}</b> · 可用现金 <b>${(ds.available_cash ?? 0).toLocaleString()}</b> ({((ds.cash_reserve_pct ?? 0) * 100).toFixed(1)}%)
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 8, fontSize: 11 }}>
                    {pieSlices.map((s) => (
                      <span key={s.name} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                        <span style={{ width: 8, height: 8, borderRadius: '50%', background: s.color, display: 'inline-block' }} />
                        {s.name} {((s.value / totalEq) * 100).toFixed(1)}%
                      </span>
                    ))}
                  </div>
                </div>

                <div style={{ padding: '12px 14px', borderRadius: 10, background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span className="metric-label">个股波段仓 ({st.count ?? 0} 只)</span>
                    <span className={`badge ${badgeForStatus(st.status)}`}>{st.status_label || '仓位合适'}</span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginTop: 4, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 20, fontWeight: 700, color: '#60a5fa' }}>
                      ${(st.market_value ?? 0).toLocaleString()}
                    </span>
                    <span className={(st.unrealized_pnl ?? 0) >= 0 ? 'pos' : 'neg'} style={{ fontSize: 13, fontWeight: 600 }}>
                      {(st.unrealized_pnl ?? 0) >= 0 ? '+' : '-'}${Math.abs(st.unrealized_pnl ?? 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}{' '}
                      ({(st.unrealized_pnl_pct ?? 0) >= 0 ? '+' : ''}{((st.unrealized_pnl_pct ?? 0) * 100).toFixed(2)}%)
                    </span>
                  </div>
                  <div className="metric-label" style={{ marginTop: 4, fontSize: 12 }}>
                    占总资金 <b>{((st.pct_of_equity ?? 0) * 100).toFixed(1)}%</b> · 配额 ${(st.cap_usd ?? 0).toLocaleString()}（用 {((st.cap_usage_pct ?? 0) * 100).toFixed(0)}%）
                  </div>
                  <div className="metric-label" style={{ marginTop: 4, fontSize: 11.5 }}>{st.hint}</div>
                </div>

                <div style={{ padding: '12px 14px', borderRadius: 10, background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span className="metric-label">ETF 配置仓 ({etf.count ?? 0} 只)</span>
                    <span className={`badge ${badgeForStatus(etf.status)}`}>{etf.status_label || '配置合适'}</span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginTop: 4, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 20, fontWeight: 700, color: '#34d399' }}>
                      ${(etf.market_value ?? 0).toLocaleString()}
                    </span>
                    <span className={(etf.unrealized_pnl ?? 0) >= 0 ? 'pos' : 'neg'} style={{ fontSize: 13, fontWeight: 600 }}>
                      {(etf.unrealized_pnl ?? 0) >= 0 ? '+' : '-'}${Math.abs(etf.unrealized_pnl ?? 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}{' '}
                      ({(etf.unrealized_pnl_pct ?? 0) >= 0 ? '+' : ''}{((etf.unrealized_pnl_pct ?? 0) * 100).toFixed(2)}%)
                    </span>
                  </div>
                  <div className="metric-label" style={{ marginTop: 4, fontSize: 12 }}>
                    占总资金 <b>{((etf.pct_of_equity ?? 0) * 100).toFixed(1)}%</b> · 权益 ${(etf.equity_etf_value ?? 0).toLocaleString()} / 防守 ${(etf.defensive_etf_value ?? 0).toLocaleString()}
                  </div>
                  <div className="metric-label" style={{ marginTop: 4, fontSize: 11.5 }}>{etf.hint}</div>
                </div>
              </div>
            </div>

            {mt && (() => {
              const sentTemp = Number(mt.us_market_temp ?? mt.sentiment_temp ?? 50);
              const erpTemp = Number(mt.erp_temp ?? 50);
              const isRateHike = Boolean(mt.rate_hike_trend ?? mt.rate_hike);
              return (
                <div
                  style={{
                    marginTop: 14,
                    paddingTop: 12,
                    borderTop: '1px solid var(--border)',
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    gap: 16,
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 18, flexWrap: 'wrap' }}>
                    <TemperatureGauge value={sentTemp} label="趋势情绪温度" compact />
                    <TemperatureGauge value={erpTemp} label="股债估值温度 (ERP)" compact />
                  </div>
                  <div style={{ flex: 1, minWidth: 240, fontSize: 12.5 }}>
                    <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 4 }}>
                      <b>大盘温度与仓位风险联动</b>
                      <span className={`badge ${ov.market_risk_level === 'high' ? 'badge-red' : ov.market_risk_level === 'elevated' ? 'badge-amber' : 'badge-green'}`}>
                        外部大盘敏感风险: {(ov.market_risk_level || 'low').toUpperCase()}
                      </span>
                      {isRateHike && <span className="badge badge-amber">利率上行通道</span>}
                    </div>
                    <div className="metric-label" style={{ fontSize: 12 }}>
                      趋势情绪 <b>{sentTemp.toFixed(1)}°C</b> · ERP 估值温度{' '}
                      <b>{erpTemp.toFixed(1)}°C</b>
                      {mt.tnx_val != null ? ` · 10Y美债 ${mt.tnx_val}%` : ''}
                      {mt.status_label ? ` · ${mt.status_label}` : ''}
                    </div>
                    <div className="metric-label" style={{ marginTop: 4, fontSize: 12, color: '#93c5fd' }}>
                      当前仓位风险：净权益暴露 <b>{((ds.net_equity_exposure_pct ?? 0) * 100).toFixed(1)}%</b>（上限{' '}
                      {((ds.effective_max_exposure_pct ?? 0.7) * 100).toFixed(0)}%），整体评估为 <b>{ov.label}</b>。
                    </div>
                  </div>
                </div>
              );
            })()}
          </div>
        );
      })()}

      <div className="card">
        <h2>当日信号漏斗 (点击数字 &gt; 0 的卡片可快速定位对应股票)</h2>
        {summary ? (
          <div className="grid grid-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
            <div
              className="card"
              style={{ background: 'var(--bg-elevated)', cursor: 'pointer' }}
              onClick={() => onNavigate('config')}
              title="点击管理股票池与 ETF 池"
            >
              <div className="metric-label">1. 股票+ETF 池</div>
              <div className="metric-val">{summary.universe_total}</div>
            </div>
            <div
              className="card"
              style={{ background: 'var(--bg-elevated)', cursor: summary.liquidity_passed > 0 ? 'pointer' : 'default' }}
              onClick={() => summary.liquidity_passed > 0 && onNavigate('config')}
            >
              <div className="metric-label">2. ≥$5B & 高流动性</div>
              <div className="metric-val">{summary.liquidity_passed}</div>
            </div>
            <div
              className="card"
              style={{
                background: 'var(--bg-elevated)',
                cursor: summary.indicator_passed > 0 ? 'pointer' : 'default',
                borderColor: summary.indicator_passed > 0 ? 'rgba(59,130,246,0.55)' : undefined,
              }}
              onClick={() => summary.indicator_passed > 0 && onNavigate('pattern', indicatorSyms[0])}
              title="点击查看通过技术指标过滤的标的"
            >
              <div className="metric-label">3. 技术指标过滤</div>
              <div className="metric-val">{summary.indicator_passed}</div>
              {indicatorSyms.length > 0 && (
                <div className="tag-list" style={{ marginTop: 6 }}>
                  {indicatorSyms.slice(0, 4).map((s) => (
                    <span
                      key={s}
                      className="badge badge-blue"
                      onClick={(e) => {
                        e.stopPropagation();
                        onNavigate('chart', s);
                      }}
                      title={`点击查看 ${s} K 线图`}
                    >
                      {s}
                    </span>
                  ))}
                </div>
              )}
            </div>
            <div
              className="card"
              style={{
                background: 'var(--bg-elevated)',
                cursor: summary.pattern_passed > 0 ? 'pointer' : 'default',
                borderColor: summary.pattern_passed > 0 ? 'rgba(59,130,246,0.55)' : undefined,
              }}
              onClick={() => summary.pattern_passed > 0 && onNavigate('pattern', patternSyms[0])}
              title="点击进入相似 K 线实验室"
            >
              <div className="metric-label">4. 相似 K 线达标</div>
              <div className="metric-val">{summary.pattern_passed}</div>
              {patternSyms.length > 0 && (
                <div className="tag-list" style={{ marginTop: 6 }}>
                  {patternSyms.slice(0, 4).map((s) => (
                    <span
                      key={s}
                      className="badge badge-blue"
                      onClick={(e) => {
                        e.stopPropagation();
                        onNavigate('pattern', s);
                      }}
                    >
                      {s}
                    </span>
                  ))}
                </div>
              )}
            </div>
            <div
              className="card"
              style={{
                background: 'var(--bg-elevated)',
                cursor: summary.council_approved > 0 ? 'pointer' : 'default',
                borderColor: summary.council_approved > 0 ? 'rgba(16,185,129,0.65)' : undefined,
              }}
              onClick={() => summary.council_approved > 0 && onNavigate('agents', approvedSyms[0])}
              title="点击快速定位至 4 流派 Agent 批准标的"
            >
              <div className="metric-label">5. 4 Agent 批准</div>
              <div className="metric-val pos">{summary.council_approved}</div>
              {approvedSyms.length > 0 && (
                <div className="tag-list" style={{ marginTop: 6 }}>
                  {approvedSyms.map((s) => (
                    <span
                      key={s}
                      className="badge badge-green"
                      onClick={(e) => {
                        e.stopPropagation();
                        onNavigate('agents', s);
                      }}
                    >
                      {s} →
                    </span>
                  ))}
                </div>
              )}
            </div>
            <div
              className="card"
              style={{
                background: 'var(--bg-elevated)',
                cursor: summary.intraday_signals > 0 ? 'pointer' : 'default',
                borderColor: summary.intraday_signals > 0 ? 'rgba(16,185,129,0.75)' : undefined,
              }}
              onClick={() => summary.intraday_signals > 0 && onNavigate('execution', signalSyms[0])}
              title="点击快速定位至小时以下买点审批队列"
            >
              <div className="metric-label">6. 小时以下买点</div>
              <div className="metric-val pos">{summary.intraday_signals}</div>
              {signalSyms.length > 0 && (
                <div className="tag-list" style={{ marginTop: 6 }}>
                  {signalSyms.map((s) => (
                    <span
                      key={s}
                      className="badge badge-green"
                      onClick={(e) => {
                        e.stopPropagation();
                        onNavigate('execution', s);
                      }}
                    >
                      {s} 买入 →
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="metric-label">尚未执行扫描，点击右上角「立即执行今日选股扫描」即可生成全链路漏斗。</div>
        )}
      </div>

      {(() => {
        const allPositions = watchlist?.positions || [];
        const stockPositions = allPositions.filter((p: any) => p.asset_class !== 'etf');
        const etfFromMain = allPositions.filter((p: any) => p.asset_class === 'etf');
        const etfFromSleeve = watchlist?.etf_positions || [];
        const etfPositions = [...etfFromMain, ...etfFromSleeve];
        const equity = risk?.equity ?? watchlist?.dual_sleeve_summary?.total_equity ?? 0;
        const stockPnl = watchlist?.dual_sleeve_summary?.stock_sleeve?.unrealized_pnl ??
          stockPositions.reduce((acc: number, x: any) => acc + Number(x.unrealized_pnl || 0), 0);
        const stockPnlPct = watchlist?.dual_sleeve_summary?.stock_sleeve?.unrealized_pnl_pct ?? 0;
        const etfPnl = watchlist?.dual_sleeve_summary?.etf_sleeve?.unrealized_pnl ??
          etfPositions.reduce((acc: number, x: any) => acc + Number(x.unrealized_pnl || 0), 0);
        const etfPnlPct = watchlist?.dual_sleeve_summary?.etf_sleeve?.unrealized_pnl_pct ?? 0;
        const fmtPnl = (v: number, pct: number) =>
          `${v >= 0 ? '+' : '-'}$${Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} (${pct >= 0 ? '+' : ''}${(pct * 100).toFixed(2)}%)`;

        return (
          <div className="grid grid-2">
            {/* Stock Holdings Card */}
            <div className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <h2 style={{ margin: 0 }}>个股持仓明细 ({stockPositions.length} 只)</h2>
                  <span className={stockPnl >= 0 ? 'pos' : 'neg'} style={{ fontSize: 13, fontWeight: 700 }}>
                    盈利 {fmtPnl(stockPnl, stockPnlPct)}
                  </span>
                </div>
                <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => onNavigate('execution')}>
                  去持仓管理 →
                </button>
              </div>
              {stockPositions.length === 0 ? (
                <div className="metric-label">当前无个股持仓。</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>标的</th>
                        <th>股数 / 市值</th>
                        <th>占总资产</th>
                        <th>成本 / 现价</th>
                        <th>止损价</th>
                        <th>浮盈 / 盈亏比</th>
                      </tr>
                    </thead>
                    <tbody>
                      {stockPositions.map((p: any) => {
                        const marketValue = p.market_value ?? p.qty * p.current_price;
                        const costBasis = p.qty * p.avg_entry_price;
                        const pnlPct =
                          typeof p.unrealized_pnl_pct === 'number'
                            ? p.unrealized_pnl_pct
                            : costBasis > 0
                              ? p.unrealized_pnl / costBasis
                              : 0;
                        const portfolioWeight =
                          typeof p.portfolio_weight_pct === 'number'
                            ? p.portfolio_weight_pct
                            : equity > 0
                              ? marketValue / equity
                              : 0;
                        return (
                          <tr
                            key={p.symbol}
                            style={{ cursor: 'pointer' }}
                            onClick={() => onNavigate('chart', p.symbol)}
                            title="点击查看 K 线图"
                          >
                            <td>
                              <div>
                                <b>{p.symbol}</b>{' '}
                                <span className="badge badge-blue" style={{ fontSize: 10 }}>个股</span>{' '}
                                <span
                                  className={`badge ${p.stage === 'scaled_trailing' || p.stage === 'trailing' ? 'badge-green' : p.stage === 'breakeven' ? 'badge-amber' : 'badge-purple'}`}
                                  style={{ fontSize: 10 }}
                                  title={
                                    p.stage === 'scaled_trailing' || p.stage === 'trailing'
                                      ? '追踪止盈期：已锁定 50% 利润，剩余仓位由 2.5×ATR 吊灯止损动态上移保护'
                                      : p.stage === 'breakeven'
                                        ? '保本保护期：盈利已达目标R，止损已上移至成本价'
                                        : '初始止损期：刚建仓，尚未触发保本线，由初始硬止损单保护'
                                  }
                                >
                                  {p.stage === 'scaled_trailing' || p.stage === 'trailing' ? '追踪止盈' : p.stage === 'breakeven' ? '已保本' : '初始止损'}
                                </span>
                              </div>
                              {p.name && p.name !== p.symbol && (
                                <div className="metric-label" style={{ fontSize: 11 }}>{p.name}</div>
                              )}
                            </td>
                            <td>
                              {p.qty} 股 (${marketValue.toLocaleString(undefined, { maximumFractionDigits: 0 })})
                            </td>
                            <td>
                              <b>{(portfolioWeight * 100).toFixed(1)}%</b>
                            </td>
                            <td>${p.avg_entry_price} / ${p.current_price}</td>
                            <td className="neg">${p.current_stop_price}</td>
                            <td className={p.unrealized_pnl >= 0 ? 'pos' : 'neg'}>
                              <div>
                                {p.unrealized_pnl >= 0 ? '+' : '-'}$
                                {Math.abs(p.unrealized_pnl).toLocaleString(undefined, {
                                  minimumFractionDigits: 2,
                                  maximumFractionDigits: 2,
                                })}{' '}
                                ({pnlPct >= 0 ? '+' : ''}
                                {(pnlPct * 100).toFixed(2)}%)
                              </div>
                              {typeof p.unrealized_r === 'number' && (
                                <div style={{ fontSize: 11, opacity: 0.85 }}>
                                  {p.unrealized_r >= 0 ? '+' : ''}
                                  {p.unrealized_r}R
                                </div>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            {/* ETF Holdings Card */}
            <div className="card">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <h2 style={{ margin: 0 }}>ETF 持仓明细 ({etfPositions.length} 只)</h2>
                  <span className={etfPnl >= 0 ? 'pos' : 'neg'} style={{ fontSize: 13, fontWeight: 700 }}>
                    盈利 {fmtPnl(etfPnl, etfPnlPct)}
                  </span>
                </div>
                <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => onNavigate('etf')}>
                  去 ETF 配置 →
                </button>
              </div>
              {etfPositions.length === 0 ? (
                <div className="metric-label">当前无 ETF 持仓。</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>标的 / 类别</th>
                        <th>股数 / 市值</th>
                        <th>占总资产</th>
                        <th>成本 / 现价</th>
                        <th>浮盈</th>
                      </tr>
                    </thead>
                    <tbody>
                      {etfPositions.map((p: any) => {
                        const marketValue = p.market_value ?? p.qty * p.current_price;
                        const costBasis = p.qty * p.avg_entry_price;
                        const pnlPct =
                          typeof p.unrealized_pnl_pct === 'number'
                            ? p.unrealized_pnl_pct
                            : costBasis > 0
                              ? p.unrealized_pnl / costBasis
                              : 0;
                        const portfolioWeight =
                          typeof p.portfolio_weight_pct === 'number'
                            ? p.portfolio_weight_pct
                            : equity > 0
                              ? marketValue / equity
                              : 0;
                        const isDef = p.etf_bucket === 'defensive';
                        return (
                          <tr
                            key={p.symbol}
                            style={{ cursor: 'pointer' }}
                            onClick={() => onNavigate('chart', p.symbol)}
                            title="点击查看 K 线图"
                          >
                            <td>
                              <div>
                                <b>{p.symbol}</b>{' '}
                                <span className={`badge ${isDef ? 'badge-green' : 'badge-amber'}`} style={{ fontSize: 10 }}>
                                  {isDef ? '防守债/金' : '权益大盘'}
                                </span>
                              </div>
                              {p.name && (
                                <div className="metric-label" style={{ fontSize: 11 }}>{p.name}</div>
                              )}
                            </td>
                            <td>
                              {p.qty} 股 (${marketValue.toLocaleString(undefined, { maximumFractionDigits: 0 })})
                            </td>
                            <td>
                              <b>{(portfolioWeight * 100).toFixed(1)}%</b>
                            </td>
                            <td>${p.avg_entry_price} / ${p.current_price}</td>
                            <td className={p.unrealized_pnl >= 0 ? 'pos' : 'neg'}>
                              {p.unrealized_pnl >= 0 ? '+' : '-'}$
                              {Math.abs(p.unrealized_pnl).toLocaleString(undefined, {
                                minimumFractionDigits: 2,
                                maximumFractionDigits: 2,
                              })}{' '}
                              ({pnlPct >= 0 ? '+' : ''}
                              {(pnlPct * 100).toFixed(2)}%)
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        );
      })()}

      <div className="grid">
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <h2 style={{ margin: 0 }}>最近买卖成交与止损单状态</h2>
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => onNavigate('execution')}>
              查看全部日志 →
            </button>
          </div>
          {(watchlist?.orders || []).length === 0 ? (
            <div className="metric-label">暂无买卖成交记录。</div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>时间</th>
                    <th>标的 / 方向</th>
                    <th>股数 / 价格</th>
                    <th>成交状态</th>
                  </tr>
                </thead>
                <tbody>
                  {(watchlist?.orders || []).slice(0, 6).map((o: any) => (
                    <tr key={o.id}>
                      <td style={{ fontSize: 11 }}>{o.created_at?.slice(5, 19).replace('T', ' ')}</td>
                      <td>
                        <b>{o.symbol}</b>{' '}
                        <span className={`badge ${o.side === 'buy' ? 'badge-green' : 'badge-amber'}`}>
                          {o.side === 'buy' ? '买入' : '卖出/止损'} · {o.order_type}
                        </span>
                      </td>
                      <td>
                        {o.qty} 股 @ {o.limit_price ? `$${o.limit_price}` : o.stop_price ? `止损 $${o.stop_price}` : '-'}
                      </td>
                      <td>
                        <span className={`badge ${o.status === 'filled_paper' ? 'badge-green' : 'badge-blue'}`}>
                          {o.status === 'filled_paper' ? '已成交 (模拟盘)' : o.status === 'active_stop' ? '止损单生效中' : o.status}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 10 }}>
          <div>
            <h2 style={{ margin: 0 }}>我的账户收益曲线 vs 标普500 (SPY)</h2>
            <div className="metric-label" style={{ marginTop: 2 }}>
              基于真实账户净值（{curveData?.broker === 'alpaca' ? 'Alpaca Paper 实时曲线' : '本地模拟盘'}）与标普500 (SPY) 同期累计收益率 (%) 对比
            </div>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {[
              { id: '1D', label: '今日 1D' },
              { id: '1W', label: '近1周 1W' },
              { id: '1M', label: '近1月 1M' },
              { id: '3M', label: '近3月 3M' },
              { id: '1A', label: '近1年 1A' },
            ].map((p) => (
              <button
                key={p.id}
                className={`btn ${(curveData?.period || curvePeriod) === p.id ? 'btn-primary' : ''}`}
                style={{ padding: '4px 10px', fontSize: 12 }}
                disabled={curveLoading}
                onClick={() => setCurvePeriod(p.id)}
              >
                {p.label}
              </button>
            ))}
          </div>
        </div>

        {curveData && (curveData.points || []).length > 0 ? (
          <>
            <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap', marginBottom: 12, fontSize: 13 }}>
              <span>
                我的组合收益：
                <b className={curveData.portfolio_return_pct >= 0 ? 'pos' : 'neg'}>
                  {curveData.portfolio_return_pct >= 0 ? '+' : ''}
                  {Number(curveData.portfolio_return_pct).toFixed(2)}%
                </b>
                <span className="metric-label" style={{ marginLeft: 4 }}>
                  ({curveData.pnl_usd >= 0 ? '+' : '-'}${Math.abs(Number(curveData.pnl_usd || 0)).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })})
                </span>
              </span>
              <span>
                标普500 (SPY)：
                <b className={curveData.spy_return_pct >= 0 ? 'pos' : 'neg'}>
                  {curveData.spy_return_pct >= 0 ? '+' : ''}
                  {Number(curveData.spy_return_pct).toFixed(2)}%
                </b>
              </span>
              <span>
                超额收益 (Alpha)：
                <b className={curveData.alpha_pct >= 0 ? 'pos' : 'neg'}>
                  {curveData.alpha_pct >= 0 ? '+' : ''}
                  {Number(curveData.alpha_pct).toFixed(2)}%
                </b>
              </span>
              <span>
                区间最大回撤：
                <b className="neg">{Number(curveData.max_drawdown_pct || 0).toFixed(2)}%</b>
              </span>
            </div>
            <div style={{ width: '100%', height: 270 }}>
              <ResponsiveContainer>
                <AreaChart data={curveData.points}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#253047" />
                  <XAxis dataKey="date" stroke="#93a4be" fontSize={11} minTickGap={28} />
                  <YAxis
                    stroke="#93a4be"
                    fontSize={11}
                    domain={['auto', 'auto']}
                    tickFormatter={(v: number) => `${v >= 0 ? '+' : ''}${Number(v).toFixed(2)}%`}
                  />
                  <ReferenceLine y={0} stroke="#475569" strokeDasharray="4 4" />
                  <Tooltip
                    contentStyle={{ background: '#121827', border: '1px solid #253047', borderRadius: 8, fontSize: 12 }}
                    formatter={(val: any, name: any, item: any) => {
                      const num = Number(val);
                      const str = `${num >= 0 ? '+' : ''}${num.toFixed(2)}%`;
                      if (name === '我的组合收益' && item?.payload?.equity) {
                        return [`${str} (净值 $${Number(item.payload.equity).toLocaleString()})`, name];
                      }
                      return [str, name];
                    }}
                  />
                  <Area
                    type="monotone"
                    dataKey="portfolio_return_pct"
                    name="我的组合收益"
                    stroke="#3b82f6"
                    strokeWidth={2}
                    fill="rgba(59,130,246,0.18)"
                  />
                  <Area
                    type="monotone"
                    dataKey="spy_return_pct"
                    name="标普500 (SPY)"
                    stroke="#f59e0b"
                    strokeWidth={1.8}
                    strokeDasharray="4 3"
                    fill="transparent"
                  />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </>
        ) : (
          <div className="metric-label">
            {curveLoading ? '正在加载账户实时收益曲线...' : '暂无收益曲线数据。'}
          </div>
        )}
      </div>
    </div>
  );
};
