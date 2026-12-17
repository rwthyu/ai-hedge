/**
 * Static GitHub Pages adapter for EtfPortfolioPage (when VITE_STANDALONE_ETF === 'true').
 * - Loads daily public market temperature & ETF prices from ./etf_snapshot.json
 * - Persists user's Strategy A/B/C choice, pyramid/DCA plan & simulated holdings ONLY in localStorage
 *   (zero personal financial data is ever uploaded to GitHub).
 */

const STORAGE_KEY = 'ai_hedge_etf_pages_state_v1';

interface LocalState {
  strategy_mode: 'strategy_a' | 'strategy_b' | 'strategy_c';
  active_regime: 'bull' | 'neutral' | 'bear';
  market_temp_history_years?: 10 | 15;
  total_capital_usd: number;
  stock_sleeve_cap_usd: number;
  etf_sleeve_capital_usd: number;
  cash: number;
  positions: Record<string, any>;
  orders: any[];
  plan: any;
}

let cachedSnapshot: any = null;

async function fetchSnapshot(force = false): Promise<any> {
  if (cachedSnapshot && !force) return cachedSnapshot;
  const res = await fetch(`./etf_snapshot.json?t=${Date.now()}`, { cache: 'no-store' });
  if (!res.ok) {
    throw new Error(`无法加载每日快照 etf_snapshot.json (HTTP ${res.status})`);
  }
  cachedSnapshot = await res.json();
  return cachedSnapshot;
}

function loadLocalState(snap: any): LocalState {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && parsed.plan && parsed.plan.pyramid) {
        return parsed;
      }
    }
  } catch {
    // ignore corrupted storage
  }
  const init: LocalState = {
    strategy_mode: snap.default_strategy_mode || 'strategy_b',
    active_regime: snap.default_regime || 'bull',
    total_capital_usd: snap.total_capital_usd || 300000,
    stock_sleeve_cap_usd: snap.stock_sleeve_cap_usd || 100000,
    etf_sleeve_capital_usd: snap.etf_sleeve_capital_usd || 200000,
    cash: snap.etf_sleeve_capital_usd || 200000,
    positions: {},
    orders: [],
    plan: JSON.parse(JSON.stringify(snap.default_plan)),
  };
  saveLocalState(init);
  return init;
}

function saveLocalState(st: LocalState): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(st));
  } catch {
    // ignore quota errors
  }
}

function buildStatusView(snap: any, st: LocalState): any {
  const prices: Record<string, number> = snap.prices || {};
  const spyPrice = Number(prices.SPY || snap.market_diagnostic?.spy_close || 695);
  const histYears: 10 | 15 = st.market_temp_history_years === 15 ? 15 : 10;
  const mt = snap.market_temperatures_by_years?.[String(histYears)] || snap.market_temperature;
  const activeMatrix = snap.strategy_matrix_by_years?.[String(histYears)] || snap.strategy_matrix;
  const cov = snap.data_coverage_by_years?.[String(histYears)] || {};
  const mode = st.strategy_mode || 'strategy_b';
  const regimeKey = st.active_regime || snap.default_regime || 'bull';

  const matrixEntry =
    activeMatrix?.[mode]?.[regimeKey] ||
    activeMatrix?.strategy_b?.bull || {
      regime_rules: { defensive_target_pct: 0.5, max_equity_pct: 0.4, min_cash_pct: 0.1, stock_sleeve_max_exposure_hint: 0.7 },
      strategy_guidance: null,
    };

  const rules = matrixEntry.regime_rules;
  const guidance = matrixEntry.strategy_guidance;

  let defensiveVal = 0;
  let equityVal = 0;
  const posList: any[] = [];
  for (const sym of Object.keys(st.positions || {})) {
    const p = st.positions[sym];
    const curP = Number(prices[sym] ?? p.current_price ?? p.avg_price);
    const mv = Number((p.qty * curP).toFixed(2));
    const pnl = Number(((curP - p.avg_price) * p.qty).toFixed(2));
    const pnlPct = p.avg_price > 0 ? Number((((curP / p.avg_price) - 1) * 100).toFixed(2)) : 0;
    if (p.bucket === 'defensive') defensiveVal += mv;
    else equityVal += mv;
    posList.push({ ...p, current_price: Number(curP.toFixed(2)), market_value: mv, unrealized_pnl: pnl, unrealized_pnl_pct: pnlPct });
  }

  const cash = Number(st.cash.toFixed(2));
  const totalEtfEq = Number((cash + defensiveVal + equityVal).toFixed(2));
  const denom = Math.max(totalEtfEq, 1);
  const defPct = Number((defensiveVal / denom).toFixed(4));
  const eqPct = Number((equityVal / denom).toFixed(4));
  const cashPct = Number((cash / denom).toFixed(4));

  const targetDefUsd = Number((totalEtfEq * rules.defensive_target_pct).toFixed(2));
  const maxEqUsd = Number((totalEtfEq * rules.max_equity_pct).toFixed(2));
  const minCashUsd = Number((totalEtfEq * rules.min_cash_pct).toFixed(2));

  const rebalance = {
    defensive_target_usd: targetDefUsd,
    defensive_delta_usd: Number((targetDefUsd - defensiveVal).toFixed(2)),
    equity_max_usd: maxEqUsd,
    equity_remaining_room_usd: Number((maxEqUsd - equityVal).toFixed(2)),
    min_cash_usd: minCashUsd,
    cash_buffer_usd: Number((cash - minCashUsd).toFixed(2)),
  };

  // Build pyramid tiers + daily suggestions (mirrors backend logic)
  const pyr = st.plan.pyramid;
  const dca = st.plan.dca;
  const anchorP = Math.max(Number(pyr.anchor_price || spyPrice), 1);
  const curDropPct = spyPrice / anchorP - 1;
  const vooSym = String(pyr.voo_symbol || 'VOO').toUpperCase();
  const qqqSym = String(pyr.qqq_symbol || 'QQQ').toUpperCase();
  const vooP = Number(prices[vooSym] || 640);
  const qqqP = Number(prices[qqqSym] || 630);
  const vooW = Number(pyr.voo_weight ?? 0.65);
  const qqqW = Number(pyr.qqq_weight ?? 0.35);
  const budget = Number(pyr.budget_usd || 80000);

  const erpTemp = Number(mt?.erp_temp ?? 50);
  const erpGuardrailActive = erpTemp >= 65;
  const erpScale = erpGuardrailActive ? 0.5 : 1.0;
  const erpNote = erpGuardrailActive
    ? `股债估值偏贵（ERP 温度 ${erpTemp.toFixed(1)}°C ≥ 65°C）：倒金字塔单档建议已自动缩放至 50% 轻仓试探，防高利率周期过早打光子弹。`
    : '';

  const suggestions: any[] = [];
  const enrichedTiers = (pyr.tiers || []).map((t: any) => {
    const dropReq = Number(t.drop_pct || 0);
    const w = Number(t.weight || 0.1);
    const baseAmt = Number((budget * w).toFixed(2));
    const tierAmt = Number((baseAmt * erpScale).toFixed(2));
    const triggerSpy = Number((anchorP * (1 + dropReq)).toFixed(2));
    const triggered = curDropPct <= dropReq + 1e-6;
    const executed = Boolean(t.executed);
    const vooAmt = Number((tierAmt * vooW).toFixed(2));
    const qqqAmt = Number((tierAmt * qqqW).toFixed(2));

    if (pyr.enabled !== false && triggered && !executed) {
      const scaleSuffix = erpGuardrailActive ? `【ERP 估值偏贵 (${erpTemp.toFixed(1)}°C ≥ 65°C)：已自动缩放至 50% 轻仓试探】` : '';
      if (vooAmt > 0) {
        suggestions.push({
          id: `pyr_${t.tier}_${vooSym}`,
          source: 'pyramid',
          source_label: `倒金字塔第 ${t.tier} 档触发`,
          priority: 'high',
          side: 'buy',
          symbol: vooSym,
          bucket: 'equity_broad',
          amount_usd: vooAmt,
          base_amount_usd: Number((baseAmt * vooW).toFixed(2)),
          valuation_scaled: erpGuardrailActive,
          valuation_scale_factor: erpScale,
          price: Number(vooP.toFixed(2)),
          est_qty: Math.floor(vooAmt / Math.max(vooP, 1)),
          tier: Number(t.tier),
          reason: `SPY 现价 $${spyPrice.toFixed(2)} 已触达第 ${t.tier} 档触发位 $${triggerSpy.toFixed(2)} (${(dropReq * 100).toFixed(0)}%)，按倒金字塔权重 ${(w * 100).toFixed(0)}% 逢跌买入 ${vooSym}${scaleSuffix}`,
        });
      }
      if (qqqAmt > 0) {
        suggestions.push({
          id: `pyr_${t.tier}_${qqqSym}`,
          source: 'pyramid',
          source_label: `倒金字塔第 ${t.tier} 档触发`,
          priority: 'high',
          side: 'buy',
          symbol: qqqSym,
          bucket: 'equity_broad',
          amount_usd: qqqAmt,
          base_amount_usd: Number((baseAmt * qqqW).toFixed(2)),
          valuation_scaled: erpGuardrailActive,
          valuation_scale_factor: erpScale,
          price: Number(qqqP.toFixed(2)),
          est_qty: Math.floor(qqqAmt / Math.max(qqqP, 1)),
          tier: Number(t.tier),
          reason: `SPY 现价 $${spyPrice.toFixed(2)} 已触达第 ${t.tier} 档触发位 $${triggerSpy.toFixed(2)}，同步配置 ${qqqSym}${scaleSuffix}`,
        });
      }
    }

    return {
      ...t,
      trigger_spy_price: triggerSpy,
      base_amount_usd: baseAmt,
      amount_usd: tierAmt,
      valuation_scaled: erpGuardrailActive,
      valuation_scale_factor: erpScale,
      voo_amount_usd: vooAmt,
      voo_est_qty: Math.floor(vooAmt / Math.max(vooP, 1)),
      qqq_amount_usd: qqqAmt,
      qqq_est_qty: Math.floor(qqqAmt / Math.max(qqqP, 1)),
      triggered,
      status: executed ? 'executed' : triggered ? 'triggered' : 'waiting',
    };
  });

  // Rebalance + DCA suggestions
  const band = Number(dca.rebalance_band_pct ?? 0.05);
  const shortBondActive = Boolean(guidance?.rate_hike_short_bond_active);
  const rawDefSym = String(dca.defensive_symbol || 'IEF').toUpperCase();
  const cashEtfSym = String(dca.cash_etf_symbol || 'SGOV').toUpperCase();
  const defSym = shortBondActive && ['IEF', 'TLT', 'BND'].includes(rawDefSym) ? cashEtfSym : rawDefSym;
  const durNote = defSym !== rawDefSym ? `【策略 C 加息久期保护：由 ${rawDefSym} 自动切换为超短债 ${defSym} 防双杀】` : '';
  const eqSym = String(dca.equity_symbol || 'VOO').toUpperCase();
  const defP = Number(prices[defSym] || (defSym === 'SGOV' ? 100 : 92));
  const eqP = Number(prices[eqSym] || 640);
  const activeModeName = guidance?.active_meta?.short_name || regimeKey;

  if (eqPct > rules.max_equity_pct + 0.005) {
    const excessUsd = Math.abs(rebalance.equity_remaining_room_usd);
    const eqPos = posList.filter((p) => p.bucket === 'equity_broad');
    if (eqPos.length > 0 && excessUsd >= 500) {
      const largest = eqPos.reduce((a, b) => (b.market_value > a.market_value ? b : a));
      const trimUsd = Math.min(excessUsd, largest.market_value);
      suggestions.push({
        id: `reb_sell_${largest.symbol}`,
        source: 'rebalance',
        source_label: '超配风控再平衡',
        priority: 'high',
        side: 'sell',
        symbol: largest.symbol,
        bucket: 'equity_broad',
        amount_usd: Number(trimUsd.toFixed(2)),
        price: largest.current_price,
        est_qty: Math.floor(trimUsd / Math.max(largest.current_price, 1)),
        reason: `权益大盘占比 ${(eqPct * 100).toFixed(1)}% 超出当前【${activeModeName}】动态上限 ${(rules.max_equity_pct * 100).toFixed(0)}%，建议卖出减仓锁定风控边界`,
      });
    }
  }

  if (rules.defensive_target_pct - defPct >= band && rebalance.cash_buffer_usd >= 1000) {
    const buyDefUsd = Number(Math.min(rebalance.defensive_delta_usd, rebalance.cash_buffer_usd, 40000).toFixed(2));
    if (buyDefUsd >= 1000) {
      suggestions.push({
        id: `reb_buy_${defSym}`,
        source: 'rebalance',
        source_label: '防守仓位补齐',
        priority: 'medium',
        side: 'buy',
        symbol: defSym,
        bucket: 'defensive',
        amount_usd: buyDefUsd,
        price: Number(defP.toFixed(2)),
        est_qty: Math.floor(buyDefUsd / Math.max(defP, 1)),
        reason: `防守类 ETF 当前占比 ${(defPct * 100).toFixed(1)}%，低于【${activeModeName}】目标 ${(rules.defensive_target_pct * 100).toFixed(0)}% 超过 ${(band * 100).toFixed(0)}%，建议增配 ${defSym}${durNote}`,
      });
    }
  }

  const curMonth = new Date().toISOString().slice(0, 7);
  const monthlyAmt = Number(dca.monthly_amount_usd || 3000);
  if (dca.enabled !== false && monthlyAmt >= 200) {
    const defGap = rules.defensive_target_pct - defPct;
    const eqGap = rules.max_equity_pct - eqPct;
    const buyDef = defGap >= eqGap || eqGap <= 0.01;
    const targetSym = buyDef ? defSym : eqSym;
    const targetBucket = buyDef ? 'defensive' : 'equity_broad';
    const targetP = buyDef ? defP : eqP;
    suggestions.push({
      id: `dca_${curMonth}_${targetSym}`,
      source: 'dca',
      source_label: `${curMonth} 月度定投`,
      priority: 'medium',
      side: 'buy',
      symbol: targetSym,
      bucket: targetBucket,
      amount_usd: Number(monthlyAmt.toFixed(2)),
      price: Number(targetP.toFixed(2)),
      est_qty: Math.floor(monthlyAmt / Math.max(targetP, 1)),
      inject_cashflow: true,
      already_done_this_month: dca.last_dca_month === curMonth,
      reason: buyDef
        ? `本月定投 $${monthlyAmt.toLocaleString()}：防守类缺口更大（当前 ${(defPct * 100).toFixed(1)}% vs 目标 ${(rules.defensive_target_pct * 100).toFixed(0)}%），优先补齐 ${defSym}${durNote}`
        : `本月定投 $${monthlyAmt.toLocaleString()}：权益类尚有配额空间（当前 ${(eqPct * 100).toFixed(1)}% vs 上限 ${(rules.max_equity_pct * 100).toFixed(0)}%），优先定投 ${eqSym}`,
    });
  }

  return {
    snapshot_meta: {
      is_static: true,
      as_of_date: snap.as_of_date,
      generated_at_cn: snap.generated_at_cn,
      generated_at_utc: snap.generated_at_utc,
    },
    total_capital_usd: st.total_capital_usd,
    stock_sleeve: {
      cap_usd: st.stock_sleeve_cap_usd,
      current_equity: st.stock_sleeve_cap_usd,
      invested_usd: 0,
      max_exposure_hint_pct: rules.stock_sleeve_max_exposure_hint ?? 0.5,
    },
    etf_sleeve: {
      capital_base_usd: st.etf_sleeve_capital_usd,
      equity_usd: totalEtfEq,
      cash_usd: cash,
      defensive_usd: Number(defensiveVal.toFixed(2)),
      equity_broad_usd: Number(equityVal.toFixed(2)),
      defensive_pct: defPct,
      equity_broad_pct: eqPct,
      cash_pct: cashPct,
    },
    active_regime: regimeKey,
    strategy_mode: mode,
    strategy_guidance: guidance,
    regime_rules: rules,
    all_regimes: snap.all_regimes,
    market_diagnostic: snap.market_diagnostic,
    market_temperature: mt,
    history_years: histYears,
    data_start_date: cov.start_date || '',
    data_bars: cov.bars || 0,
    latest_market_date: snap.as_of_date,
    rebalance,
    positions: posList,
    orders: (st.orders || []).slice().reverse().slice(0, 50),
    catalog: snap.catalog,
    plan: {
      ...st.plan,
      strategy_mode: mode,
      pyramid: {
        ...pyr,
        current_spy_price: Number(spyPrice.toFixed(2)),
        current_drop_pct: Number(curDropPct.toFixed(4)),
        erp_guardrail_active: erpGuardrailActive,
        erp_scale_factor: erpScale,
        erp_guardrail_note: erpNote,
        tiers: enrichedTiers,
      },
    },
    daily_review: suggestions,
  };
}

export const etfStaticApi = {
  async getEtfSleeveStatus(_forceRefresh = false) {
    const snap = await fetchSnapshot(true);
    const st = loadLocalState(snap);
    return buildStatusView(snap, st);
  },

  async updateEtfSleeveConfig(payload: {
    total_capital_usd?: number;
    stock_sleeve_cap_usd?: number;
    etf_sleeve_capital_usd?: number;
    active_regime?: 'bull' | 'neutral' | 'bear';
    market_temp_history_years?: 10 | 15;
  }) {
    const snap = await fetchSnapshot();
    const st = loadLocalState(snap);
    if (payload.total_capital_usd !== undefined) st.total_capital_usd = payload.total_capital_usd;
    if (payload.stock_sleeve_cap_usd !== undefined) st.stock_sleeve_cap_usd = payload.stock_sleeve_cap_usd;
    if (payload.etf_sleeve_capital_usd !== undefined) {
      const delta = payload.etf_sleeve_capital_usd - st.etf_sleeve_capital_usd;
      st.etf_sleeve_capital_usd = payload.etf_sleeve_capital_usd;
      st.cash = Math.max(0, Number((st.cash + delta).toFixed(2)));
    }
    if (payload.active_regime) st.active_regime = payload.active_regime;
    if (payload.market_temp_history_years !== undefined) {
      st.market_temp_history_years = payload.market_temp_history_years;
    }
    saveLocalState(st);
    return buildStatusView(snap, st);
  },

  async updateEtfSleevePlan(payload: {
    strategy_mode?: 'strategy_a' | 'strategy_b' | 'strategy_c';
    pyramid?: any;
    dca?: any;
    reset_anchor_to_live?: boolean;
  }) {
    const snap = await fetchSnapshot();
    const st = loadLocalState(snap);
    if (payload.strategy_mode) st.strategy_mode = payload.strategy_mode;
    if (payload.pyramid) st.plan.pyramid = { ...st.plan.pyramid, ...payload.pyramid };
    if (payload.dca) st.plan.dca = { ...st.plan.dca, ...payload.dca };
    if (payload.reset_anchor_to_live) {
      st.plan.pyramid.anchor_price = Number((snap.prices?.SPY || 695).toFixed(2));
      st.plan.pyramid.tiers = (st.plan.pyramid.tiers || []).map((t: any) => ({ ...t, executed: false }));
    }
    saveLocalState(st);
    return buildStatusView(snap, st);
  },

  async submitEtfSleeveOrder(payload: {
    symbol: string;
    side: 'buy' | 'sell';
    amount_usd?: number;
    qty?: number;
    bucket_override?: 'defensive' | 'equity_broad';
  }) {
    const snap = await fetchSnapshot();
    const st = loadLocalState(snap);
    const view = buildStatusView(snap, st);
    const rules = view.regime_rules;

    const sym = payload.symbol.trim().toUpperCase();
    const price = Number(snap.prices?.[sym] || 100);
    const calcQty = payload.qty ? Math.floor(payload.qty) : Math.floor((payload.amount_usd || 0) / price);
    if (calcQty <= 0) throw new Error('计算出的交易股数为 0，请提高金额');

    const orderVal = Number((calcQty * price).toFixed(2));
    const bucket = payload.bucket_override || ((snap.catalog?.defensive || []).some((c: any) => c.symbol === sym) ? 'defensive' : 'equity_broad');
    const totalEq = Math.max(view.etf_sleeve.equity_usd, 1);

    if (payload.side === 'buy') {
      if (orderVal > st.cash) throw new Error(`ETF 仓可用现金不足：需 $${orderVal.toLocaleString()}，可用 $${st.cash.toLocaleString()}`);
      const projCash = (st.cash - orderVal) / totalEq;
      if (projCash + 1e-6 < rules.min_cash_pct) {
        throw new Error(`现金留存风控拦截：买入后现金将降至 ${(projCash * 100).toFixed(1)}%，低于底线 ${(rules.min_cash_pct * 100).toFixed(0)}%`);
      }
      if (bucket === 'equity_broad') {
        const projEq = (view.etf_sleeve.equity_broad_usd + orderVal) / totalEq;
        if (projEq > rules.max_equity_pct + 1e-6) {
          throw new Error(`权益上限拦截：买入后权益占比将达 ${(projEq * 100).toFixed(1)}%，超过当前策略上限 ${(rules.max_equity_pct * 100).toFixed(0)}%`);
        }
      }
      st.cash = Number((st.cash - orderVal).toFixed(2));
      const prev = st.positions[sym];
      if (prev) {
        const newQty = prev.qty + calcQty;
        const newAvg = Number(((prev.avg_price * prev.qty + price * calcQty) / newQty).toFixed(4));
        st.positions[sym] = { ...prev, qty: newQty, avg_price: newAvg, current_price: price };
      } else {
        st.positions[sym] = { symbol: sym, bucket, name: sym, qty: calcQty, avg_price: price, current_price: price };
      }
    } else {
      const prev = st.positions[sym];
      if (!prev || prev.qty < calcQty) throw new Error(`持仓不足：当前持有 ${sym} ${prev ? prev.qty : 0} 股`);
      st.cash = Number((st.cash + orderVal).toFixed(2));
      const rem = prev.qty - calcQty;
      if (rem === 0) delete st.positions[sym];
      else st.positions[sym] = { ...prev, qty: rem, current_price: price };
    }

    const order = {
      id: `local-${Date.now().toString(36)}`,
      symbol: sym,
      bucket,
      side: payload.side,
      qty: calcQty,
      price,
      amount_usd: orderVal,
      regime: st.active_regime,
      broker: 'local_paper',
      reason: (payload as any).reason || '',
      created_at: new Date().toISOString(),
    };
    st.orders = [...(st.orders || []), order].slice(-100);
    saveLocalState(st);
    return { order, status: buildStatusView(snap, st) };
  },

  async executeEtfSuggestion(payload: {
    symbol: string;
    side: 'buy' | 'sell';
    amount_usd: number;
    bucket: 'defensive' | 'equity_broad';
    source: 'pyramid' | 'dca' | 'rebalance';
    tier?: number;
    inject_cashflow?: boolean;
    reason?: string;
    source_label?: string;
  }) {
    const snap = await fetchSnapshot();
    const st = loadLocalState(snap);
    if (payload.source === 'dca' && payload.inject_cashflow && payload.side === 'buy') {
      st.cash = Number((st.cash + payload.amount_usd).toFixed(2));
      st.etf_sleeve_capital_usd = Number((st.etf_sleeve_capital_usd + payload.amount_usd).toFixed(2));
      saveLocalState(st);
    }
    const res = await this.submitEtfSleeveOrder({
      symbol: payload.symbol,
      side: payload.side,
      amount_usd: payload.amount_usd,
      bucket_override: payload.bucket,
      reason: payload.reason,
    } as any);
    const st2 = loadLocalState(snap);
    if (payload.source === 'pyramid' && payload.tier !== undefined) {
      st2.plan.pyramid.tiers = (st2.plan.pyramid.tiers || []).map((t: any) =>
        Number(t.tier) === Number(payload.tier) ? { ...t, executed: true } : t,
      );
      saveLocalState(st2);
    } else if (payload.source === 'dca') {
      st2.plan.dca.last_dca_month = new Date().toISOString().slice(0, 7);
      saveLocalState(st2);
    }
    return { order: res.order, status: buildStatusView(snap, st2) };
  },

  async resetEtfLedger() {
    const snap = await fetchSnapshot();
    const st = loadLocalState(snap);
    st.positions = {};
    st.cash = st.etf_sleeve_capital_usd;
    st.orders = [];
    saveLocalState(st);
    return { reset: true, status: buildStatusView(snap, st) };
  },

  async autoExecuteEtf(_payload?: {
    sync_to_alpaca?: boolean;
    sides?: ('buy' | 'sell')[];
    reset_ledger_first?: boolean;
  }) {
    const snap = await fetchSnapshot();
    const st = loadLocalState(snap);
    return { executed: [], skipped: [], status: buildStatusView(snap, st) };
  },
};
