export interface RuleCondition {
  left: string;
  op: '>' | '<' | '>=' | '<=' | '==' | 'between' | 'cross_above' | 'cross_below';
  right: string | number | number[];
}

export interface DynamicRuleDefinition {
  id: string;
  name: string;
  enabled: boolean;
  stage: 'screening' | 'position_management';
  conditions: RuleCondition[];
  action: 'extend_hold' | 'evaluate_pullback_probability' | 'boost_score' | 'block_entry' | 'exit_position';
}

export interface StrategyConfig {
  universe: {
    stocks: string[];
    etfs: string[];
    benchmark: string;
  };
  liquidity_filters: {
    min_market_cap_usd: number;
    min_avg_dollar_volume_usd: number;
    min_avg_daily_volume: number;
    min_price_usd: number;
    include_etfs: boolean;
  };
  pattern_matching: {
    window_days: number;
    top_k: number;
    min_separation_days: number;
    cross_symbol_search: boolean;
    use_dtw_rerank: boolean;
    horizons: number[];
    primary_horizon: number;
    min_win_rate: number;
    min_expected_return: number;
    max_avg_drawdown: number;
    slippage_bps: number;
    commission_bps: number;
  };
  indicator_filters: {
    require_above_ema50: boolean;
    ema_fast: number;
    ema_slow: number;
    rsi_min: number;
    rsi_max: number;
    min_adx: number;
    min_volume_ratio: number;
  };
  agent_council: {
    weights: {
      trend_momentum: number;
      value_fundamental: number;
      event_catalyst: number;
      risk_contrarian: number;
    };
    min_composite_score: number;
    min_bullish_agents: number;
    risk_veto_threshold: number;
    earnings_blackout_days: number;
  };
  intraday_timing: {
    timeframe: '15m' | '30m' | '1H';
    entry_modes: ('pullback_ema' | 'breakout_vwap')[];
    atr_period: number;
    initial_stop_mode: 'hybrid_structure_atr' | 'pure_atr';
    min_stop_atr_mult: number;
    max_stop_atr_mult: number;
    breakeven_trigger_r: number;
    scale_out_trigger_r: number;
    scale_out_fraction: number;
    trailing_stop_atr_mult: number;
    dead_money_days: number;
    dead_money_min_r: number;
    max_hold_days: number;
    earnings_exit_days_before: number;
    earnings_protect_min_r: number;
  };
  risk_execution: {
    execution_mode: 'semi_auto' | 'auto';
    broker_mode: 'paper' | 'live';
    stop_order_type: 'stop_market' | 'stop_limit';
    risk_per_trade_pct: number;
    max_position_pct: number;
    max_total_exposure_pct: number;
    allow_exceed_exposure_override: boolean;
    max_open_positions: number;
    daily_loss_circuit_breaker: number;
    portfolio_drawdown_breaker: number;
    drawdown_tighten_atr_mult: number;
  };
  dynamic_rules: {
    pyramiding: {
      enabled: boolean;
      min_unrealized_r: number;
      max_adds_per_position: number;
      max_add_fraction_of_base: number;
      min_add_probability: number;
      min_historical_samples: number;
    };
    rules: DynamicRuleDefinition[];
  };
  champion_tracks?: {
    enabled_tracks: ('Base' | 'B1' | 'O1')[];
    enforce_macro_track_gating: boolean;
    macro_macd_timeframe?: 'monthly' | 'weekly';
    min_pattern_winrate_score?: number;
    enable_breakeven_stop?: boolean;
    enable_partial_tp?: boolean;
    partial_tp_trigger_r?: number;
    partial_tp_fraction?: number;
    partial_tp_move_be?: boolean;
  };
}

export interface AgentVerdict {
  agent_name: 'trend_momentum' | 'value_fundamental' | 'event_catalyst' | 'risk_contrarian';
  score: number;
  stance: 'bullish' | 'neutral' | 'bearish';
  confidence: number;
  reasoning: string;
  key_signals: string[];
  key_risks: string[];
  veto: boolean;
  fallback_used: boolean;
}

export interface CouncilDecision {
  symbol: string;
  asset_type: 'stock' | 'etf';
  as_of: string;
  verdicts: AgentVerdict[];
  composite_score: number;
  bullish_count: number;
  bearish_count: number;
  consensus_label: string;
  approved: boolean;
  veto_reason?: string | null;
  news_events: { title: string; publisher: string; published_at: string; sentiment_hint: string }[];
}

export interface PullbackReport {
  symbol: string;
  as_of: string;
  in_bullish_alignment: boolean;
  dist_to_ma20_pct: number;
  sample_count: number;
  add_probability_base: number;
  take_profit_probability_base: number;
  add_probability_adjusted: number;
  take_profit_probability_adjusted: number;
  add_ci_low: number;
  add_ci_high: number;
  tp_ci_low: number;
  tp_ci_high: number;
  recommendation: string;
  rationale: string;
}

async function req<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || res.statusText);
  }
  return res.json();
}

export const api = {
  getConfig: () => req<StrategyConfig>('/api/config'),
  updateConfig: (cfg: StrategyConfig) =>
    req<StrategyConfig>('/api/config', { method: 'PUT', body: JSON.stringify(cfg) }),
  triggerScan: () => req<any>('/api/runs/scan', { method: 'POST' }),
  getLatestRun: () => req<{ run: any }>('/api/runs/latest'),
  triggerBacktest: (testBars = 252) =>
    req<any>(`/api/runs/backtest?test_bars=${testBars}`, { method: 'POST' }),
  getLatestBacktest: () => req<{ backtest: any }>('/api/runs/backtest/latest'),
  getSimilarity: (symbol: string) => req<any>(`/api/similarity/${symbol}`),
  getLatestAgents: () => req<{ run_id: string | null; council: CouncilDecision[] }>('/api/agents/latest'),
  getCachedAgentScore: (symbol: string) =>
    req<{ cached: boolean; source?: string | null; decision: CouncilDecision | null }>(
      `/api/agents/cached/${encodeURIComponent(symbol)}`,
    ),
  evaluateStockAgents: (symbol: string, forceRefresh = false) =>
    req<{
      decision: CouncilDecision;
      metadata: any;
      technical: any;
      liquidity: any;
      pattern_win_rate_10d: number;
      pattern_passed: boolean;
    }>(`/api/agents/evaluate/${encodeURIComponent(symbol)}?force_refresh=${forceRefresh}`, { method: 'POST' }),
  getPlugins: () => req<{ plugins: any[] }>('/api/rules/plugins'),
  evaluatePullback: (symbol: string) =>
    req<any>(`/api/rules/evaluate-pullback/${symbol}`, { method: 'POST' }),
  getWatchlist: () => req<any>('/api/execution/watchlist'),
  getPortfolioCurve: (period: string = 'auto') =>
    req<any>(`/api/execution/portfolio-curve?period=${encodeURIComponent(period)}`),
  syncAlpaca: () => req<any>('/api/execution/sync-alpaca', { method: 'POST' }),
  runLifecycleCheck: () => req<any>('/api/execution/run-lifecycle', { method: 'POST' }),
  approveSignal: (id: string) => req<any>(`/api/execution/approve/${id}`, { method: 'POST' }),
  rejectSignal: (id: string) => req<any>(`/api/execution/reject/${id}`, { method: 'POST' }),
  closePosition: (symbol: string, qty?: number) =>
    req<any>(`/api/execution/positions/${symbol}/close`, {
      method: 'POST',
      body: JSON.stringify({ qty }),
    }),
  pyramidAdd: (symbol: string) =>
    req<any>(`/api/execution/positions/${symbol}/pyramid-add`, {
      method: 'POST',
      body: JSON.stringify({}),
    }),
  getRiskStatus: () => req<any>('/api/risk/status'),
  toggleCircuitBreaker: (halted: boolean) =>
    req<any>('/api/risk/circuit-breaker', { method: 'POST', body: JSON.stringify({ halted }) }),
  flattenAll: () => req<any>('/api/risk/flatten-all', { method: 'POST' }),
  getMarketIndices: (interval: string = '1D', refresh = false) =>
    req<{ indices: any[] }>(
      `/api/market/indices?interval=${encodeURIComponent(interval)}&refresh=${refresh}`,
    ),
  getMarketCandles: (symbol: string, interval: string = '1D', refresh = false) =>
    req<any>(
      `/api/market/candles/${encodeURIComponent(symbol)}?interval=${encodeURIComponent(interval)}&refresh=${refresh}`,
    ),
  getMarketNews: (symbol: string, refresh = false) =>
    req<{ symbol: string; items: any[]; cached_at: string }>(
      `/api/market/news/${encodeURIComponent(symbol)}?refresh=${refresh}`,
    ),
  getMarketForum: (symbol: string, refresh = false, sort: 'hot' | 'new' = 'hot') =>
    req<{ symbol: string; sort?: string; max_age_days?: number; items: any[]; cached_at: string }>(
      `/api/market/forum/${encodeURIComponent(symbol)}?refresh=${refresh}&sort=${sort}`,
    ),
  searchTickers: (q: string) =>
    req<{ results: { symbol: string; name: string; asset_type: 'stock' | 'etf'; sector: string }[] }>(
      `/api/market/search?q=${encodeURIComponent(q)}`,
    ),
  getPoolMetadata: () =>
    req<{
      items: Record<
        string,
        { symbol: string; name: string; sector: string; asset_type: string; category: string }
      >;
    }>('/api/market/pool-meta'),
  setPoolCategory: (symbol: string, category: string) =>
    req<{ symbol: string; category: string }>('/api/market/pool-category', {
      method: 'PUT',
      body: JSON.stringify({ symbol, category }),
    }),
  getEtfSleeveStatus: (forceRefresh = false) =>
    req<any>(forceRefresh ? '/api/etf-sleeve/status?force_refresh=true' : '/api/etf-sleeve/status'),
  updateEtfSleeveConfig: (payload: any) =>
    req<any>('/api/etf-sleeve/config', { method: 'PUT', body: JSON.stringify(payload) }),
  submitEtfSleeveOrder: (payload: {
    symbol: string;
    side: 'buy' | 'sell';
    amount_usd?: number;
    qty?: number;
    bucket_override?: 'defensive' | 'equity_broad';
    reason?: string;
  }) => req<any>('/api/etf-sleeve/order', { method: 'POST', body: JSON.stringify(payload) }),
  updateEtfSleevePlan: (payload: {
    strategy_mode?: 'strategy_a' | 'strategy_b' | 'strategy_c';
    pyramid?: any;
    dca?: any;
    reset_anchor_to_live?: boolean;
  }) => req<any>('/api/etf-sleeve/plan', { method: 'PUT', body: JSON.stringify(payload) }),
  executeEtfSuggestion: (payload: {
    symbol: string;
    side: 'buy' | 'sell';
    amount_usd: number;
    bucket: 'defensive' | 'equity_broad';
    source: 'pyramid' | 'dca' | 'rebalance';
    tier?: number;
    inject_cashflow?: boolean;
    reason?: string;
    source_label?: string;
  }) => req<any>('/api/etf-sleeve/execute-suggestion', { method: 'POST', body: JSON.stringify(payload) }),
  autoExecuteEtf: (payload?: {
    sync_to_alpaca?: boolean;
    sides?: ('buy' | 'sell')[];
    reset_ledger_first?: boolean;
  }) => req<any>('/api/etf-sleeve/auto-execute', { method: 'POST', body: JSON.stringify(payload || {}) }),
  resetEtfLedger: () => req<any>('/api/etf-sleeve/reset-ledger', { method: 'POST' }),
  listCustomIndicators: () =>
    req<{ indicators: { id: string; name: string; description: string; code: string; enabled: boolean }[] }>(
      '/api/indicators/custom',
    ),
  saveCustomIndicator: (payload: { id: string; name: string; description: string; code: string; enabled: boolean }) =>
    req<{ indicator: any }>('/api/indicators/custom', { method: 'POST', body: JSON.stringify(payload) }),
  deleteCustomIndicator: (id: string) =>
    req<{ deleted: string }>(`/api/indicators/custom/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  previewCustomIndicator: (payload: { symbol: string; interval: string; indicator_id?: string; code?: string }) =>
    req<any>('/api/indicators/custom/preview', { method: 'POST', body: JSON.stringify(payload) }),
  screenCandidates: (payload: any) =>
    req<any>('/api/candidates/screen', { method: 'POST', body: JSON.stringify(payload) }),
  getLatestCandidates: () => req<{ result: any }>('/api/candidates/latest'),
  getLatestMonthlyTrend: () => req<{ scan: any; universe_sync: any }>('/api/monthly-trend/latest'),
  runMonthlyTrendScan: (payload?: {
    lookback_days?: number;
    allow_m4?: boolean;
    min_market_cap_b?: number;
    min_adv_m?: number;
    min_composite_score?: number;
    auto_sync_pool?: boolean;
  }) => req<any>('/api/monthly-trend/scan', { method: 'POST', body: JSON.stringify(payload || {}) }),
  syncMonthlyTrendUniverse: () => req<any>('/api/monthly-trend/sync-universe', { method: 'POST' }),
  enqueueMonthlyTrendSignal: (symbol: string) =>
    req<any>(`/api/monthly-trend/enqueue-signal/${encodeURIComponent(symbol)}`, { method: 'POST' }),
};
