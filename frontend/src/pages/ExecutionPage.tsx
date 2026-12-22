import React, { useRef, useState } from 'react';
import { Check, X, Activity, Layers, RefreshCw, ShieldCheck } from 'lucide-react';
import { api, PullbackReport } from '../services/api';

interface Props {
  watchlist: any;
  loading: boolean;
  focusedSymbol?: string;
  onOpenChart?: (symbol: string) => void;
  onApprove: (id: string) => void;
  onReject: (id: string) => void;
  onClosePos: (symbol: string, qty?: number) => void;
  onPyramidAdd: (symbol: string) => void;
  onSyncAlpaca?: () => Promise<void> | void;
  onRunLifecycle?: () => Promise<void> | void;
}

export const ExecutionPage: React.FC<Props> = ({
  watchlist,
  loading,
  focusedSymbol,
  onOpenChart,
  onApprove,
  onReject,
  onClosePos,
  onPyramidAdd,
  onSyncAlpaca,
  onRunLifecycle,
}) => {
  const [probeSymbol, setProbeSymbol] = useState(focusedSymbol || 'AAPL');
  React.useEffect(() => {
    if (focusedSymbol) setProbeSymbol(focusedSymbol);
  }, [focusedSymbol]);
  const [probeResult, setProbeResult] = useState<{ pullback_report: PullbackReport; rule_summary: any } | null>(null);
  const [probing, setProbing] = useState(false);
  const busySignalIdsRef = useRef<Set<string>>(new Set());

  const handleActionOnce = async (id: string, fn: (sigId: string) => void | Promise<void>) => {
    if (loading || busySignalIdsRef.current.has(id)) return;
    busySignalIdsRef.current.add(id);
    try {
      await fn(id);
    } finally {
      busySignalIdsRef.current.delete(id);
    }
  };

  const runProbe = async () => {
    if (!probeSymbol.trim()) return;
    setProbing(true);
    try {
      const res = await api.evaluatePullback(probeSymbol.trim().toUpperCase());
      setProbeResult(res);
    } finally {
      setProbing(false);
    }
  };

  const signals = watchlist?.signals || [];
  const positions = watchlist?.positions || [];
  const orders = watchlist?.orders || [];
  const isAlpaca = watchlist?.risk?.broker === 'alpaca';
  const lastCheckAt = watchlist?.last_lifecycle_check?.checked_at;

  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>小时以下择时执行、持仓管理与回踩 20 日线概率评估</h1>
          <div className="metric-label" style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginTop: 4 }}>
            <span className={`badge ${isAlpaca ? 'badge-green' : 'badge-blue'}`}>
              {isAlpaca ? 'Alpaca Paper 已连通' : '本地模拟盘'}
            </span>
            <span>
              Semi-Auto 人工审批下单 · 3 阶段止盈止损 (+1R 保本 / +2R 平半 + 2.5×ATR 吊灯) · Stop-Market 保护
            </span>
            {lastCheckAt && (
              <span style={{ opacity: 0.8 }}>
                · 最近巡检: {String(lastCheckAt).slice(0, 19).replace('T', ' ')} UTC
              </span>
            )}
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {onSyncAlpaca && (
            <button className="btn" disabled={loading} onClick={onSyncAlpaca}>
              <RefreshCw size={14} /> 同步 Alpaca 持仓
            </button>
          )}
          {onRunLifecycle && (
            <button className="btn btn-primary" disabled={loading} onClick={onRunLifecycle}>
              <ShieldCheck size={14} /> 立即巡检 3 阶段止盈止损
            </button>
          )}
        </div>
      </div>

      {/* Live MA20 Pullback Probability Evaluator */}
      <div className="card">
        <h2>回踩 20 日线“加仓 vs 止盈”确定性概率查询器</h2>
        <div style={{ display: 'flex', gap: 10, marginBottom: 12 }}>
          <input
            value={probeSymbol}
            onChange={(e) => setProbeSymbol(e.target.value)}
            placeholder="输入美股或 ETF 代码 (如 AAPL / SPY)"
            style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '8px 12px', borderRadius: 8 }}
          />
          <button className="btn btn-primary" disabled={probing} onClick={runProbe}>
            <Activity size={14} /> 计算历史条件概率
          </button>
        </div>

        {probeResult && (
          <div className="grid grid-4" style={{ background: 'var(--bg-elevated)', padding: 14, borderRadius: 10 }}>
            <div>
              <div className="metric-label">趋势与 20 日线乖离</div>
              <div style={{ fontWeight: 700, marginTop: 4 }}>
                {probeResult.pullback_report.in_bullish_alignment ? 'MA20 > MA60 多头排列' : '非多头排列'}
              </div>
              <div className="metric-label">
                距 MA20: {(probeResult.pullback_report.dist_to_ma20_pct * 100).toFixed(2)}%
              </div>
            </div>
            <div>
              <div className="metric-label">建议加仓概率 (95% Wilson CI)</div>
              <div className="metric-val pos" style={{ fontSize: 20 }}>
                {(probeResult.pullback_report.add_probability_adjusted * 100).toFixed(1)}%
              </div>
              <div className="metric-label">
                区间 {(probeResult.pullback_report.add_ci_low * 100).toFixed(0)}% ~ {(probeResult.pullback_report.add_ci_high * 100).toFixed(0)}% (N={probeResult.pullback_report.sample_count})
              </div>
            </div>
            <div>
              <div className="metric-label">建议止盈概率 (95% Wilson CI)</div>
              <div className="metric-val warn" style={{ fontSize: 20 }}>
                {(probeResult.pullback_report.take_profit_probability_adjusted * 100).toFixed(1)}%
              </div>
              <div className="metric-label">
                区间 {(probeResult.pullback_report.tp_ci_low * 100).toFixed(0)}% ~ {(probeResult.pullback_report.tp_ci_high * 100).toFixed(0)}%
              </div>
            </div>
            <div>
              <div className="metric-label">综合建议与续持状态</div>
              <div style={{ marginTop: 6 }}>
                <span className="badge badge-blue">{probeResult.pullback_report.recommendation}</span>
                {probeResult.rule_summary?.extend_hold_active && (
                  <span className="badge badge-green" style={{ marginLeft: 6 }}>MA20/MA60 续持豁免生效</span>
                )}
              </div>
              <div className="metric-label" style={{ marginTop: 6 }}>{probeResult.pullback_report.rationale}</div>
            </div>
          </div>
        )}
      </div>

      {/* Intraday Watchlist & Approval Queue */}
      <div className="card">
        <h2>1. 小时以下入场信号观察队列 (Semi-Auto 审批)</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>标的</th>
                <th>周期 / 信号</th>
                <th>建议限价</th>
                <th>初始止损 (1R)</th>
                <th>+1R 保本 / +2R 减半</th>
                <th>建议股数 / 风险</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {signals.length === 0 ? (
                <tr><td colSpan={8} className="metric-label">暂无入场信号</td></tr>
              ) : (
                signals.map((s: any) => {
                  const isFocused = focusedSymbol && s.symbol?.toUpperCase() === focusedSymbol.toUpperCase();
                  return (
                  <tr
                    key={s.id}
                    style={isFocused ? { background: 'rgba(16,185,129,0.12)' } : undefined}
                  >
                    <td>
                      <b
                        style={{ cursor: onOpenChart ? 'pointer' : 'default', textDecoration: onOpenChart ? 'underline' : 'none' }}
                        onClick={() => onOpenChart && onOpenChart(s.symbol)}
                        title="点击打开 K 线图"
                      >
                        {s.symbol}
                      </b>{' '}
                      <span className="badge badge-purple">{s.asset_type}</span>
                    </td>
                    <td>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        {s.strategy_style === 'monthly_macd_trend' && (
                          <span className="badge badge-green" style={{ fontSize: 10 }}>月线趋势</span>
                        )}
                        <span>{s.timeframe} · {s.signal_type}</span>
                      </div>
                      {s.notes && (
                        <div className="metric-label" style={{ fontSize: 11, marginTop: 2 }}>
                          {s.notes}
                        </div>
                      )}
                    </td>
                    <td>${s.entry_price}</td>
                    <td className="neg">${s.initial_stop_price} (${s.one_r})</td>
                    <td>
                      ${s.breakeven_trigger_price} /{' '}
                      <span className="pos">
                        {s.strategy_style === 'monthly_macd_trend' ? '死叉离场' : `$${s.scale_out_price}`}
                      </span>
                    </td>
                    <td>{s.suggested_shares} 股 (${s.risk_amount})</td>
                    <td>
                      <span className={`badge ${s.status === 'executed' ? 'badge-green' : s.status === 'pending_approval' ? 'badge-amber' : 'badge-blue'}`}>
                        {s.status}
                      </span>
                    </td>
                    <td>
                      {s.status === 'pending_approval' && (
                        <div style={{ display: 'flex', gap: 6 }}>
                          <button className="btn btn-success" disabled={loading} onClick={() => handleActionOnce(s.id, onApprove)}>
                            <Check size={12} /> 审批下单
                          </button>
                          <button className="btn btn-danger" disabled={loading} onClick={() => handleActionOnce(s.id, onReject)}>
                            <X size={12} /> 忽略
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Active Positions */}
      <div className="card">
        <h2>2. 当前持仓与 3 阶段追踪止损状态</h2>
        <div className="table-wrap">
          {(() => {
            const equity = watchlist?.risk?.equity ?? 0;
            const totalHoldingsValue = positions.reduce(
              (acc: number, x: any) => acc + (x.market_value ?? x.qty * x.current_price),
              0
            );
            return (
              <table>
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>股数 / 市值</th>
                    <th>占整体比重</th>
                    <th>成本 / 现价</th>
                    <th>当前 Stop-Market</th>
                    <th>浮盈 / 盈亏比</th>
                    <th>阶段 / 动态规则</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {positions.length === 0 ? (
                    <tr><td colSpan={8} className="metric-label">当前无持仓</td></tr>
                  ) : (
                    positions.map((p: any) => {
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
                      const holdingsWeight =
                        typeof p.holdings_weight_pct === 'number'
                          ? p.holdings_weight_pct
                          : totalHoldingsValue > 0
                            ? marketValue / totalHoldingsValue
                            : 0;
                      return (
                        <tr key={p.symbol}>
                          <td><b>{p.symbol}</b></td>
                          <td>
                            {p.qty} 股 (${marketValue.toLocaleString(undefined, { maximumFractionDigits: 0 })})
                          </td>
                          <td
                            title={`占总净值 ${(portfolioWeight * 100).toFixed(2)}% / 占持仓市值 ${(holdingsWeight * 100).toFixed(2)}%`}
                          >
                            <div><b>{(portfolioWeight * 100).toFixed(1)}%</b></div>
                            <div style={{ fontSize: 11, color: '#94a3b8' }}>
                              持仓 {(holdingsWeight * 100).toFixed(1)}%
                            </div>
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
                            <div style={{ fontSize: 11, opacity: 0.85 }}>
                              {p.unrealized_r >= 0 ? '+' : ''}
                              {p.unrealized_r}R
                            </div>
                          </td>
                          <td>
                            <span className="badge badge-blue">{p.stage}</span>
                            {p.extend_hold_active && <span className="badge badge-green" style={{ marginLeft: 6 }}>MA20/60续持</span>}
                          </td>
                          <td>
                            <div style={{ display: 'flex', gap: 6 }}>
                              <button className="btn" disabled={loading} onClick={() => onPyramidAdd(p.symbol)}>
                                <Layers size={12} /> 金字塔加仓
                              </button>
                              <button className="btn btn-danger" disabled={loading} onClick={() => onClosePos(p.symbol)}>
                                平仓
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            );
          })()}
        </div>
      </div>

      {/* Order Audit Log */}
      <div className="card">
        <h2>3. 订单与风控日志</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>标的</th>
                <th>方向 / 类型</th>
                <th>股数</th>
                <th>限价 / 止损价</th>
                <th>状态</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              {orders.length === 0 ? (
                <tr><td colSpan={7} className="metric-label">暂无成交与挂单日志</td></tr>
              ) : (
                orders.slice(0, 20).map((o: any) => (
                  <tr key={o.id}>
                    <td>{o.created_at?.slice(0, 19).replace('T', ' ')}</td>
                    <td><b>{o.symbol}</b></td>
                    <td>{o.side.toUpperCase()} · {o.order_type}</td>
                    <td>{o.qty}</td>
                    <td>{o.limit_price ? `$${o.limit_price}` : '-'} / {o.stop_price ? `$${o.stop_price}` : '-'}</td>
                    <td><span className="badge badge-green">{o.status}</span></td>
                    <td>{o.reason}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
