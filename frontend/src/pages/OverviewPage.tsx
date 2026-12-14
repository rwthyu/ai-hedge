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
  backtest: any;
  loading: boolean;
  onScan: () => void;
  onBacktest: () => void;
  onToggleHalt: (halted: boolean) => void;
  onFlattenAll: () => void;
}

export const OverviewPage: React.FC<Props> = ({
  risk,
  latestRun,
  backtest,
  loading,
  onScan,
  onBacktest,
  onToggleHalt,
  onFlattenAll,
}) => {
  const summary = latestRun?.summary;
  const isHalted = risk?.circuit_breaker_level && risk.circuit_breaker_level !== 'normal';

  return (
    <div className="grid" style={{ gap: 20 }}>
      <div className="header-bar">
        <div>
          <h1>策略总览与风控指挥台</h1>
          <div className="metric-label">
            美股多周期波段（数天至数周）· 历史相似 K 线 + 4 流派并发 Agent + 小时以下择时
          </div>
        </div>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <button className="btn btn-primary" disabled={loading} onClick={onScan}>
            <Play size={14} /> 立即执行今日选股扫描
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
          <div className="metric-label">可用现金 ${(risk?.cash ?? 100000).toLocaleString()}</div>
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
            执行模式：{summary?.details?.execution_mode || 'semi_auto'}
          </div>
        </div>
      </div>

      <div className="card">
        <h2>当日信号漏斗 (Universe → 流动性 → 指标 → 相似 K 线 → 4 Agent → 小时级买点)</h2>
        {summary ? (
          <div className="grid grid-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))' }}>
            <div className="card" style={{ background: 'var(--bg-elevated)' }}>
              <div className="metric-label">1. 股票+ETF 池</div>
              <div className="metric-val">{summary.universe_total}</div>
            </div>
            <div className="card" style={{ background: 'var(--bg-elevated)' }}>
              <div className="metric-label">2. ≥$5B & 高流动性</div>
              <div className="metric-val">{summary.liquidity_passed}</div>
            </div>
            <div className="card" style={{ background: 'var(--bg-elevated)' }}>
              <div className="metric-label">3. 技术指标过滤</div>
              <div className="metric-val">{summary.indicator_passed}</div>
            </div>
            <div className="card" style={{ background: 'var(--bg-elevated)' }}>
              <div className="metric-label">4. 相似 K 线达标</div>
              <div className="metric-val">{summary.pattern_passed}</div>
            </div>
            <div className="card" style={{ background: 'var(--bg-elevated)' }}>
              <div className="metric-label">5. 4 Agent 批准</div>
              <div className="metric-val pos">{summary.council_approved}</div>
            </div>
            <div className="card" style={{ background: 'var(--bg-elevated)' }}>
              <div className="metric-label">6. 小时以下买点</div>
              <div className="metric-val pos">{summary.intraday_signals}</div>
            </div>
          </div>
        ) : (
          <div className="metric-label">尚未执行扫描，点击右上角「立即执行今日选股扫描」即可生成全链路漏斗。</div>
        )}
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
