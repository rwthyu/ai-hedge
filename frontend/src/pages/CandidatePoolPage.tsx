import React, { useEffect, useState } from 'react';
import { Filter, Plus, Code2, Upload, Play, Trash2, CheckCircle2, CandlestickChart } from 'lucide-react';
import { api, StrategyConfig } from '../services/api';

interface Props {
  config: StrategyConfig | null;
  onSaveConfig: (cfg: StrategyConfig) => Promise<void>;
  onOpenChart: (symbol: string) => void;
}

const SAMPLE_TEMPLATE = `# 支持富途/TradingView风格快捷函数：
# CLOSE, OPEN, HIGH, LOW, VOL, MA(s,n), EMA(s,n), REF(s,n), HHV(s,n), LLV(s,n), CROSS(a,b), STD(s,n)

def compute(df):
    ma5 = MA(CLOSE, 5)
    ma20 = MA(CLOSE, 20)
    bias = (CLOSE - ma20) / ma20 * 100
    cross_up = bool(CROSS(ma5, ma20).iloc[-1])

    if cross_up or (ma5.iloc[-1] > ma20.iloc[-1] and bias.iloc[-1] < 5):
        signal = "buy"
        reason = "5日线上穿/稳居20日线且乖离率健康"
    elif bias.iloc[-1] > 12:
        signal = "sell"
        reason = "短期正乖离过大，注意获利回吐"
    else:
        signal = "hold"
        reason = "震荡观望"

    return {
        "signal": signal,
        "reason": reason,
        "metrics": {"bias20_pct": round(float(bias.iloc[-1]), 2)},
        "plots": [
            {"name": "20日乖离率(%)", "type": "histogram", "color": "#38bdf8", "values": bias},
        ],
    }
`;

export const CandidatePoolPage: React.FC<Props> = ({ config, onSaveConfig, onOpenChart }) => {
  // Combinatorial Screener Criteria (Daily Recommended Swing Defaults)
  const [scope, setScope] = useState<'nasdaq100_sp500_core' | 'broad_market' | 'current_universe'>('nasdaq100_sp500_core');
  const [minCapYi, setMinCapYi] = useState<number>(50); // 单位：亿美元 (50 亿美元 = $5B)
  const [minDollarVolM, setMinDollarVolM] = useState<number>(50);
  const [includeEtfs, setIncludeEtfs] = useState<boolean>(true);
  const [requireAboveEma50, setRequireAboveEma50] = useState<boolean>(true);
  const [requirePatternPass, setRequirePatternPass] = useState<boolean>(false);
  const [selectedRuleIds, setSelectedRuleIds] = useState<string[]>(['ma20_ma60_bullish_hold']);
  const [selectedCustomIds, setSelectedCustomIds] = useState<string[]>([]);

  // 4-School Agent Independent Thresholds
  const [minTrend, setMinTrend] = useState<number>(0.5);
  const [minValue, setMinValue] = useState<number>(0.0);
  const [minEvent, setMinEvent] = useState<number>(-0.5);
  const [minRisk, setMinRisk] = useState<number>(0.0);
  const [minComposite, setMinComposite] = useState<number>(1.5);
  const [excludeVetoed, setExcludeVetoed] = useState<boolean>(true);

  const applyPreset = (preset: 'daily' | 'strict' | 'explore') => {
    if (preset === 'daily') {
      setScope('nasdaq100_sp500_core');
      setMinCapYi(50);
      setMinDollarVolM(50);
      setIncludeEtfs(true);
      setRequireAboveEma50(true);
      setRequirePatternPass(false);
      setSelectedRuleIds(['ma20_ma60_bullish_hold']);
      setSelectedCustomIds([]);
      setMinTrend(0.5);
      setMinValue(0.0);
      setMinEvent(-0.5);
      setMinRisk(0.0);
      setMinComposite(1.5);
      setExcludeVetoed(true);
      setMsg('已应用「每日标准波段（推荐）」预设：150+ 大盘宽池 · ≥50亿美元 · MA20/60多头 · 排除一票否决 · 综合分 ≥ 1.5');
    } else if (preset === 'strict') {
      setScope('nasdaq100_sp500_core');
      setMinCapYi(100);
      setMinDollarVolM(100);
      setIncludeEtfs(true);
      setRequireAboveEma50(true);
      setRequirePatternPass(true);
      setSelectedRuleIds(['ma20_ma60_bullish_hold']);
      setMinTrend(1.0);
      setMinValue(0.5);
      setMinEvent(0.0);
      setMinRisk(0.5);
      setMinComposite(1.8);
      setExcludeVetoed(true);
      setMsg('已应用「严选高胜率」预设：要求历史相似 K 线胜率达标 + 综合分 ≥ 1.8');
    } else {
      setScope('nasdaq100_sp500_core');
      setMinCapYi(50);
      setMinDollarVolM(50);
      setIncludeEtfs(true);
      setRequireAboveEma50(false);
      setRequirePatternPass(false);
      setSelectedRuleIds([]);
      setSelectedCustomIds([]);
      setMinTrend(0.0);
      setMinValue(-0.5);
      setMinEvent(-1.0);
      setMinRisk(-1.0);
      setMinComposite(1.0);
      setExcludeVetoed(true);
      setMsg('已应用「宽松探索」预设：综合分 ≥ 1.0，适合广泛浏览潜在机会');
    }
  };

  const [screening, setScreening] = useState<boolean>(false);
  const [screenResult, setScreenResult] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);

  // Custom Indicator Manager
  const [customIndicators, setCustomIndicators] = useState<any[]>([]);
  const [showEditor, setShowEditor] = useState<boolean>(false);
  const [indId, setIndId] = useState<string>('my_custom_bias');
  const [indName, setIndName] = useState<string>('自定义乖离率与金叉');
  const [indDesc, setIndDesc] = useState<string>('用于候选股筛选与 K 线副图绘图');
  const [indCode, setIndCode] = useState<string>(SAMPLE_TEMPLATE);
  const [previewRes, setPreviewRes] = useState<any>(null);
  const [editorErr, setEditorErr] = useState<string | null>(null);

  const loadInitial = async () => {
    try {
      const [latest, inds] = await Promise.all([
        api.getLatestCandidates(),
        api.listCustomIndicators(),
      ]);
      if (latest.result) setScreenResult(latest.result);
      setCustomIndicators(inds.indicators || []);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    loadInitial();
  }, []);

  const runScreen = async () => {
    setScreening(true);
    setMsg(null);
    try {
      const res = await api.screenCandidates({
        scope,
        min_market_cap_b: minCapYi / 10.0,
        min_avg_dollar_volume_m: minDollarVolM,
        include_etfs: includeEtfs,
        require_above_ema50: requireAboveEma50,
        require_ma20_gt_ma60: false,
        required_rule_ids: selectedRuleIds,
        require_pattern_pass: requirePatternPass,
        min_trend_score: minTrend,
        min_value_score: minValue,
        min_event_score: minEvent,
        min_risk_score: minRisk,
        min_composite_score: minComposite,
        exclude_vetoed: excludeVetoed,
        required_custom_indicator_ids: selectedCustomIds,
        max_candidates: 40,
      });
      setScreenResult(res);
      setMsg(`组合选股完成：共扫描 ${res.scanned_total} 只 → 达标候选股 ${res.matched_count} 只`);
    } catch (e: any) {
      setMsg(`筛选失败：${e.message}`);
    } finally {
      setScreening(false);
    }
  };

  const addToMainPool = async (items: { symbol: string; asset_type: 'stock' | 'etf' }[]) => {
    if (!config || items.length === 0) return;
    const nextStocks = [...config.universe.stocks];
    const nextEtfs = [...config.universe.etfs];
    let added = 0;
    items.forEach(({ symbol, asset_type }) => {
      if (asset_type === 'etf') {
        if (!nextEtfs.includes(symbol)) {
          nextEtfs.push(symbol);
          added++;
        }
      } else {
        if (!nextStocks.includes(symbol)) {
          nextStocks.push(symbol);
          added++;
        }
      }
    });
    if (added === 0) {
      setMsg('所选标的已在自选股票池中。');
      return;
    }
    await onSaveConfig({
      ...config,
      universe: { ...config.universe, stocks: nextStocks, etfs: nextEtfs },
    });
    setMsg(`已将 ${added} 只候选标的加入自选股票池！`);
  };

  const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const baseName = file.name.replace(/\.py$/i, '').replace(/[^a-zA-Z0-9_-]/g, '_');
    setIndId(baseName || 'imported_indicator');
    setIndName(baseName || file.name);
    const reader = new FileReader();
    reader.onload = () => {
      setIndCode(String(reader.result || ''));
    };
    reader.readAsText(file);
  };

  const handlePreviewCode = async () => {
    setEditorErr(null);
    setPreviewRes(null);
    try {
      const res = await api.previewCustomIndicator({ symbol: 'AAPL', interval: '1D', code: indCode });
      setPreviewRes(res);
    } catch (e: any) {
      setEditorErr(e.message);
    }
  };

  const handleSaveIndicator = async () => {
    setEditorErr(null);
    try {
      await api.saveCustomIndicator({
        id: indId,
        name: indName,
        description: indDesc,
        code: indCode,
        enabled: true,
      });
      const inds = await api.listCustomIndicators();
      setCustomIndicators(inds.indicators || []);
      setMsg(`自定义指标「${indName}」已通过安全校验并导入，可用于选股和 K 线副图绘图！`);
    } catch (e: any) {
      setEditorErr(e.message);
    }
  };

  const handleDeleteIndicator = async (id: string) => {
    await api.deleteCustomIndicator(id);
    setSelectedCustomIds((prev) => prev.filter((x) => x !== id));
    const inds = await api.listCustomIndicators();
    setCustomIndicators(inds.indicators || []);
  };

  const candidates = screenResult?.candidates || [];

  return (
    <div className="grid" style={{ gap: 18 }}>
      <div className="header-bar">
        <div>
          <h1>候选股票池（市值 ≥ $50 亿 · 组合选股与自定义指标）</h1>
          <div className="metric-label">
            自由组合动态策略规则、4 流派独立 Agent 分数与您导入的自定义指标公式，筛出高流动性候选股并一键加入自选池
          </div>
        </div>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <button className="btn" onClick={() => setShowEditor((v) => !v)}>
            <Code2 size={14} /> {showEditor ? '收起自定义指标导入器' : '导入/编写自定义指标公式'}
          </button>
          <button className="btn btn-primary" disabled={screening} onClick={runScreen}>
            <Filter size={14} /> {screening ? '正在组合筛选...' : '开始组合选股'}
          </button>
        </div>
      </div>

      {msg && <div className="toast">{msg}</div>}

      {/* Custom Indicator Importer & Formula Editor */}
      {showEditor && (
        <div className="card" style={{ borderColor: 'var(--accent)' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 8 }}>
            <h2 style={{ margin: 0 }}>自定义指标代码导入器（AST 安全校验 · 支持富途/TradingView 风格公式与副图绘图）</h2>
            <label className="btn" style={{ cursor: 'pointer' }}>
              <Upload size={14} /> 上传 .py 文件
              <input type="file" accept=".py,.txt" style={{ display: 'none' }} onChange={handleFileUpload} />
            </label>
          </div>

          <div className="form-grid" style={{ marginBottom: 10 }}>
            <div className="field">
              <label>指标 ID（英文/下划线）</label>
              <input value={indId} onChange={(e) => setIndId(e.target.value)} />
            </div>
            <div className="field">
              <label>指标显示名称</label>
              <input value={indName} onChange={(e) => setIndName(e.target.value)} />
            </div>
            <div className="field">
              <label>用途说明</label>
              <input value={indDesc} onChange={(e) => setIndDesc(e.target.value)} />
            </div>
          </div>

          <div className="field" style={{ marginBottom: 10 }}>
            <label>指标公式代码（必须定义 def compute(df): 并返回 signal / metrics / plots）</label>
            <textarea
              rows={12}
              value={indCode}
              onChange={(e) => setIndCode(e.target.value)}
              style={{ fontFamily: 'Consolas, Menlo, monospace', fontSize: 12, lineHeight: 1.5 }}
            />
          </div>

          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
            <button className="btn" onClick={handlePreviewCode}>
              <Play size={14} /> 试运行校验 (AAPL)
            </button>
            <button className="btn btn-primary" onClick={handleSaveIndicator}>
              <CheckCircle2 size={14} /> 校验并保存导入
            </button>
          </div>

          {editorErr && (
            <div className="toast" style={{ borderColor: 'var(--red)', background: 'rgba(239,68,68,0.14)', color: '#fca5a5' }}>
              {editorErr}
            </div>
          )}
          {previewRes && (
            <div className="toast" style={{ borderColor: 'var(--green)', background: 'rgba(16,185,129,0.14)', color: '#6ee7b7' }}>
              试运行通过！AAPL 信号：<b>{previewRes.signal.toUpperCase()}</b> · 理由：{previewRes.reason} · 副图绘图线条数：{previewRes.plots?.length || 0}
            </div>
          )}

          {/* Imported Indicators List */}
          <div style={{ marginTop: 12 }}>
            <div className="metric-label" style={{ marginBottom: 6 }}>已导入的自定义指标 ({customIndicators.length})：</div>
            <div className="tag-list">
              {customIndicators.map((c) => (
                <span className="tag" key={c.id} style={{ padding: '5px 10px' }}>
                  <b
                    style={{ cursor: 'pointer', color: '#93c5fd' }}
                    onClick={() => {
                      setIndId(c.id);
                      setIndName(c.name);
                      setIndDesc(c.description || '');
                      setIndCode(c.code || '');
                    }}
                    title="点击加载到编辑器修改"
                  >
                    {c.name} ({c.id})
                  </b>
                  <button onClick={() => handleDeleteIndicator(c.id)} title="删除指标">
                    <Trash2 size={12} />
                  </button>
                </span>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Combinatorial Screener Controls */}
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, marginBottom: 12 }}>
          <h2 style={{ margin: 0 }}>1. 组合选股条件配置</h2>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button className="btn btn-success" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => applyPreset('daily')}>
              每日标准波段 (推荐)
            </button>
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => applyPreset('strict')}>
              严选高胜率
            </button>
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => applyPreset('explore')}>
              宽松探索
            </button>
          </div>
        </div>
        <div className="form-grid" style={{ marginBottom: 14 }}>
          <div className="field">
            <label>扫描股票池范围</label>
            <select value={scope} onChange={(e) => setScope(e.target.value as any)}>
              <option value="nasdaq100_sp500_core">纳指100 + 标普500 核心高流动性池 (150+ 只)</option>
              <option value="broad_market">精选美股龙头池 (60 只极速模式)</option>
              <option value="current_universe">仅当前自选股票池</option>
            </select>
          </div>
          <div className="field">
            <label>个股最低市值 (亿美元，50 = $5B)</label>
            <input type="number" step="10" value={minCapYi} onChange={(e) => setMinCapYi(Number(e.target.value))} />
          </div>
          <div className="field">
            <label>20日日均成交额门槛 (百万美元)</label>
            <input type="number" value={minDollarVolM} onChange={(e) => setMinDollarVolM(Number(e.target.value))} />
          </div>
          <div className="field">
            <label>纳入高流动性 ETF</label>
            <select value={String(includeEtfs)} onChange={(e) => setIncludeEtfs(e.target.value === 'true')}>
              <option value="true">是 (ETF 自动豁免市值限制)</option>
              <option value="false">仅个股</option>
            </select>
          </div>
        </div>

        {/* Non-overlapping Hard Switches */}
        <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', marginBottom: 14, fontSize: 13 }}>
          <label style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={requireAboveEma50} onChange={(e) => setRequireAboveEma50(e.target.checked)} /> 收盘站稳 EMA50 上方
          </label>
          <label style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={requirePatternPass} onChange={(e) => setRequirePatternPass(e.target.checked)} /> 历史相似 K 线胜率达标 (硬门禁)
          </label>
          <label style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={excludeVetoed} onChange={(e) => setExcludeVetoed(e.target.checked)} /> 排除风控一票否决标的 (财报/高波动拦截)
          </label>
        </div>

        {/* Dynamic Rules & Custom Indicators Chips */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 14, padding: '10px 12px', background: 'var(--bg-elevated)', borderRadius: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
            <span className="metric-label">必中动态规则：</span>
            {(config?.dynamic_rules.rules || []).map((r) => {
              const on = selectedRuleIds.includes(r.id);
              return (
                <button
                  key={r.id}
                  onClick={() =>
                    setSelectedRuleIds((prev) => (prev.includes(r.id) ? prev.filter((x) => x !== r.id) : [...prev, r.id]))
                  }
                  style={{
                    padding: '3px 9px',
                    borderRadius: 6,
                    fontSize: 12,
                    cursor: 'pointer',
                    border: `1px solid ${on ? '#8b5cf6' : 'var(--border)'}`,
                    background: on ? 'rgba(139,92,246,0.22)' : 'transparent',
                    color: on ? '#c4b5fd' : 'var(--text-muted)',
                  }}
                >
                  {on ? '✓ ' : '+ '}
                  {r.name}
                </button>
              );
            })}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
            <span className="metric-label">自定义指标发出 BUY 信号：</span>
            {customIndicators.length === 0 ? (
              <span className="metric-label">暂无，可点击右上角导入</span>
            ) : (
              customIndicators.map((c) => {
                const on = selectedCustomIds.includes(c.id);
                return (
                  <button
                    key={c.id}
                    onClick={() =>
                      setSelectedCustomIds((prev) => (prev.includes(c.id) ? prev.filter((x) => x !== c.id) : [...prev, c.id]))
                    }
                    style={{
                      padding: '3px 9px',
                      borderRadius: 6,
                      fontSize: 12,
                      cursor: 'pointer',
                      border: `1px solid ${on ? '#10b981' : 'var(--border)'}`,
                      background: on ? 'rgba(16,185,129,0.22)' : 'transparent',
                      color: on ? '#6ee7b7' : 'var(--text-muted)',
                    }}
                  >
                    {on ? '✓ ' : '+ '}
                    {c.name}
                  </button>
                );
              })
            )}
          </div>
        </div>

        {/* 4-School Agent Independent Score Minimums */}
        <div className="form-grid">
          <div className="field">
            <label>趋势动量流派最低分 (-5~5)</label>
            <input type="number" step="0.5" value={minTrend} onChange={(e) => setMinTrend(Number(e.target.value))} />
          </div>
          <div className="field">
            <label>价值基本面/ETF 最低分 (-5~5)</label>
            <input type="number" step="0.5" value={minValue} onChange={(e) => setMinValue(Number(e.target.value))} />
          </div>
          <div className="field">
            <label>事件催化流派最低分 (-5~5)</label>
            <input type="number" step="0.5" value={minEvent} onChange={(e) => setMinEvent(Number(e.target.value))} />
          </div>
          <div className="field">
            <label>风控逆向流派最低分 (-5~5)</label>
            <input type="number" step="0.5" value={minRisk} onChange={(e) => setMinRisk(Number(e.target.value))} />
          </div>
          <div className="field">
            <label>4 流派综合分最低门槛</label>
            <input type="number" step="0.2" value={minComposite} onChange={(e) => setMinComposite(Number(e.target.value))} />
          </div>
        </div>
      </div>

      {/* Candidate Pool Results Table */}
      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 10 }}>
          <h2 style={{ margin: 0 }}>
            2. 候选股票池结果 ({candidates.length} 只)
          </h2>
          {candidates.length > 0 && (
            <button
              className="btn btn-success"
              onClick={() =>
                addToMainPool(candidates.map((c: any) => ({ symbol: c.symbol, asset_type: c.asset_type })))
              }
            >
              <Plus size={14} /> 批量全部加入自选股票池
            </button>
          )}
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>标的 / 公司全称</th>
                <th>市值 / 日均成交额</th>
                <th>现价 / 形态</th>
                <th>4 流派独立打分 (趋/价/事/风)</th>
                <th>综合分</th>
                <th>动态规则 & 自定义信号</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {candidates.length === 0 ? (
                <tr>
                  <td colSpan={7} className="metric-label">
                    暂无候选股结果，调整上方组合条件后点击「开始组合选股」。
                  </td>
                </tr>
              ) : (
                candidates.map((c: any) => {
                  const alreadyIn =
                    Boolean(config?.universe.stocks.includes(c.symbol)) ||
                    Boolean(config?.universe.etfs.includes(c.symbol));
                  return (
                    <tr key={c.symbol} onDoubleClick={() => onOpenChart(c.symbol)} title="双击看 K 线">
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                          <b>{c.symbol}</b>
                          <span className={`badge ${c.asset_type === 'etf' ? 'badge-purple' : 'badge-blue'}`}>
                            {c.asset_type.toUpperCase()}
                          </span>
                        </div>
                        <div className="metric-label" style={{ fontSize: 11 }}>{c.name} · {c.sector}</div>
                      </td>
                      <td>
                        <div>{c.market_cap_b ? `$${c.market_cap_b}B` : 'ETF 豁免'}</div>
                        <div className="metric-label" style={{ fontSize: 11 }}>${c.avg_dollar_volume_m}M/日</div>
                      </td>
                      <td>
                        <b>${c.close}</b>
                        <div className="metric-label" style={{ fontSize: 11 }}>
                          10日同型胜率 {(c.pattern_win_rate_10d * 100).toFixed(0)}%
                        </div>
                      </td>
                      <td style={{ fontSize: 12 }}>
                        {c.agent_scores.trend_momentum} / {c.agent_scores.value_fundamental} / {c.agent_scores.event_catalyst} / {c.agent_scores.risk_contrarian}
                      </td>
                      <td>
                        <b className={c.composite_score >= 1.5 ? 'pos' : 'warn'}>{c.composite_score.toFixed(2)}</b>
                      </td>
                      <td>
                        <div className="tag-list">
                          {(c.triggered_rules || []).map((rn: string, idx: number) => (
                            <span key={idx} className="badge badge-blue">{rn}</span>
                          ))}
                          {(c.custom_signals || []).map((cs: any) => (
                            <span
                              key={cs.id}
                              className={`badge ${cs.signal === 'buy' ? 'badge-green' : cs.signal === 'sell' ? 'badge-red' : 'badge-amber'}`}
                              title={cs.reason}
                            >
                              {cs.name}: {cs.signal.toUpperCase()}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td>
                        <div style={{ display: 'flex', gap: 6 }}>
                          <button className="btn" style={{ padding: '4px 8px', fontSize: 12 }} onClick={() => onOpenChart(c.symbol)}>
                            <CandlestickChart size={12} /> K线
                          </button>
                          <button
                            className={`btn ${alreadyIn ? '' : 'btn-success'}`}
                            disabled={alreadyIn}
                            style={{ padding: '4px 8px', fontSize: 12 }}
                            onClick={() => addToMainPool([{ symbol: c.symbol, asset_type: c.asset_type }])}
                          >
                            {alreadyIn ? '已在池中' : '+ 入池'}
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
