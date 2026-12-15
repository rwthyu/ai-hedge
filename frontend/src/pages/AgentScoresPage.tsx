import React, { useEffect, useState } from 'react';
import {
  ResponsiveContainer,
  RadarChart,
  PolarGrid,
  PolarAngleAxis,
  PolarRadiusAxis,
  Radar,
} from 'recharts';
import { Search, Play, Users, Sparkles } from 'lucide-react';
import { api, CouncilDecision } from '../services/api';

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

const DecisionCard: React.FC<{
  item: CouncilDecision;
  isFocused?: boolean;
  extraMeta?: { metadata?: any; technical?: any; liquidity?: any; pattern_win_rate_10d?: number };
  onOpenChart?: (symbol: string) => void;
}> = ({ item, isFocused, extraMeta, onOpenChart }) => {
  const radarData = item.verdicts.map((v) => ({
    agent: ROLE_LABELS[v.agent_name] || v.agent_name,
    score: v.score + 5, // shift [-5, 5] -> [0, 10]
    rawScore: v.score,
  }));

  return (
    <div
      className="card"
      style={isFocused ? { borderColor: '#10b981', boxShadow: '0 0 0 1px rgba(16,185,129,0.5)' } : undefined}
    >
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 10,
          marginBottom: 14,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <h2 style={{ margin: 0, fontSize: 18 }}>{item.symbol}</h2>
          {extraMeta?.metadata?.name && (
            <span style={{ fontSize: 13, color: '#cbd5e1' }}>{extraMeta.metadata.name}</span>
          )}
          {onOpenChart && (
            <button
              className="btn"
              style={{ padding: '4px 9px', fontSize: 12 }}
              onClick={() => onOpenChart(item.symbol)}
            >
              看 K 线
            </button>
          )}
          <span className={`badge ${item.asset_type === 'etf' ? 'badge-purple' : 'badge-blue'}`}>
            {item.asset_type.toUpperCase()}
          </span>
          <span
            className={`badge ${
              item.approved
                ? 'badge-green'
                : item.consensus_label === 'vetoed'
                  ? 'badge-red'
                  : 'badge-amber'
            }`}
          >
            {item.consensus_label}
          </span>
        </div>
        <div style={{ fontSize: 14 }}>
          确定性综合分：
          <b className={item.composite_score >= 1.5 ? 'pos' : 'warn'}>
            {item.composite_score.toFixed(2)}
          </b>{' '}
          / 5.0 {' · '}看多 {item.bullish_count} / 4
        </div>
      </div>

      {extraMeta && (
        <div
          style={{
            display: 'flex',
            gap: 16,
            flexWrap: 'wrap',
            fontSize: 12,
            color: 'var(--text-muted)',
            background: 'var(--bg-elevated)',
            padding: '8px 12px',
            borderRadius: 8,
            marginBottom: 12,
          }}
        >
          <span>最新收盘：<b>${extraMeta.technical?.close}</b></span>
          {extraMeta.metadata?.market_cap_usd && (
            <span>市值：<b>${(extraMeta.metadata.market_cap_usd / 1e9).toFixed(1)}B</b></span>
          )}
          {extraMeta.metadata?.forward_pe && (
            <span>Forward PE：<b>{Number(extraMeta.metadata.forward_pe).toFixed(1)}x</b></span>
          )}
          <span>20日相对SPY：<b>{((extraMeta.technical?.rs_vs_benchmark_20d || 0) * 100).toFixed(1)}%</b></span>
          <span>10日相似形态胜率：<b>{((extraMeta.pattern_win_rate_10d || 0) * 100).toFixed(1)}%</b></span>
          <span>
            流动性准入：
            <b className={extraMeta.liquidity?.passed ? 'pos' : 'neg'}>
              {extraMeta.liquidity?.passed ? '达标' : '未达标'}
            </b>
          </span>
        </div>
      )}

      {item.veto_reason && (
        <div
          className="toast"
          style={{ borderColor: 'var(--red)', background: 'rgba(239,68,68,0.14)', color: '#fca5a5' }}
        >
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
            <div
              key={v.agent_name}
              style={{ background: 'var(--bg-elevated)', padding: '10px 12px', borderRadius: 8 }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <b>{ROLE_LABELS[v.agent_name]}</b>
                <span>
                  <b className={v.score >= 1 ? 'pos' : v.score <= -1 ? 'neg' : 'warn'}>
                    {v.score > 0 ? `+${v.score}` : v.score}
                  </b>{' '}
                  ({v.stance}, 置信度 {v.confidence}%)
                  {v.fallback_used && (
                    <span className="badge badge-amber" style={{ marginLeft: 6 }}>
                      规则兜底
                    </span>
                  )}
                </span>
              </div>
              <div className="metric-label">{v.reasoning}</div>
              {(v.key_signals?.length > 0 || v.key_risks?.length > 0) && (
                <div style={{ marginTop: 6, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {v.key_signals?.slice(0, 2).map((s, i) => (
                    <span key={`sig-${i}`} className="badge badge-green" style={{ fontWeight: 400 }}>
                      + {s}
                    </span>
                  ))}
                  {v.key_risks?.slice(0, 2).map((r, i) => (
                    <span key={`rsk-${i}`} className="badge badge-red" style={{ fontWeight: 400 }}>
                      ! {r}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

export const AgentScoresPage: React.FC<Props> = ({ council, focusedSymbol, onOpenChart }) => {
  const [subTab, setSubTab] = useState<'scan' | 'manual'>('scan');

  // Manual single-stock evaluator state
  const [query, setQuery] = useState<string>('');
  const [suggestions, setSuggestions] = useState<
    { symbol: string; name: string; asset_type: 'stock' | 'etf'; sector: string }[]
  >([]);
  const [showDropdown, setShowDropdown] = useState<boolean>(false);
  const [evaluating, setEvaluating] = useState<boolean>(false);
  const [evalError, setEvalError] = useState<string | null>(null);
  const [manualResults, setManualResults] = useState<
    {
      decision: CouncilDecision;
      metadata: any;
      technical: any;
      liquidity: any;
      pattern_win_rate_10d: number;
    }[]
  >([]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      if (!showDropdown && !query) return;
      api
        .searchTickers(query)
        .then((res) => setSuggestions(res.results || []))
        .catch(() => {});
    }, 150);
    return () => window.clearTimeout(timer);
  }, [query, showDropdown]);

  const runManualEvaluate = async (rawSym?: string) => {
    const target = (rawSym ?? query).trim().toUpperCase();
    if (!target) return;
    setShowDropdown(false);
    setEvaluating(true);
    setEvalError(null);
    try {
      const res = await api.evaluateStockAgents(target);
      setManualResults((prev) => [
        res,
        ...prev.filter((x) => x.decision.symbol !== res.decision.symbol),
      ]);
      setQuery(target);
    } catch (e: any) {
      setEvalError(`评估 ${target} 失败：${e.message}`);
    } finally {
      setEvaluating(false);
    }
  };

  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>4 流派独立 Agent 投资委员会</h1>
          <div className="metric-label">
            借鉴 virattt/ai-hedge-fund 并发隔离编排 · 强制 JSON (-5 ~ +5 分) · 确定性加权汇总与风控一票否决
          </div>
        </div>

        {/* Sub-page Tab Switcher */}
        <div style={{ display: 'flex', gap: 8 }}>
          <button
            className={`btn ${subTab === 'scan' ? 'btn-primary' : ''}`}
            onClick={() => setSubTab('scan')}
          >
            <Users size={14} /> 今日扫描评审 ({council.length})
          </button>
          <button
            className={`btn ${subTab === 'manual' ? 'btn-primary' : ''}`}
            onClick={() => setSubTab('manual')}
          >
            <Sparkles size={14} /> 手动单股评估 ({manualResults.length})
          </button>
        </div>
      </div>

      {subTab === 'scan' && (
        <>
          {council.length === 0 ? (
            <div className="card">
              暂无今日扫描的 Agent 评审记录。请先在「总览」点击执行扫描，或切换到右上角
              <b>「手动单股评估」</b>输入任意美股代码立即评估。
            </div>
          ) : (
            council.map((item) => (
              <DecisionCard
                key={item.symbol}
                item={item}
                isFocused={Boolean(
                  focusedSymbol && item.symbol.toUpperCase() === focusedSymbol.toUpperCase(),
                )}
                onOpenChart={onOpenChart}
              />
            ))
          )}
        </>
      )}

      {subTab === 'manual' && (
        <div className="grid" style={{ gap: 16 }}>
          <div className="card">
            <h2>输入任意美股或 ETF 代码进行 4 流派即时独立评估</h2>
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
              <div style={{ position: 'relative', width: 320 }}>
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
                          runManualEvaluate(suggestions[0].symbol);
                        } else {
                          runManualEvaluate();
                        }
                      }
                    }}
                    placeholder="输入代码或公司名 (如 NVDA / TSLA / QQQ)"
                    style={{
                      border: 'none',
                      background: 'transparent',
                      color: 'var(--text)',
                      padding: '9px 8px',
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
                      maxHeight: 260,
                      overflowY: 'auto',
                      boxShadow: '0 12px 28px rgba(0,0,0,0.45)',
                    }}
                  >
                    {suggestions.map((item) => (
                      <div
                        key={item.symbol}
                        onMouseDown={() => runManualEvaluate(item.symbol)}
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
                        <span
                          className={`badge ${
                            item.asset_type === 'etf' ? 'badge-purple' : 'badge-blue'
                          }`}
                        >
                          {item.asset_type.toUpperCase()}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <button
                className="btn btn-primary"
                disabled={evaluating || !query.trim()}
                onClick={() => runManualEvaluate()}
              >
                <Play size={14} /> {evaluating ? '正在并发评估 4 流派...' : '立即 4 流派评估'}
              </button>

              {/* Quick sample buttons */}
              <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                <span className="metric-label" style={{ fontSize: 12 }}>快捷试测：</span>
                {['NVDA', 'AAPL', 'META', 'MSFT', 'QQQ'].map((s) => (
                  <button
                    key={s}
                    className="btn"
                    style={{ padding: '4px 9px', fontSize: 12 }}
                    disabled={evaluating}
                    onClick={() => runManualEvaluate(s)}
                  >
                    {s}
                  </button>
                ))}
              </div>
            </div>

            {evalError && (
              <div
                className="toast"
                style={{
                  marginTop: 12,
                  marginBottom: 0,
                  borderColor: 'var(--red)',
                  background: 'rgba(239,68,68,0.14)',
                  color: '#fca5a5',
                }}
              >
                {evalError}
              </div>
            )}
          </div>

          {manualResults.length === 0 ? (
            <div className="card metric-label">
              在上方输入任意美股或 ETF 代码并点击「立即 4 流派评估」，结果将按评估时间倒序排列，方便您横向对比多只股票。
            </div>
          ) : (
            manualResults.map((res) => (
              <DecisionCard
                key={res.decision.symbol}
                item={res.decision}
                extraMeta={res}
                onOpenChart={onOpenChart}
              />
            ))
          )}
        </div>
      )}
    </div>
  );
};
