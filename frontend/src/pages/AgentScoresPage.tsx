import React from 'react';
import {
  ResponsiveContainer,
  RadarChart,
  PolarGrid,
  PolarAngleAxis,
  PolarRadiusAxis,
  Radar,
} from 'recharts';
import { CouncilDecision } from '../services/api';

interface Props {
  council: CouncilDecision[];
  focusedSymbol?: string;
  onOpenChart?: (symbol: string) => void;
}

const ROLE_LABELS: Record<string, string> = {
  trend_momentum: '趋势动量派',
  value_fundamental: '价值基本面/ETF派',
  event_catalyst: '事件催化派',
  risk_contrarian: '首席风控逆向派',
};

export const AgentScoresPage: React.FC<Props> = ({ council, focusedSymbol, onOpenChart }) => {
  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>4 流派独立 Agent 投资委员会</h1>
          <div className="metric-label">
            借鉴 virattt/ai-hedge-fund 并发隔离编排 · 强制 JSON (-5 ~ +5 分) · 确定性加权汇总与风控一票否决
          </div>
        </div>
      </div>

      {council.length === 0 ? (
        <div className="card">暂无 Agent 评审记录，请先在「总览」或「选股配置」页面点击执行扫描。</div>
      ) : (
        council.map((item) => {
          const radarData = item.verdicts.map((v) => ({
            agent: ROLE_LABELS[v.agent_name] || v.agent_name,
            score: v.score + 5, // shift [-5, 5] -> [0, 10] for clean radar display
            rawScore: v.score,
          }));
          const isFocused = focusedSymbol && item.symbol.toUpperCase() === focusedSymbol.toUpperCase();
          return (
            <div
              className="card"
              key={item.symbol}
              style={isFocused ? { borderColor: '#10b981', boxShadow: '0 0 0 1px rgba(16,185,129,0.5)' } : undefined}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 14 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <h2 style={{ margin: 0, fontSize: 18 }}>{item.symbol}</h2>
                  {onOpenChart && (
                    <button className="btn" style={{ padding: '4px 9px', fontSize: 12 }} onClick={() => onOpenChart(item.symbol)}>
                      看 K 线
                    </button>
                  )}
                  <span className={`badge ${item.asset_type === 'etf' ? 'badge-purple' : 'badge-blue'}`}>
                    {item.asset_type.toUpperCase()}
                  </span>
                  <span
                    className={`badge ${
                      item.approved ? 'badge-green' : item.consensus_label === 'vetoed' ? 'badge-red' : 'badge-amber'
                    }`}
                  >
                    {item.consensus_label}
                  </span>
                </div>
                <div style={{ fontSize: 14 }}>
                  确定性综合分：<b className={item.composite_score >= 1.5 ? 'pos' : 'warn'}>{item.composite_score.toFixed(2)}</b> / 5.0
                  {' · '}看多 {item.bullish_count} / 4
                </div>
              </div>

              {item.veto_reason && (
                <div className="toast" style={{ borderColor: 'var(--red)', background: 'rgba(239,68,68,0.14)', color: '#fca5a5' }}>
                  风控一票否决：{item.veto_reason}
                </div>
              )}

              <div className="grid grid-2" style={{ alignItems: 'center' }}>
                <div style={{ width: '100%', height: 220 }}>
                  <ResponsiveContainer>
                    <RadarChart data={radarData}>
                      <PolarGrid stroke="#253047" />
                      <PolarAngleAxis dataKey="agent" stroke="#93a4be" fontSize={11} />
                      <PolarRadiusAxis domain={[0, 10]} tick={false} axisLine={false} />
                      <Radar dataKey="score" stroke="#3b82f6" fill="#3b82f6" fillOpacity={0.35} />
                    </RadarChart>
                  </ResponsiveContainer>
                </div>

                <div className="grid" style={{ gap: 10 }}>
                  {item.verdicts.map((v) => (
                    <div key={v.agent_name} style={{ background: 'var(--bg-elevated)', padding: '10px 12px', borderRadius: 8 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                        <b>{ROLE_LABELS[v.agent_name]}</b>
                        <span>
                          <b className={v.score >= 1 ? 'pos' : v.score <= -1 ? 'neg' : 'warn'}>
                            {v.score > 0 ? `+${v.score}` : v.score}
                          </b>{' '}
                          ({v.stance}, 置信度 {v.confidence}%)
                          {v.fallback_used && <span className="badge badge-amber" style={{ marginLeft: 6 }}>规则兜底</span>}
                        </span>
                      </div>
                      <div className="metric-label">{v.reasoning}</div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          );
        })
      )}
    </div>
  );
};
