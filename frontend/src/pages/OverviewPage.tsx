import React from 'react';
import { ShieldAlert, Play, TrendingUp, AlertTriangle } from 'lucide-react';
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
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
  onNavigate: (tab: 'overview' | 'config' | 'pattern' | 'agents' | 'execution' | 'chart', symbol?: string) => void;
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
          <div className="metric-label">
            美股多周期波段（数天至数周）· 历史相似 K 线 + 4 流派并发 Agent + 小时以下择时
          </div>
          <div className="metric-label" style={{ marginTop: 3, fontSize: 11.5, color: '#94a3b8' }}>
            数据更新时间：{formatLocalTime(summary?.details?.data_updated_at || summary?.run_at)} · 最新行情日：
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

      <div className="grid grid-4">
        <div className="card">
          <div className="metric-label">账户净值 ({risk?.broker || 'local_paper'} · {risk?.broker_mode || 'paper'})</div>
          <div className="metric-val">${(risk?.equity ?? 100000).toLocaleString()}</div>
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
          <div className="metric-label">当日盈亏 / 组合最大回撤</div>
          <div className={`metric-val ${(risk?.daily_pnl_pct ?? 0) >= 0 ? 'pos' : 'neg'}`}>
            {((risk?.daily_pnl_pct ?? 0) * 100).toFixed(2)}%
          </div>
          <div className="metric-label">
            组合回撤 {((risk?.portfolio_drawdown_pct ?? 0) * 100).toFixed(2)}% · 持仓 {risk?.open_positions_count ?? 0} 只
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
        <div className="card">
          <div className="metric-label">最近扫描数据源与周期</div>
          <div className="metric-val" style={{ fontSize: 18 }}>
            {summary?.data_source || '未运行'} · {summary?.details?.timeframe || '15m'}
          </div>
          <div className="metric-label">
            更新时间：{formatLocalTime(summary?.details?.data_updated_at || summary?.run_at)}
          </div>
          <div className="metric-label" style={{ marginTop: 2 }}>
            最新行情日：{summary?.details?.latest_market_date || '-'} · 模式：{summary?.details?.execution_mode || 'semi_auto'}
          </div>
        </div>
      </div>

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

      <div className="grid grid-2">
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <h2 style={{ margin: 0 }}>当前持仓明细 ({(watchlist?.positions || []).length} 只)</h2>
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => onNavigate('execution')}>
              去持仓管理 →
            </button>
          </div>
          {(watchlist?.positions || []).length === 0 ? (
            <div className="metric-label">当前空仓，暂无持仓。</div>
          ) : (() => {
            const positions = watchlist?.positions || [];
            const equity = risk?.equity ?? 0;
            const totalHoldingsValue = positions.reduce(
              (acc: number, x: any) => acc + (x.market_value ?? x.qty * x.current_price),
              0
            );
            return (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>标的</th>
                      <th>股数 / 市值</th>
                      <th>占整体比重</th>
                      <th>成本 / 现价</th>
                      <th>止损价</th>
                      <th>浮盈 / 盈亏比</th>
                    </tr>
                  </thead>
                  <tbody>
                    {positions.map((p: any) => {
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
                        <tr
                          key={p.symbol}
                          style={{ cursor: 'pointer' }}
                          onClick={() => onNavigate('chart', p.symbol)}
                          title="点击查看 K 线图"
                        >
                          <td>
                            <b>{p.symbol}</b>{' '}
                            <span className="badge badge-blue">{p.stage}</span>
                          </td>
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
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            );
          })()}
        </div>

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

      {backtest && (
        <div className="card">
          <h2>最近策略样本外滚动回测净值曲线 vs 基准 (SPY)</h2>
          <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap', marginBottom: 12, fontSize: 13 }}>
            <span>总收益：<b className={backtest.total_return >= 0 ? 'pos' : 'neg'}>{(backtest.total_return * 100).toFixed(2)}%</b></span>
            <span>基准收益：<b>{(backtest.benchmark_return * 100).toFixed(2)}%</b></span>
            <span>夏普比率：<b>{backtest.sharpe_ratio}</b></span>
            <span>最大回撤：<b className="neg">{(backtest.max_drawdown * 100).toFixed(2)}%</b></span>
            <span>交易胜率：<b>{(backtest.win_rate * 100).toFixed(1)}%</b> ({backtest.total_trades} 笔)</span>
          </div>
          <div style={{ width: '100%', height: 260 }}>
            <ResponsiveContainer>
              <AreaChart data={backtest.equity_curve}>
                <CartesianGrid strokeDasharray="3 3" stroke="#253047" />
                <XAxis dataKey="date" stroke="#93a4be" fontSize={11} minTickGap={30} />
                <YAxis stroke="#93a4be" fontSize={11} domain={['auto', 'auto']} />
                <Tooltip contentStyle={{ background: '#121827', border: '1px solid #253047' }} />
                <Area type="monotone" dataKey="strategy_equity" name="策略净值" stroke="#3b82f6" fill="rgba(59,130,246,0.18)" />
                <Area type="monotone" dataKey="benchmark_equity" name="SPY 基准" stroke="#93a4be" fill="transparent" />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}
    </div>
  );
};
