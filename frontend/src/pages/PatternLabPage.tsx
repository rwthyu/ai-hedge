import React, { useState, useEffect } from 'react';
import {
  ResponsiveContainer,
  LineChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
  Legend,
} from 'recharts';
import { api, StrategyConfig } from '../services/api';

interface Props {
  config: StrategyConfig | null;
  latestRun: any;
  backtest: any;
  focusedSymbol?: string;
  onOpenChart?: (symbol: string) => void;
}

export const PatternLabPage: React.FC<Props> = ({ config, latestRun, backtest, focusedSymbol, onOpenChart }) => {
  const baseSymbols = [
    ...(config?.universe.stocks || ['AAPL', 'MSFT', 'NVDA']),
    ...(config?.universe.etfs || ['SPY', 'QQQ']),
  ];
  const [symbol, setSymbol] = useState(focusedSymbol || baseSymbols[0] || 'AAPL');
  const allSymbols = Array.from(
    new Set([
      ...(focusedSymbol ? [focusedSymbol] : []),
      ...(symbol ? [symbol] : []),
      ...baseSymbols,
    ]),
  );
  const [pattern, setPattern] = useState<any>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (focusedSymbol) setSymbol(focusedSymbol);
  }, [focusedSymbol]);

  const loadPattern = async (sym: string) => {
    setLoading(true);
    try {
      const fromRun = latestRun?.patterns?.[sym];
      if (fromRun?.winrate_guidance) {
        setPattern(fromRun);
      } else {
        const res = await api.getSimilarity(sym);
        setPattern(res);
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadPattern(symbol);
  }, [symbol, latestRun]);

  // Merge current normalized pattern + Top 4 historical matches into chart points
  const chartData = React.useMemo(() => {
    if (!pattern) return [];
    const cur: number[] = pattern.current_normalized || [];
    const topMatches = (pattern.matches || []).slice(0, 4);
    return cur.map((val: number, idx: number) => {
      const pt: Record<string, any> = { day: `D-${cur.length - 1 - idx}`, current: val };
      topMatches.forEach((m: any, mIdx: number) => {
        pt[`match_${mIdx + 1}`] = m.normalized_pattern?.[idx];
      });
      return pt;
    });
  }, [pattern]);

  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>历史相似 K 线形态实验室</h1>
          <div className="metric-label">严格无未来函数切分 · Z-Score 标准化 + 带限 DTW 精排 + 未来 5/10/15 日统计</div>
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
          <select
            value={symbol}
            onChange={(e) => setSymbol(e.target.value)}
            style={{ background: 'var(--bg-card)', border: '1px solid var(--border)', color: 'var(--text)', padding: '8px 12px', borderRadius: 8 }}
          >
            {allSymbols.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
          <button className="btn btn-primary" disabled={loading} onClick={() => loadPattern(symbol)}>
            刷新形态匹配
          </button>
          {onOpenChart && (
            <button className="btn" onClick={() => onOpenChart(symbol)}>
              看 K 线图
            </button>
          )}
        </div>
      </div>

      {pattern && (
        <>
          {pattern.winrate_guidance && (() => {
            const g = pattern.winrate_guidance;
            const bd = g.breakdown || {};
            const gradeBadge =
              g.grade === 'S'
                ? 'badge-green'
                : g.grade === 'A'
                  ? 'badge-blue'
                  : g.grade === 'B'
                    ? 'badge-amber'
                    : 'badge-red';
            return (
              <div className="card" style={{ borderColor: g.grade === 'S' || g.grade === 'A' ? 'rgba(16,185,129,0.35)' : undefined }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                  <div>
                    <div className="metric-label">相似形态综合胜率评分与仓位建议 ({pattern.symbol})</div>
                    <div style={{ display: 'flex', alignItems: 'baseline', gap: 12, marginTop: 4 }}>
                      <span className={`metric-val ${g.score >= 60 ? 'pos' : g.score >= 45 ? 'warn' : 'neg'}`}>
                        {g.score} / 100
                      </span>
                      <span className={`badge ${gradeBadge}`}>{g.grade} 级</span>
                      <span className="badge badge-blue">建议仓位：{g.position_label}</span>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 12 }}>
                    <div>加权胜率: <b>{(g.weighted_win_rate * 100).toFixed(1)}%</b></div>
                    <div>平均相似度: <b>{(g.avg_similarity * 100).toFixed(1)}%</b></div>
                    <div>匹配样本: <b>{g.sample_count} 组</b></div>
                  </div>
                </div>
                <div className="metric-label" style={{ marginTop: 8 }}>{g.winrate_hint}</div>
                <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', marginTop: 8, fontSize: 12, color: 'var(--text-muted)' }}>
                  <span>多周期胜率: <b>{bd.winrate_score ?? 0}/40</b></span>
                  <span>期望收益与盈亏比: <b>{bd.return_score ?? 0}/25</b></span>
                  <span>10日回撤控制: <b>{bd.drawdown_score ?? 0}/20</b></span>
                  <span>样本与相似度置信: <b>{bd.confidence_score ?? 0}/15</b></span>
                </div>
              </div>
            );
          })()}
          <div className="grid grid-4">
            {[5, 10, 15].map((h) => {
              const st = pattern.horizon_stats?.[h];
              if (!st) return null;
              return (
                <div className="card" key={h}>
                  <div className="metric-label">未来 {h} 交易日同型统计 (N={st.sample_count})</div>
                  <div className={`metric-val ${st.win_rate >= 0.55 ? 'pos' : 'warn'}`}>
                    胜率 {(st.win_rate * 100).toFixed(1)}%
                  </div>
                  <div className="metric-label">
                    期望收益 {(st.expected_return * 100).toFixed(2)}% · 平均最大回撤 {(st.avg_max_drawdown * 100).toFixed(2)}%
                  </div>
                </div>
              );
            })}
            <div className="card">
              <div className="metric-label">筛选结论 ({pattern.symbol})</div>
              <div style={{ marginTop: 8 }}>
                <span className={`badge ${pattern.passed ? 'badge-green' : 'badge-amber'}`}>
                  {pattern.passed ? '通过相似形态门槛' : '未达门槛'}
                </span>
              </div>
              <div className="metric-label" style={{ marginTop: 8 }}>
                {pattern.reasons?.length ? pattern.reasons.join('；') : '历史胜率、期望收益与回撤均达标'}
              </div>
            </div>
          </div>

          <div className="card">
            <h2>近 {pattern.window_days} 日标准化形态叠加对比 (当前走势 vs Top-4 历史相似片段)</h2>
            <div style={{ width: '100%', height: 300 }}>
              <ResponsiveContainer>
                <LineChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#253047" />
                  <XAxis dataKey="day" stroke="#93a4be" fontSize={11} />
                  <YAxis stroke="#93a4be" fontSize={11} />
                  <Tooltip contentStyle={{ background: '#121827', border: '1px solid #253047' }} />
                  <Legend />
                  <Line type="monotone" dataKey="current" name={`${pattern.symbol} 当前`} stroke="#3b82f6" strokeWidth={3} dot={false} />
                  <Line type="monotone" dataKey="match_1" name="历史 Top-1" stroke="#10b981" strokeDasharray="4 4" dot={false} />
                  <Line type="monotone" dataKey="match_2" name="历史 Top-2" stroke="#f59e0b" strokeDasharray="4 4" dot={false} />
                  <Line type="monotone" dataKey="match_3" name="历史 Top-3" stroke="#8b5cf6" strokeDasharray="4 4" dot={false} />
                  <Line type="monotone" dataKey="match_4" name="历史 Top-4" stroke="#64748b" strokeDasharray="4 4" dot={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="card">
            <h2>Top 历史相似片段明细</h2>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>来源标的</th>
                    <th>历史区间</th>
                    <th>相似度</th>
                    <th>未来 5 日</th>
                    <th>未来 10 日</th>
                    <th>未来 15 日</th>
                    <th>10日最大回撤</th>
                  </tr>
                </thead>
                <tbody>
                  {(pattern.matches || []).slice(0, 10).map((m: any, i: number) => (
                    <tr key={i}>
                      <td><b>{m.source_symbol}</b></td>
                      <td>{m.start_date} ~ {m.end_date}</td>
                      <td>{(m.similarity_score * 100).toFixed(1)}%</td>
                      <td className={m.forward_returns?.[5] >= 0 ? 'pos' : 'neg'}>{(m.forward_returns?.[5] * 100).toFixed(2)}%</td>
                      <td className={m.forward_returns?.[10] >= 0 ? 'pos' : 'neg'}>{(m.forward_returns?.[10] * 100).toFixed(2)}%</td>
                      <td className={m.forward_returns?.[15] >= 0 ? 'pos' : 'neg'}>{(m.forward_returns?.[15] * 100).toFixed(2)}%</td>
                      <td className="neg">{(m.max_drawdowns?.[10] * 100).toFixed(2)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}

      {backtest && (
        <div className="card">
          <h2>最近样本外策略回测成交明细（前 15 笔）</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>标的</th>
                  <th>入场日</th>
                  <th>出场日</th>
                  <th>持有天数</th>
                  <th>净收益</th>
                  <th>R 倍数</th>
                  <th>退出原因</th>
                </tr>
              </thead>
              <tbody>
                {(backtest.trades || []).slice(0, 15).map((t: any, i: number) => (
                  <tr key={i}>
                    <td><b>{t.symbol}</b></td>
                    <td>{t.entry_date}</td>
                    <td>{t.exit_date}</td>
                    <td>{t.hold_days} 天</td>
                    <td className={t.return_pct >= 0 ? 'pos' : 'neg'}>{(t.return_pct * 100).toFixed(2)}%</td>
                    <td className={t.r_multiple >= 0 ? 'pos' : 'neg'}>{t.r_multiple}R</td>
                    <td><span className="badge badge-blue">{t.exit_reason}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
};
