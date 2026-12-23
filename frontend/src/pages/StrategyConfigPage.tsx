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
  onOpenCandidates?: () => void;
}

export const StrategyConfigPage: React.FC<Props> = ({
  config,
  plugins,
  loading,
  onSave,
  onScan,
  onBacktest,
  onOpenCandidates,
}) => {
  const [draft, setDraft] = useState<StrategyConfig | null>(config);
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
          <h1>风控门禁与动态持仓规则</h1>
          <div className="metric-label">
            专注入队与买卖前的把门人：4 流派风控权重、3 阶段止盈止损、资金熔断与 MA20/50/200 动态持仓
          </div>
        </div>
        <div style={{ display: 'flex', gap: 10 }}>
          <button className="btn btn-primary" disabled={loading} onClick={() => onSave(draft)}>
            <Save size={14} /> 保存风控配置
          </button>
          <button className="btn" disabled={loading} onClick={onBacktest}>
            <TrendingUp size={14} /> 回测当前配置
          </button>
          <button className="btn btn-success" disabled={loading} onClick={onScan}>
            <Play size={14} /> 按此配置扫描
          </button>
        </div>
      </div>

      <div
        className="card"
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 10,
          borderColor: 'rgba(56,189,248,0.35)',
          background: 'rgba(56,189,248,0.06)',
        }}
      >
        <div style={{ fontSize: 13 }}>
          <b>职责分离说明：</b>
          <span className="metric-label" style={{ marginLeft: 6 }}>
            标的池、市值/流动性门槛、三轨买点及大周期 MACD 等选股条件已归口至「候选股票池 → 自定义组合选股 &amp; 公式实验室」，本页专注入队/买卖前风控把门与持仓规则。
          </span>
        </div>
        {onOpenCandidates && (
          <button className="btn btn-primary" style={{ padding: '6px 12px', fontSize: 12 }} onClick={onOpenCandidates}>
            前往选股实验室 →
          </button>
        )}
      </div>

      {/* 1. 4-Agent Weights & Intraday / Stop-Loss Config */}
      <div className="grid grid-2">
        <div className="card">
          <h2>1. 4 流派独立 Agent 风控权重（当前和：{weightSum.toFixed(2)}）</h2>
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
          <h2>2. 小时以下入场周期与 3 阶段止盈止损</h2>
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

        <div className="card">
          <h2>2.5 三轨趋势单分批止盈（TP8 可选开关）</h2>
          <div className="form-grid">
            <div className="field">
              <label>启用趋势单分批止盈 (默认关闭)</label>
              <select
                value={String(Boolean(draft.champion_tracks?.enable_partial_tp))}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    champion_tracks: {
                      enabled_tracks: draft.champion_tracks?.enabled_tracks ?? ['Base', 'B1', 'O1'],
                      enforce_macro_track_gating: draft.champion_tracks?.enforce_macro_track_gating ?? true,
                      ...draft.champion_tracks,
                      enable_partial_tp: e.target.value === 'true',
                    },
                  })
                }
              >
                <option value="false">关闭（全仓拿到 MA20 死叉 MA50，追求最高 CAGR/PF）</option>
                <option value="true">开启（TP8：达标先卖 1/3 锁利，大幅降回撤）</option>
              </select>
            </div>
            <div className="field">
              <label>触发倍数 (+R，默认 2.0R)</label>
              <input
                type="number"
                step="0.5"
                min="0.5"
                max="5"
                value={draft.champion_tracks?.partial_tp_trigger_r ?? 2.0}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    champion_tracks: {
                      enabled_tracks: draft.champion_tracks?.enabled_tracks ?? ['Base', 'B1', 'O1'],
                      enforce_macro_track_gating: draft.champion_tracks?.enforce_macro_track_gating ?? true,
                      ...draft.champion_tracks,
                      partial_tp_trigger_r: Math.max(0.5, Math.min(5, Number(e.target.value))),
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>止盈卖出比例 (%，默认 33%)</label>
              <input
                type="number"
                step="5"
                min="10"
                max="75"
                value={Math.round((draft.champion_tracks?.partial_tp_fraction ?? 0.333) * 100)}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    champion_tracks: {
                      enabled_tracks: draft.champion_tracks?.enabled_tracks ?? ['Base', 'B1', 'O1'],
                      enforce_macro_track_gating: draft.champion_tracks?.enforce_macro_track_gating ?? true,
                      ...draft.champion_tracks,
                      partial_tp_fraction: Math.max(0.1, Math.min(0.75, Number(e.target.value) / 100)),
                    },
                  })
                }
              />
            </div>
            <div className="field">
              <label>分批止盈后剩余仓位上移保本</label>
              <select
                value={String(draft.champion_tracks?.partial_tp_move_be ?? true)}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    champion_tracks: {
                      enabled_tracks: draft.champion_tracks?.enabled_tracks ?? ['Base', 'B1', 'O1'],
                      enforce_macro_track_gating: draft.champion_tracks?.enforce_macro_track_gating ?? true,
                      ...draft.champion_tracks,
                      partial_tp_move_be: e.target.value === 'true',
                    },
                  })
                }
              >
                <option value="true">开启（推荐：剩余 2/3 移至成本价保本）</option>
                <option value="false">关闭（剩余仓位保持原 3ATR 止损）</option>
              </select>
            </div>
          </div>
          <div
            style={{
              marginTop: 12,
              padding: '10px 12px',
              borderRadius: 8,
              background: 'rgba(15, 23, 42, 0.55)',
              border: '1px solid rgba(56, 189, 248, 0.25)',
              fontSize: 12,
              lineHeight: 1.65,
              color: '#cbd5e1',
            }}
          >
            <strong style={{ color: '#38bdf8' }}>使用条件提示（14 年严格 T+1 样本内外实测对比）：</strong>
            <br />• <b>关闭（默认，全仓趋势离场）</b>：适合<b>单边牛市</b>或追求最高绝对收益与 PF（全样本 CAGR 7.81% / OOS 6.16% / PF 1.64），需能承受约 -18% 最大回撤。
            <br />• <b>开启（TP8：+2R 卖 1/3 + 剩 2/3 移保本）</b>：适合<b>震荡市、高 VIX 阶段</b>或优先控制回撤与连亏，全样本 MaxDD 从 -18.14% 降至 <b>-13.48%</b>（OOS -13.45%）、Calmar 升至 <b>0.51</b>（OOS 0.42）、胜率升至 <b>45.2%</b>，代价约 -0.5%~-0.9% 年化收益。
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
