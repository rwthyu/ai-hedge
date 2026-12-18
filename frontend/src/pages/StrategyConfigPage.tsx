import React, { useState } from 'react';
import { Save, Plus, Trash2, Play, TrendingUp } from 'lucide-react';
import { DynamicRuleDefinition, StrategyConfig } from '../services/api';

interface Props {
  config: StrategyConfig | null;
  plugins: any[];
  loading: boolean;
  onSave: (cfg: StrategyConfig) => Promise<void>;
  onScan: () => void;
  onBacktest: () => void;
}

export const StrategyConfigPage: React.FC<Props> = ({
  config,
  plugins,
  loading,
  onSave,
  onScan,
  onBacktest,
}) => {
  const [draft, setDraft] = useState<StrategyConfig | null>(config);
  const [newStock, setNewStock] = useState('');
  const [newEtf, setNewEtf] = useState('');
  const [newRuleName, setNewRuleName] = useState('');
  const [newRuleLeft, setNewRuleLeft] = useState('ma20');
  const [newRuleOp, setNewRuleOp] = useState<'>' | '<' | '>=' | '<=' | 'cross_above' | 'cross_below'>('cross_above');
  const [newRuleRight, setNewRuleRight] = useState('ma50');
  const [newRuleAction, setNewRuleAction] = useState<'extend_hold' | 'evaluate_pullback_probability' | 'exit_position'>('extend_hold');

  React.useEffect(() => {
    if (config) setDraft(config);
  }, [config]);

  if (!draft) return <div className="card">加载配置中...</div>;

  const weightSum =
    draft.agent_council.weights.trend_momentum +
    draft.agent_council.weights.value_fundamental +
    draft.agent_council.weights.event_catalyst +
    draft.agent_council.weights.risk_contrarian;

  const trackCfg = {
    enabled_tracks: draft.champion_tracks?.enabled_tracks ?? (['Base', 'B1', 'O1'] as ('Base' | 'B1' | 'O1')[]),
    enforce_macro_track_gating: draft.champion_tracks?.enforce_macro_track_gating ?? true,
    macro_macd_timeframe: draft.champion_tracks?.macro_macd_timeframe ?? ('monthly' as const),
    min_pattern_winrate_score: draft.champion_tracks?.min_pattern_winrate_score ?? 0,
  };

  const toggleTrack = (trk: 'Base' | 'B1' | 'O1') => {
    const cur = trackCfg.enabled_tracks;
    const next = cur.includes(trk) ? cur.filter((t) => t !== trk) : [...cur, trk];
    if (next.length === 0) return; // keep at least 1 track selected
    setDraft({
      ...draft,
      champion_tracks: { ...trackCfg, enabled_tracks: next },
    });
  };

  const setPresetTracks = (tracks: ('Base' | 'B1' | 'O1')[]) => {
    setDraft({
      ...draft,
      champion_tracks: { ...trackCfg, enabled_tracks: tracks },
    });
  };

  const addQuickCrossRule = (
    name: string,
    op: 'cross_above' | 'cross_below',
    action: 'extend_hold' | 'exit_position',
  ) => {
    const rule: DynamicRuleDefinition = {
      id: `ma20_${op}_ma50_${Date.now()}`,
      name,
      enabled: true,
      stage: 'position_management',
      conditions: [{ left: 'ma20', op, right: 'ma50' }],
      action,
    };
    setDraft({
      ...draft,
      dynamic_rules: {
        ...draft.dynamic_rules,
        rules: [...draft.dynamic_rules.rules, rule],
      },
    });
  };

  const addSymbol = (bucket: 'stocks' | 'etfs', raw: string) => {
    const sym = raw.trim().toUpperCase();
    if (!sym || draft.universe[bucket].includes(sym)) return;
    setDraft({
      ...draft,
      universe: { ...draft.universe, [bucket]: [...draft.universe[bucket], sym] },
    });
    if (bucket === 'stocks') setNewStock('');
    else setNewEtf('');
  };

  const removeSymbol = (bucket: 'stocks' | 'etfs', sym: string) => {
    setDraft({
      ...draft,
      universe: { ...draft.universe, [bucket]: draft.universe[bucket].filter((s) => s !== sym) },
    });
  };

  const addDynamicRule = () => {
    if (!newRuleName.trim()) return;
    const parsedRight = isNaN(Number(newRuleRight)) ? newRuleRight : Number(newRuleRight);
    const rule: DynamicRuleDefinition = {
      id: `custom_${Date.now()}`,
      name: newRuleName.trim(),
      enabled: true,
      stage: 'position_management',
      conditions: [{ left: newRuleLeft, op: newRuleOp, right: parsedRight }],
      action: newRuleAction,
    };
    setDraft({
      ...draft,
      dynamic_rules: {
        ...draft.dynamic_rules,
        rules: [...draft.dynamic_rules.rules, rule],
      },
    });
    setNewRuleName('');
  };

  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>选股条件与动态策略规则配置</h1>
          <div className="metric-label">修改后实时持久化至 strategy_config.yaml，并立即作用于回测与扫描</div>
        </div>
        <div style={{ display: 'flex', gap: 10 }}>
          <button className="btn btn-primary" disabled={loading} onClick={() => onSave(draft)}>
            <Save size={14} /> 保存配置
          </button>
          <button className="btn" disabled={loading} onClick={onBacktest}>
            <TrendingUp size={14} /> 回测当前配置
          </button>
          <button className="btn btn-success" disabled={loading} onClick={onScan}>
            <Play size={14} /> 按此配置扫描
          </button>
        </div>
      </div>

      {/* 1. Universe & Liquidity Filters */}
      <div className="card">
        <h2>1. 标的池与市值/流动性准入门槛</h2>
        <div className="grid grid-2" style={{ marginBottom: 14 }}>
          <div>
            <div className="metric-label" style={{ marginBottom: 6 }}>美股个股池 (自动校验市值 ≥ 门槛)</div>
            <div className="tag-list" style={{ marginBottom: 8 }}>
              {draft.universe.stocks.map((s) => (
                <span className="tag" key={s}>
                  {s} <button onClick={() => removeSymbol('stocks', s)}>×</button>
                </span>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 6 }}>
              <input
                placeholder="新增个股代码如 ORCL"
                value={newStock}
                onChange={(e) => setNewStock(e.target.value)}
                style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '6px 10px', borderRadius: 6 }}
              />
              <button className="btn" onClick={() => addSymbol('stocks', newStock)}>
                <Plus size={14} /> 添加个股
              </button>
            </div>
          </div>

          <div>
            <div className="metric-label" style={{ marginBottom: 6 }}>高流动性美股 ETF 池 (自动豁免市值与财报静默)</div>
            <div className="tag-list" style={{ marginBottom: 8 }}>
              {draft.universe.etfs.map((s) => (
                <span className="tag" key={s}>
                  {s} <button onClick={() => removeSymbol('etfs', s)}>×</button>
                </span>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 6 }}>
              <input
                placeholder="新增 ETF 如 QQQM"
                value={newEtf}
                onChange={(e) => setNewEtf(e.target.value)}
                style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', color: 'var(--text)', padding: '6px 10px', borderRadius: 6 }}
              />
              <button className="btn" onClick={() => addSymbol('etfs', newEtf)}>
                <Plus size={14} /> 添加 ETF
              </button>
            </div>
          </div>
        </div>

        <div className="form-grid">
          <div className="field">
            <label>个股最低市值 (亿美元)</label>
            <input
              type="number"
              value={draft.liquidity_filters.min_market_cap_usd / 1e9}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  liquidity_filters: {
                    ...draft.liquidity_filters,
                    min_market_cap_usd: Number(e.target.value) * 1e9,
                  },
                })
              }
            />
          </div>
          <div className="field">
            <label>20日日均成交额门槛 (百万美元)</label>
            <input
              type="number"
              value={draft.liquidity_filters.min_avg_dollar_volume_usd / 1e6}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  liquidity_filters: {
                    ...draft.liquidity_filters,
                    min_avg_dollar_volume_usd: Number(e.target.value) * 1e6,
                  },
                })
              }
            />
          </div>
          <div className="field">
            <label>20日日均成交量门槛 (万股)</label>
            <input
              type="number"
              value={draft.liquidity_filters.min_avg_daily_volume / 1e4}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  liquidity_filters: {
                    ...draft.liquidity_filters,
                    min_avg_daily_volume: Number(e.target.value) * 1e4,
                  },
                })
              }
            />
          </div>
          <div className="field">
            <label>纳入高流动性 ETF 池</label>
            <select
              value={String(draft.liquidity_filters.include_etfs)}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  liquidity_filters: {
                    ...draft.liquidity_filters,
                    include_etfs: e.target.value === 'true',
                  },
                })
              }
            >
              <option value="true">开启 (推荐)</option>
              <option value="false">仅个股</option>
            </select>
          </div>
        </div>
      </div>

      {/* Three-Track Champion Entry Selector (Single / Multi-Select on top of L0-L2) */}
      <div className="card" style={{ borderColor: 'rgba(16,185,129,0.4)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 10 }}>
          <div>
            <h2 style={{ margin: '0 0 4px' }}>三轨冠军买点组合开关（在 L0–L2 基础上自由单选 / 组合过滤）</h2>
            <div className="metric-label">
              可单独勾选 Base、B1 或 O1 过滤特定买点组合；点击「保存配置」后立即作用于候选股三轨全扫
            </div>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button className="btn" style={{ padding: '4px 9px', fontSize: 11.5 }} onClick={() => setPresetTracks(['Base'])}>
              仅 Base
            </button>
            <button className="btn" style={{ padding: '4px 9px', fontSize: 11.5 }} onClick={() => setPresetTracks(['B1'])}>
              仅 B1
            </button>
            <button className="btn" style={{ padding: '4px 9px', fontSize: 11.5 }} onClick={() => setPresetTracks(['O1'])}>
              仅 O1
            </button>
            <button className="btn" style={{ padding: '4px 9px', fontSize: 11.5 }} onClick={() => setPresetTracks(['B1', 'O1'])}>
              B1 + O1
            </button>
            <button className="btn btn-success" style={{ padding: '4px 9px', fontSize: 11.5 }} onClick={() => setPresetTracks(['Base', 'B1', 'O1'])}>
              三轨全开
            </button>
          </div>
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, alignItems: 'center', marginBottom: 10 }}>
          {(
            [
              { id: 'Base', label: 'Base 轨 · MA20/50 金叉 & 过热回踩' },
              { id: 'B1', label: 'B1 轨 · 布林收口放量突破 20 日新高' },
              { id: 'O1', label: 'O1 轨 · OBOS 上穿 20 超卖反弹黄金坑' },
            ] as const
          ).map((item) => {
            const active = trackCfg.enabled_tracks.includes(item.id);
            return (
              <label
                key={item.id}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 6,
                  padding: '6px 10px',
                  borderRadius: 8,
                  cursor: 'pointer',
                  fontSize: 12.5,
                  background: active ? 'rgba(16,185,129,0.16)' : 'var(--bg-elevated)',
                  border: `1px solid ${active ? '#10b981' : 'var(--border)'}`,
                }}
              >
                <input type="checkbox" checked={active} onChange={() => toggleTrack(item.id)} />
                <b>{item.id}</b>
                <span className="metric-label" style={{ fontSize: 11.5 }}>{item.label.split(' · ')[1]}</span>
              </label>
            );
          })}
        </div>

        <div className="form-grid" style={{ marginTop: 10 }}>
          <div className="field">
            <label>宏观 3 档门禁联动（Bull 全开 / Neutral 仅 B1+O1 / Bear 仅 O1）</label>
            <select
              value={String(trackCfg.enforce_macro_track_gating)}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  champion_tracks: { ...trackCfg, enforce_macro_track_gating: e.target.value === 'true' },
                })
              }
            >
              <option value="true">开启（推荐：自动屏蔽熊市/震荡负期望轨道）</option>
              <option value="false">关闭（严格按上方单选/多选组合在 L0–L2 基础上过滤）</option>
            </select>
          </div>

          <div className="field">
            <label>大周期 MACD 趋势过滤器</label>
            <select
              value={trackCfg.macro_macd_timeframe}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  champion_tracks: {
                    ...trackCfg,
                    macro_macd_timeframe: e.target.value as 'monthly' | 'weekly',
                  },
                })
              }
            >
              <option value="monthly">月线 MACD（高胜率稳健 · 15年胜率 41.9%）</option>
              <option value="weekly">周线 MACD（更早启动/更低回撤 · 15年PF 2.42）</option>
            </select>
          </div>

          <div className="field">
            <label>相似 K 线胜率评分最低门槛 (0–100，配合周线过滤震荡假信号)</label>
            <select
              value={String(trackCfg.min_pattern_winrate_score)}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  champion_tracks: {
                    ...trackCfg,
                    min_pattern_winrate_score: Number(e.target.value),
                  },
                })
              }
            >
              <option value="0">0 分（仅打分排序与仓位缩放，不拦截）</option>
              <option value="45">45 分（B级及以上 · 推荐搭配周线MACD）</option>
              <option value="60">60 分（A级及以上 · 严选高胜率）</option>
              <option value="75">75 分（仅 S级极高胜率）</option>
            </select>
          </div>
        </div>
      </div>

      {/* 2. Pattern Matching & Indicators */}
      <div className="card">
        <h2>2. 历史相似 K 线与技术指标门槛</h2>
        <div className="form-grid">
          <div className="field">
            <label>相似形态窗口 W (交易日)</label>
            <input
              type="number"
              value={draft.pattern_matching.window_days}
              onChange={(e) =>
                setDraft({ ...draft, pattern_matching: { ...draft.pattern_matching, window_days: Number(e.target.value) } })
              }
            />
          </div>
          <div className="field">
            <label>Top-K 相似片段数</label>
            <input
              type="number"
              value={draft.pattern_matching.top_k}
              onChange={(e) =>
                setDraft({ ...draft, pattern_matching: { ...draft.pattern_matching, top_k: Number(e.target.value) } })
              }
            />
          </div>
          <div className="field">
            <label>最低历史胜率 (0~1)</label>
            <input
              type="number"
              step="0.05"
              value={draft.pattern_matching.min_win_rate}
              onChange={(e) =>
                setDraft({ ...draft, pattern_matching: { ...draft.pattern_matching, min_win_rate: Number(e.target.value) } })
              }
            />
          </div>
          <div className="field">
            <label>最低期望收益 (如 0.015 = +1.5%)</label>
            <input
              type="number"
              step="0.005"
              value={draft.pattern_matching.min_expected_return}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  pattern_matching: { ...draft.pattern_matching, min_expected_return: Number(e.target.value) },
                })
              }
            />
          </div>
          <div className="field">
            <label>跨股票池检索相似 K 线</label>
            <select
              value={String(draft.pattern_matching.cross_symbol_search)}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  pattern_matching: { ...draft.pattern_matching, cross_symbol_search: e.target.value === 'true' },
                })
              }
            >
              <option value="false">同标的自身历史 (默认)</option>
              <option value="true">跨整个股票池检索</option>
            </select>
          </div>
          <div className="field">
            <label>要求收盘在 EMA50 上方</label>
            <select
              value={String(draft.indicator_filters.require_above_ema50)}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  indicator_filters: { ...draft.indicator_filters, require_above_ema50: e.target.value === 'true' },
                })
              }
            >
              <option value="true">是 (多头过滤)</option>
              <option value="false">否</option>
            </select>
          </div>
          <div className="field">
            <label>RSI 下限 / 上限</label>
            <div style={{ display: 'flex', gap: 6 }}>
              <input
                type="number"
                value={draft.indicator_filters.rsi_min}
                onChange={(e) =>
                  setDraft({ ...draft, indicator_filters: { ...draft.indicator_filters, rsi_min: Number(e.target.value) } })
                }
              />
              <input
                type="number"
                value={draft.indicator_filters.rsi_max}
                onChange={(e) =>
                  setDraft({ ...draft, indicator_filters: { ...draft.indicator_filters, rsi_max: Number(e.target.value) } })
                }
              />
            </div>
          </div>
          <div className="field">
            <label>最小 ADX 趋势强度</label>
            <input
              type="number"
              value={draft.indicator_filters.min_adx}
              onChange={(e) =>
                setDraft({ ...draft, indicator_filters: { ...draft.indicator_filters, min_adx: Number(e.target.value) } })
              }
            />
          </div>
        </div>
      </div>

      {/* 3. 4-Agent Weights & Intraday / Stop-Loss Config */}
      <div className="grid grid-2">
        <div className="card">
          <h2>3. 4 流派独立 Agent 权重（当前和：{weightSum.toFixed(2)}）</h2>
          <div className="form-grid">
            <div className="field">
              <label>趋势动量权重</label>
              <input
                type="number"
                step="0.05"
                value={draft.agent_council.weights.trend_momentum}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    agent_council: {
                      ...draft.agent_council,
                      weights: { ...draft.agent_council.weights, trend_momentum: Number(e.target.value) },
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>价值基本面 / ETF 权重</label>
              <input
                type="number"
                step="0.05"
                value={draft.agent_council.weights.value_fundamental}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    agent_council: {
                      ...draft.agent_council,
                      weights: { ...draft.agent_council.weights, value_fundamental: Number(e.target.value) },
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>事件催化权重</label>
              <input
                type="number"
                step="0.05"
                value={draft.agent_council.weights.event_catalyst}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    agent_council: {
                      ...draft.agent_council,
                      weights: { ...draft.agent_council.weights, event_catalyst: Number(e.target.value) },
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>风控逆向权重</label>
              <input
                type="number"
                step="0.05"
                value={draft.agent_council.weights.risk_contrarian}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    agent_council: {
                      ...draft.agent_council,
                      weights: { ...draft.agent_council.weights, risk_contrarian: Number(e.target.value) },
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>综合分入围门槛 (-5 ~ +5)</label>
              <input
                type="number"
                step="0.1"
                value={draft.agent_council.min_composite_score}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    agent_council: { ...draft.agent_council, min_composite_score: Number(e.target.value) },
                  })
                }
              />
            </div>
            <div className="field">
              <label>财报前静默禁开仓天数</label>
              <input
                type="number"
                value={draft.agent_council.earnings_blackout_days}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    agent_council: { ...draft.agent_council, earnings_blackout_days: Number(e.target.value) },
                  })
                }
              />
            </div>
          </div>
        </div>

        <div className="card">
          <h2>4. 小时以下入场周期与 3 阶段止盈止损</h2>
          <div className="form-grid">
            <div className="field">
              <label>入场 K 线周期</label>
              <select
                value={draft.intraday_timing.timeframe}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    intraday_timing: { ...draft.intraday_timing, timeframe: e.target.value as '15m' | '30m' | '1H' },
                  })
                }
              >
                <option value="15m">15 分钟 (推荐)</option>
                <option value="30m">30 分钟</option>
                <option value="1H">1 小时</option>
              </select>
            </div>
            <div className="field">
              <label>执行模式</label>
              <select
                value={draft.risk_execution.execution_mode}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    risk_execution: { ...draft.risk_execution, execution_mode: e.target.value as 'semi_auto' | 'auto' },
                  })
                }
              >
                <option value="semi_auto">Semi-Auto (Web 人工审批下单)</option>
                <option value="auto">Auto (自动模拟盘下单)</option>
              </select>
            </div>
            <div className="field">
              <label>保本触发 (+R) / 分批止盈 (+R)</label>
              <div style={{ display: 'flex', gap: 6 }}>
                <input
                  type="number"
                  step="0.5"
                  value={draft.intraday_timing.breakeven_trigger_r}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      intraday_timing: { ...draft.intraday_timing, breakeven_trigger_r: Number(e.target.value) },
                    })
                  }
                />
                <input
                  type="number"
                  step="0.5"
                  value={draft.intraday_timing.scale_out_trigger_r}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      intraday_timing: { ...draft.intraday_timing, scale_out_trigger_r: Number(e.target.value) },
                    })
                  }
                />
              </div>
            </div>
            <div className="field">
              <label>吊灯追踪止损 (×ATR)</label>
              <input
                type="number"
                step="0.1"
                value={draft.intraday_timing.trailing_stop_atr_mult}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    intraday_timing: { ...draft.intraday_timing, trailing_stop_atr_mult: Number(e.target.value) },
                  })
                }
              />
            </div>
            <div className="field">
              <label>单笔最大风险占净值 (%，默认 1%)</label>
              <input
                type="number"
                step="0.2"
                min="0.1"
                max="5"
                value={Number((draft.risk_execution.risk_per_trade_pct * 100).toFixed(2))}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    risk_execution: {
                      ...draft.risk_execution,
                      risk_per_trade_pct: Math.max(0.001, Math.min(0.05, Number(e.target.value) / 100)),
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>单股最大仓位上限 (%，默认 15%)</label>
              <input
                type="number"
                step="1"
                min="2"
                max="50"
                value={Number((draft.risk_execution.max_position_pct * 100).toFixed(1))}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    risk_execution: {
                      ...draft.risk_execution,
                      max_position_pct: Math.max(0.02, Math.min(0.5, Number(e.target.value) / 100)),
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>最大同时持仓只数 (默认 6 只)</label>
              <input
                type="number"
                min="1"
                max="30"
                value={draft.risk_execution.max_open_positions}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    risk_execution: {
                      ...draft.risk_execution,
                      max_open_positions: Math.max(1, Math.min(30, Number(e.target.value))),
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>总仓位上限 (%，默认 70%，强留 30% 现金滚动)</label>
              <input
                type="number"
                step="5"
                min="10"
                max="100"
                value={Number(((draft.risk_execution.max_total_exposure_pct ?? 0.7) * 100).toFixed(0))}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    risk_execution: {
                      ...draft.risk_execution,
                      max_total_exposure_pct: Math.max(0.1, Math.min(1.0, Number(e.target.value) / 100)),
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>特殊情况：手动允许突破 70% 总仓位</label>
              <select
                value={String(Boolean(draft.risk_execution.allow_exceed_exposure_override))}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    risk_execution: {
                      ...draft.risk_execution,
                      allow_exceed_exposure_override: e.target.value === 'true',
                    },
                  })
                }
                style={
                  draft.risk_execution.allow_exceed_exposure_override
                    ? { borderColor: '#f59e0b', color: '#fcd34d' }
                    : undefined
                }
              >
                <option value="false">关闭（严格保留 30% 滚动现金，推荐）</option>
                <option value="true">开启（特殊行情手动突破总仓位上限）</option>
              </select>
            </div>
          </div>
        </div>
      </div>

      {/* 5. Dynamic Rule Builder & Python Plugins */}
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
          <h2 style={{ margin: 0 }}>5. 动态策略规则搭积木 (支持 MA20/MA50/MA200 上穿与下穿)</h2>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button
              className="btn"
              style={{ padding: '4px 10px', fontSize: 11.5 }}
              onClick={() => addQuickCrossRule('MA20 上穿 MA50 金叉继续持有', 'cross_above', 'extend_hold')}
            >
              + MA20 上穿 MA50 (延长持股)
            </button>
            <button
              className="btn"
              style={{ padding: '4px 10px', fontSize: 11.5 }}
              onClick={() => addQuickCrossRule('MA20 下穿 MA50 死叉离场', 'cross_below', 'exit_position')}
            >
              + MA20 下穿 MA50 (触发离场)
            </button>
          </div>
        </div>
        <div className="table-wrap" style={{ marginBottom: 14 }}>
          <table>
            <thead>
              <tr>
                <th>启用</th>
                <th>规则名称</th>
                <th>条件表达式</th>
                <th>触发动作</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {draft.dynamic_rules.rules.map((r, idx) => (
                <tr key={r.id}>
                  <td>
                    <input
                      type="checkbox"
                      checked={r.enabled}
                      onChange={(e) => {
                        const next = [...draft.dynamic_rules.rules];
                        next[idx] = { ...r, enabled: e.target.checked };
                        setDraft({ ...draft, dynamic_rules: { ...draft.dynamic_rules, rules: next } });
                      }}
                    />
                  </td>
                  <td>{r.name}</td>
                  <td>
                    {r.conditions.map((c, i) => (
                      <span key={i} className="badge badge-blue" style={{ marginRight: 6 }}>
                        {c.left} {c.op} {Array.isArray(c.right) ? `[${c.right.join(', ')}]` : String(c.right)}
                      </span>
                    ))}
                  </td>
                  <td>
                    <span className="badge badge-purple">{r.action}</span>
                  </td>
                  <td>
                    <button
                      className="btn btn-danger"
                      style={{ padding: '4px 8px' }}
                      onClick={() =>
                        setDraft({
                          ...draft,
                          dynamic_rules: {
                            ...draft.dynamic_rules,
                            rules: draft.dynamic_rules.rules.filter((x) => x.id !== r.id),
                          },
                        })
                      }
                    >
                      <Trash2 size={12} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="form-grid" style={{ alignItems: 'end', marginBottom: 16 }}>
          <div className="field">
            <label>新增规则名称</label>
            <input placeholder="例如：突破 EMA200 延长持股" value={newRuleName} onChange={(e) => setNewRuleName(e.target.value)} />
          </div>
          <div className="field">
            <label>指标原语</label>
            <select value={newRuleLeft} onChange={(e) => setNewRuleLeft(e.target.value)}>
              <option value="ma20">ma20</option>
              <option value="ma50">ma50</option>
              <option value="ma200">ma200</option>
              <option value="ma60">ma60</option>
              <option value="close">close</option>
              <option value="ema20">ema20</option>
              <option value="ema50">ema50</option>
              <option value="ema200">ema200</option>
              <option value="rsi14">rsi14</option>
              <option value="adx14">adx14</option>
              <option value="dist_to_ma20_pct">dist_to_ma20_pct</option>
            </select>
          </div>
          <div className="field">
            <label>运算符</label>
            <select value={newRuleOp} onChange={(e) => setNewRuleOp(e.target.value as any)}>
              <option value="cross_above">上穿 (cross_above)</option>
              <option value="cross_below">下穿 (cross_below)</option>
              <option value=">">&gt;</option>
              <option value=">=">&gt;=</option>
              <option value="<">&lt;</option>
              <option value="<=">&lt;=</option>
            </select>
          </div>
          <div className="field">
            <label>右侧指标或数值</label>
            <input
              list="rule-right-opts"
              value={newRuleRight}
              onChange={(e) => setNewRuleRight(e.target.value)}
            />
            <datalist id="rule-right-opts">
              <option value="ma50" />
              <option value="ma200" />
              <option value="ma20" />
              <option value="ma60" />
              <option value="ema50" />
              <option value="ema200" />
            </datalist>
          </div>
          <div className="field">
            <label>动作</label>
            <select value={newRuleAction} onChange={(e) => setNewRuleAction(e.target.value as any)}>
              <option value="extend_hold">extend_hold (豁免时间止损)</option>
              <option value="exit_position">exit_position (触发离场/平仓)</option>
              <option value="evaluate_pullback_probability">evaluate_pullback_probability (回踩概率评估)</option>
            </select>
          </div>
          <button className="btn btn-primary" onClick={addDynamicRule}>
            <Plus size={14} /> 添加规则
          </button>
        </div>

        <div className="metric-label">
          已热加载 Python 策略插件 (backend/app/strategies/)：
          {plugins.length === 0
            ? ' 暂无'
            : plugins.map((p) => ` [${p.name} (${p.plugin_id})]`).join(' ')}
        </div>
      </div>
    </div>
  );
};
