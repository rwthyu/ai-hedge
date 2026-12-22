# region imports
from AlgorithmImports import *
# endregion

from collections import deque
from datetime import timedelta
import numpy as np
import pandas as pd


class ThreeTrackChampionSurvivorshipFree(QCAlgorithm):
    """
    US Swing Quant Studio — 三轨冠军策略（QuantConnect 无幸存者偏差 2008–2026 回测版）
    -----------------------------------------------------------------------------
    特点：
    1. 真正零幸存者偏差：每日动态筛选全美股（含历史上已退市/破产/被并购标的），
       严格执行 L0 门槛（股价 >= $10、日均成交额 >= $50M、总市值 >= $5B）。
    2. 严格因果无未来函数：所有指标、月线/周线 MACD、买点与退出均仅用已收盘数据。
    3. 完整还原核心三轨 + 5 层风控：
       - L1: 严格 3 档宏观牛熊（SPY MA50/MA200）+ 分轨自动路由（Bull: Base+B1+O1, Neu: B1+O1, Bear: O1）
       - L2: 严格因果月线/周线 MACD (12, 26, 9)（默认 monthly，可一键改 weekly 对照）
       - L3: Base(金叉/过热回踩) + B1(布林收口突破) + O1(OBOS超卖·0.6x保守首仓)
       - L4: 三重约束仓位 + 单行业硬上限(≤2只 & ≤30%) + 1日平仓冷却 + 2×ATR止损/+2R保本/MA20<MA50死叉
       - 闲置现金自动停泊 SHY（真实短债 ETF）
    4. 回测结束自动打印 Base / B1 / O1 拆轨归因与最大连续亏损笔数。
    """

    # ===================== 可一键调节的对照实验参数 =====================
    START_YEAR = 2008
    END_YEAR = 2026
    INITIAL_CASH = 100_000.0

    MACRO_MACD_TF = "monthly"       # "monthly" (推荐) 或 "weekly" (对照)
    COST_BPS_ONE_SIDE = 6.0         # 单边 6 bps = 双边 12 bps（压测可改为 15.0 即双边 30 bps）
    ENABLE_SECTOR_CAP = True        # 单行业硬上限开关（≤2只 & ≤30%）
    MAX_SECTOR_PCT = 0.30
    MAX_PER_SECTOR = 2
    O1_SIZE_SCALE = 0.60            # O1 超卖保守首仓（对照原版可改为 1.0）
    REQUIRE_MA50_GT_MA200 = True    # 个股 Stage-2 多头排列硬门槛（MA50 > MA200 & Close > MA200）
    RS_TOP_PCT = 0.15               # 仅取全池 6 个月相对强弱 RS 前 15% 真龙头（1.0 关闭）
    STOP_ATR_MULT = 3.0             # 初始止损放宽至 3×ATR（原 2×ATR）
    ENABLE_BE_STOP = False          # 关闭过早 +2R 硬保本止损，保留 MA20<MA50 趋势离场
    MAX_OPEN_POSITIONS = 6
    ALLOW_BEAR_O1 = True            # 熊市是否放行 O1（可改为 False 对照）
    IDLE_MODE = "spy_bull_only"     # "spy_bull_only" (SPY>MA200停泊SPY，熊市切SHY) | "shy" | "none"
    # ====================================================================

    def Initialize(self):
        self.SetStartDate(self.START_YEAR, 1, 1)
        self.SetEndDate(self.END_YEAR, 12, 17)
        self.SetCash(self.INITIAL_CASH)

        # 使用前复权价格，避免拆股造成假信号；真实退市由 LEAN 自动触发平仓
        self.UniverseSettings.Resolution = Resolution.Daily
        self.UniverseSettings.DataNormalizationMode = DataNormalizationMode.Adjusted
        self.UniverseSettings.MinimumTimeInUniverse = timedelta(days=5)

        # 统一设定滑点/手续费模型（含佣金与冲击成本近似）
        self.SetSecurityInitializer(self._custom_security_initializer)

        self.spy = self.AddEquity("SPY", Resolution.Daily).Symbol
        self.shy = self.AddEquity("SHY", Resolution.Daily).Symbol
        self.SetBenchmark(self.spy)

        # 动态全美股池（自动包含历史退市股票）
        self.AddUniverse(self._select_coarse, self._select_fine)

        # 内存状态：每只股票维护滚动日线缓冲，避免每天重复拉全量 History
        self.bars: dict[Symbol, deque] = {}
        self.sector_map: dict[Symbol, int] = {}
        self.pending_oh_gc: dict[Symbol, int] = {}   # 过热金叉发生的 bar 序号
        self.bar_counter: dict[Symbol, int] = {}

        # 持仓元数据（止损价、1R、轨道、是否已上穿 MA50）
        self.pos_meta: dict[Symbol, dict] = {}
        self.close_cooldown_until: dict[Symbol, object] = {}

        # 拆轨统计
        self.closed_trades: list[dict] = []

        # 预热 SPY 260 个交易日用于 MA50/MA200/RS6M
        self._warmup_symbol(self.spy, 260)

        # 每个交易日收盘前 10 分钟执行完整 L1–L4 巡检与下单
        self.Schedule.On(
            self.DateRules.EveryDay(self.spy),
            self.TimeRules.BeforeMarketClose(self.spy, 10),
            self._rebalance_daily,
        )

    def _custom_security_initializer(self, security):
        security.SetSlippageModel(ConstantSlippageModel(self.COST_BPS_ONE_SIDE / 10_000.0))
        security.SetFeeModel(ConstantFeeModel(0.0))  # 成本统一合并在双边滑点 bps 中，便于对照 12 vs 30 bps

    # --------------------- L0：无幸存者偏差动态选股池 ---------------------
    def _select_coarse(self, coarse):
        filtered = [
            c for c in coarse
            if c.HasFundamentalData
            and c.Price >= 10.0
            and c.DollarVolume >= 50_000_000
            and c.Symbol not in (self.spy, self.shy)
        ]
        # 按成交额降序取前 250 只进入 Fine 层，兼顾回测速度与全市场流动性覆盖
        filtered.sort(key=lambda c: c.DollarVolume, reverse=True)
        return [c.Symbol for c in filtered[:250]]

    def _select_fine(self, fine):
        qualified = []
        for f in fine:
            mcap = float(f.MarketCap or 0.0)
            if mcap < 5_000_000_000:
                continue
            sec_code = int(f.AssetClassification.MorningstarSectorCode or 0)
            self.sector_map[f.Symbol] = sec_code
            qualified.append((f.Symbol, mcap))

        # 覆盖前 150 只 >=$5B 且 ADV>=$50M 的高流动性美股（实时动态变化，含历史明星退市股）
        qualified.sort(key=lambda x: x[1], reverse=True)
        return [sym for sym, _ in qualified[:150]]

    def OnSecuritiesChanged(self, changes):
        for sec in changes.AddedSecurities:
            sym = sec.Symbol
            if sym in (self.spy, self.shy):
                continue
            if sym not in self.bars:
                self._warmup_symbol(sym, 650)

        # 退市或移出池子时，如果仍持有且已不可交易，清理元数据
        for sec in changes.RemovedSecurities:
            sym = sec.Symbol
            if sym in self.pos_meta and not self.Portfolio[sym].Invested:
                self.pos_meta.pop(sym, None)

    def _warmup_symbol(self, sym: Symbol, lookback: int):
        try:
            hist = self.History(sym, lookback, Resolution.Daily)
            if hist is None or hist.empty:
                return
            if isinstance(hist.index, pd.MultiIndex):
                hist = hist.droplevel(0)
            buf = deque(maxlen=700)
            for dt, row in hist.iterrows():
                buf.append((
                    pd.Timestamp(dt).tz_localize(None),
                    float(row["open"]),
                    float(row["high"]),
                    float(row["low"]),
                    float(row["close"]),
                    float(row["volume"]),
                ))
            self.bars[sym] = buf
            self.bar_counter[sym] = len(buf)
        except Exception:
            pass

    def OnData(self, slice: Slice):
        # O(1) 追加每日已收盘 K 线（含退市警告日志）
        for sym, delist in slice.Delistings.items():
            if delist.Type == DelistingType.Delisted and sym in self.pos_meta:
                self._record_close(sym, float(self.Portfolio[sym].Price), "delisted")

        for sym, bar in slice.Bars.items():
            if sym not in self.bars:
                self.bars[sym] = deque(maxlen=700)
                self.bar_counter[sym] = 0
            dt = pd.Timestamp(bar.EndTime).tz_localize(None)
            buf = self.bars[sym]
            if not buf or buf[-1][0] != dt:
                buf.append((dt, float(bar.Open), float(bar.High), float(bar.Low), float(bar.Close), float(bar.Volume)))
                self.bar_counter[sym] = self.bar_counter.get(sym, 0) + 1

    # --------------------- 核心每日 L1–L4 主循环 ---------------------
    def _rebalance_daily(self):
        if self.IsWarmingUp:
            return
        spy_buf = self.bars.get(self.spy)
        if not spy_buf or len(spy_buf) < 210:
            return

        spy_closes = np.array([b[4] for b in spy_buf], dtype=float)
        spy_c = float(spy_closes[-1])
        spy_ma50 = float(np.mean(spy_closes[-50:]))
        spy_ma200 = float(np.mean(spy_closes[-200:]))
        spy_ret126 = (spy_c / float(spy_closes[-127]) - 1.0) if len(spy_closes) >= 127 else 0.0

        # L1: 严格 3 档宏观牛熊 + 分轨路由
        if spy_c > spy_ma50 and spy_ma50 >= spy_ma200:
            regime, regime_scale, allow_m4 = "bull", 1.0, True
            allowed_tracks = {"Base", "B1", "O1"}
            exp_cap = 0.90
            slot_cap = self.MAX_OPEN_POSITIONS
        elif spy_c <= spy_ma200:
            regime, regime_scale, allow_m4 = "bear", 0.5, False
            allowed_tracks = {"O1"} if self.ALLOW_BEAR_O1 else set()
            exp_cap = 0.50
            slot_cap = min(4, self.MAX_OPEN_POSITIONS)
        else:
            regime, regime_scale, allow_m4 = "neutral", 0.75, False
            allowed_tracks = {"B1", "O1"}
            exp_cap = 0.70
            slot_cap = min(5, self.MAX_OPEN_POSITIONS)

        # 1) 管理现有个股持仓（硬止损 / +2R 保本 / MA20<MA50 死叉离场）
        for sym in list(self.pos_meta.keys()):
            if not self.Portfolio[sym].Invested:
                self.pos_meta.pop(sym, None)
                continue
            buf = self.bars.get(sym)
            if not buf or len(buf) < 55:
                continue
            _, o_v, h_v, l_v, c_v, _ = buf[-1]
            closes = np.array([b[4] for b in buf], dtype=float)
            ma20_v = float(np.mean(closes[-20:]))
            ma50_v = float(np.mean(closes[-50:]))

            meta = self.pos_meta[sym]
            if ma20_v > ma50_v:
                meta["ever_ma20_gt_ma50"] = True

            cur_stop = meta["stop"]
            if l_v <= cur_stop:
                self.Liquidate(sym, tag="StopExit")
                self._record_close(sym, min(o_v, cur_stop), "stop")
                continue

            if self.ENABLE_BE_STOP and h_v >= meta["entry_price"] + 2.0 * meta["one_r"] and cur_stop < meta["entry_price"]:
                meta["stop"] = meta["entry_price"]

            if meta["ever_ma20_gt_ma50"] and ma20_v < ma50_v:
                self.Liquidate(sym, tag="MA20_50_CrossExit")
                self._record_close(sym, c_v, "ma_cross")

        # 2) 扫描三轨买点候选
        open_stock_syms = [
            s for s in self.pos_meta.keys() if self.Portfolio[s].Invested
        ]
        equity = float(self.Portfolio.TotalPortfolioValue)
        invested_stocks = sum(float(self.Portfolio[s].HoldingsValue) for s in open_stock_syms)

        if len(open_stock_syms) < slot_cap and allowed_tracks:
            # 横截面 6M RS 前 RS_TOP_PCT 阈值（严格因果）
            rs_cutoff = -1e9
            if 0.0 < self.RS_TOP_PCT < 1.0:
                valid_rs = []
                for sym in list(self.ActiveSecurities.Keys):
                    if sym in (self.spy, self.shy):
                        continue
                    buf = self.bars.get(sym)
                    if not buf or len(buf) < 200:
                        continue
                    closes_tmp = np.array([b[4] for b in buf], dtype=float)
                    vols_tmp = np.array([b[5] for b in buf], dtype=float)
                    if closes_tmp[-1] >= 10.0 and float(np.mean(closes_tmp[-20:] * vols_tmp[-20:])) >= 50_000_000.0:
                        valid_rs.append((float(closes_tmp[-1]) / float(closes_tmp[-127]) - 1.0) - spy_ret126)
                if len(valid_rs) >= 20:
                    rs_cutoff = float(np.quantile(valid_rs, 1.0 - self.RS_TOP_PCT))

            candidates = []
            for sym in list(self.ActiveSecurities.Keys):
                if sym in (self.spy, self.shy) or sym in open_stock_syms:
                    continue
                if not self.Securities[sym].IsTradable:
                    continue
                # 冷却期检查
                cd = self.close_cooldown_until.get(sym)
                if cd is not None and self.Time.date() <= cd:
                    continue
                buf = self.bars.get(sym)
                if not buf or len(buf) < 400:
                    continue
                cand = self._evaluate_symbol(sym, buf, spy_ret126, allow_m4, allowed_tracks, rs_cutoff=rs_cutoff)
                if cand is not None:
                    candidates.append(cand)

            # 优先级：过热回踩 > B1 > O1 > 首次金叉，其次 A_M3 优先 + RS6M 降序
            candidates.sort(key=lambda x: (x["prio"], 0 if x["grade"] == "A_M3" else 1, -x["rs6m"]))

            for c in candidates:
                if len(open_stock_syms) >= slot_cap:
                    break
                sym = c["symbol"]
                px = c["close"]
                one_r = c["one_r"]
                rem_exp = max(0.0, equity * exp_cap - invested_stocks)
                base_qty = min(
                    (equity * 0.01) / one_r,
                    (equity * 0.15) / px,
                    rem_exp / px,
                )
                qty = int(base_qty * c["size_scale"] * regime_scale)
                cost = qty * px
                if qty <= 0 or cost < 500.0:
                    continue

                # 闸门 5：单行业硬上限（≤2 只 & ≤30%）
                if self.ENABLE_SECTOR_CAP:
                    sec = self.sector_map.get(sym, 0)
                    if sec > 0:
                        sec_cnt = sum(1 for s in open_stock_syms if self.sector_map.get(s, 0) == sec)
                        sec_val = sum(
                            float(self.Portfolio[s].HoldingsValue)
                            for s in open_stock_syms
                            if self.sector_map.get(s, 0) == sec
                        )
                        if sec_cnt + 1 > self.MAX_PER_SECTOR or (sec_val + cost) / max(equity, 1.0) > self.MAX_SECTOR_PCT:
                            continue

                # 若现金不足且持有闲置 ETF（SPY/SHY），先卖出对应份额腾出现金（严禁融资）
                free_cash = float(self.Portfolio.Cash)
                for idle_sym in (self.spy, self.shy):
                    if cost > free_cash and self.Portfolio[idle_sym].Invested:
                        idle_px = float(self.Securities[idle_sym].Price)
                        if idle_px > 0:
                            need_qty = int(np.ceil((cost - free_cash + 500.0) / idle_px))
                            sell_qty = min(need_qty, int(self.Portfolio[idle_sym].Quantity))
                            if sell_qty > 0:
                                self.MarketOrder(idle_sym, -sell_qty, tag=f"Redeem_{idle_sym.Value}")
                                free_cash += sell_qty * idle_px

                if cost > free_cash:
                    continue

                self.MarketOrder(sym, qty, tag=f"Entry_{c['track']}")
                self.pos_meta[sym] = {
                    "track": c["track"],
                    "entry_price": px,
                    "stop": c["stop"],
                    "one_r": one_r,
                    "qty": qty,
                    "ever_ma20_gt_ma50": c["ma20_gt_ma50"],
                }
                open_stock_syms.append(sym)
                invested_stocks += cost

        # 3) 闲置资金自动停泊：spy_bull_only 模式下 SPY>MA200 停泊 SPY，熊市自动切回 SHY（保留 2% 现金缓冲）
        if self.IDLE_MODE in ("spy_bull_only", "shy"):
            target_idle = self.spy if (self.IDLE_MODE == "spy_bull_only" and spy_c > spy_ma200) else self.shy
            other_idle = self.shy if target_idle == self.spy else self.spy
            if self.Portfolio[other_idle].Invested:
                self.Liquidate(other_idle, tag=f"RotateIdle_{target_idle.Value}")
            if self.Securities[target_idle].IsTradable:
                idle_px = float(self.Securities[target_idle].Price)
                free_cash = float(self.Portfolio.Cash)
                buffer_cash = equity * 0.02
                if idle_px > 0 and free_cash > buffer_cash + 2000.0:
                    buy_qty = int((free_cash - buffer_cash) / idle_px)
                    if buy_qty > 0:
                        self.MarketOrder(target_idle, buy_qty, tag=f"Park_{target_idle.Value}")

    # --------------------- L2 + L3 严格因果信号计算 ---------------------
    def _evaluate_symbol(self, sym: Symbol, buf: deque, spy_ret126: float, allow_m4: bool, allowed_tracks: set, rs_cutoff: float = -1e9):
        dates = [b[0] for b in buf]
        highs = np.array([b[2] for b in buf], dtype=float)
        lows = np.array([b[3] for b in buf], dtype=float)
        closes = np.array([b[4] for b in buf], dtype=float)
        vols = np.array([b[5] for b in buf], dtype=float)

        c_now = float(closes[-1])
        adv = float(np.mean(closes[-20:] * vols[-20:]))
        if c_now < 10.0 or adv < 50_000_000.0:
            return None

        ma50_check = float(np.mean(closes[-50:]))
        ma200_check = float(np.mean(closes[-200:]))
        if self.REQUIRE_MA50_GT_MA200 and not (ma50_check > ma200_check and c_now > ma200_check):
            return None

        ret126_check = (c_now / float(closes[-127]) - 1.0) if len(closes) >= 127 else 0.0
        if (ret126_check - spy_ret126) < rs_cutoff:
            return None

        # L2: 严格因果月线或周线 MACD (12, 26, 9)
        s_close = pd.Series(closes, index=pd.DatetimeIndex(dates))
        if self.MACRO_MACD_TF == "weekly":
            p_close = s_close.resample("W-FRI").last().dropna()
            if len(p_close) > 0 and dates[-1].weekday() < 4:
                p_close = p_close.iloc[:-1]
            min_periods = 35
        else:
            p_close = s_close.resample("ME").last().dropna()
            if len(p_close) > 0 and p_close.index[-1].year == dates[-1].year and p_close.index[-1].month == dates[-1].month and dates[-1].day < 28:
                p_close = p_close.iloc[:-1]
            min_periods = 28

        if len(p_close) < min_periods:
            return None

        ema12 = p_close.ewm(span=12, adjust=False).mean()
        ema26 = p_close.ewm(span=26, adjust=False).mean()
        dif = ema12 - ema26
        dea = dif.ewm(span=9, adjust=False).mean()
        hist = dif - dea
        dif_v, dea_v = float(dif.iloc[-1]), float(dea.iloc[-1])
        hist_v, prev_hist = float(hist.iloc[-1]), float(hist.iloc[-2])

        is_m3 = (dif_v > dea_v) or (dif_v > 0.0 and hist_v > prev_hist)
        is_m4 = (dif_v > dea_v) or (hist_v > prev_hist)
        if not (is_m3 or (allow_m4 and is_m4)):
            return None
        grade = "A_M3" if is_m3 else "B_M4"

        # 常用日线均线、RSI、ATR、量比
        ma10_now = float(np.mean(closes[-10:]))
        ma20_now = float(np.mean(closes[-20:]))
        ma50_now = float(np.mean(closes[-50:]))
        ma20_prev = float(np.mean(closes[-21:-1]))
        ma50_prev = float(np.mean(closes[-51:-1]))

        if ma20_now < ma50_now:
            self.pending_oh_gc[sym] = -999

        dist20 = c_now / max(ma20_now, 1e-6) - 1.0
        vol_ratio = float(vols[-1] / max(float(np.mean(vols[-20:])), 1.0))

        # RSI(14)
        deltas = np.diff(closes[-40:])
        gains = np.where(deltas > 0, deltas, 0.0)
        losses = np.where(deltas < 0, -deltas, 0.0)
        avg_g = pd.Series(gains).ewm(alpha=1.0 / 14.0, adjust=False).mean().iloc[-1]
        avg_l = pd.Series(losses).ewm(alpha=1.0 / 14.0, adjust=False).mean().iloc[-1]
        rsi14 = float(100.0 - 100.0 / (1.0 + avg_g / avg_l)) if avg_l > 1e-9 else 100.0

        # ATR(14)
        tr = np.maximum(
            highs[-30:] - lows[-30:],
            np.maximum(np.abs(highs[-30:] - closes[-31:-1]), np.abs(lows[-30:] - closes[-31:-1])),
        )
        atr14 = max(float(pd.Series(tr).ewm(alpha=1.0 / 14.0, adjust=False).mean().iloc[-1]), c_now * 0.005)

        cur_idx = self.bar_counter.get(sym, len(buf))
        is_gc = (ma20_prev <= ma50_prev) and (ma20_now > ma50_now) and (c_now > ma20_now)
        if is_gc and (dist20 > 0.08 or rsi14 >= 78.0):
            self.pending_oh_gc[sym] = cur_idx

        track = None
        size_scale = 1.0
        prio = 9

        # 轨 1B：过热回踩（Base）
        oh_idx = self.pending_oh_gc.get(sym, -999)
        if "Base" in allowed_tracks and 0 < cur_idx - oh_idx <= 35:
            if ma20_now > ma50_now and float(lows[-1]) <= ma20_now * 1.02 and c_now > ma20_now and dist20 <= 0.05 and rsi14 <= 68.0:
                track, size_scale, prio = "Base", 1.0, 0
                self.pending_oh_gc[sym] = -999

        # 轨 2：布林收口突破 20 日新高（B1）
        if track is None and "B1" in allowed_tracks and grade == "A_M3" and c_now > ma50_now and len(closes) >= 150:
            c_tail = pd.Series(closes[-160:])
            m20_s = c_tail.rolling(20).mean()
            bb_w = (4.0 * c_tail.rolling(20).std()) / m20_s.replace(0.0, np.nan)
            bb_q40 = float(bb_w.tail(120).quantile(0.40))
            prev_h20 = float(np.max(highs[-21:-1]))
            if float(bb_w.iloc[-1]) <= bb_q40 and c_now > prev_h20 and vol_ratio >= 1.2 and dist20 <= 0.07:
                track, size_scale, prio = "B1", 1.0, 1

        # 轨 3：OBOS 超卖反弹（O1 · 保守首仓）
        if track is None and "O1" in allowed_tracks and grade == "A_M3" and len(closes) >= 70:
            c_s = pd.Series(closes[-80:])
            h_s = pd.Series(highs[-80:])
            l_s = pd.Series(lows[-80:])
            low55 = l_s.rolling(55, min_periods=1).min()
            high55 = h_s.rolling(55, min_periods=1).max()
            pos55 = (100.0 * (c_s - low55) / (high55 - low55).replace(0.0, np.nan)).fillna(50.0)
            obos = pos55.ewm(alpha=1.0 / 3.0, adjust=False).mean()
            if float(obos.iloc[-1]) > 20.0 and float(obos.iloc[-2]) <= 20.0 and c_now > ma10_now:
                track, size_scale, prio = "O1", self.O1_SIZE_SCALE, 2

        # 轨 1A：首次金叉（Base）
        if track is None and "Base" in allowed_tracks and is_gc and vol_ratio >= 0.8:
            if dist20 <= 0.05 and rsi14 < 72.0:
                track, size_scale, prio = "Base", 1.0, 3
            elif dist20 <= 0.08 and rsi14 < 78.0:
                track, size_scale, prio = "Base", 0.5, 3

        if track is None:
            return None

        init_stop = max(0.01, c_now - self.STOP_ATR_MULT * atr14)
        ret126 = (c_now / float(closes[-127]) - 1.0) if len(closes) >= 127 else 0.0
        return {
            "symbol": sym,
            "track": track,
            "prio": prio,
            "grade": grade,
            "rs6m": ret126 - spy_ret126,
            "close": c_now,
            "stop": init_stop,
            "one_r": max(c_now - init_stop, 0.01),
            "size_scale": size_scale,
            "ma20_gt_ma50": bool(ma20_now > ma50_now),
        }

    def _record_close(self, sym: Symbol, exit_price: float, reason: str):
        meta = self.pos_meta.pop(sym, None)
        self.close_cooldown_until[sym] = self.Time.date()
        if not meta:
            return
        pnl = (exit_price - meta["entry_price"]) * meta["qty"]
        r_mult = (exit_price - meta["entry_price"]) / max(meta["one_r"], 0.01)
        self.closed_trades.append({
            "symbol": str(sym.Value),
            "track": meta["track"],
            "pnl": pnl,
            "r_mult": r_mult,
            "reason": reason,
        })

    def OnEndOfAlgorithm(self):
        # 打印拆轨归因与最大连续亏损统计
        max_cl, cur_cl = 0, 0
        for t in self.closed_trades:
            if t["pnl"] < 0:
                cur_cl += 1
                max_cl = max(max_cl, cur_cl)
            else:
                cur_cl = 0

        self.Log("=" * 64)
        self.Log(f"[AUDIT] Total Closed Trades: {len(self.closed_trades)} | Max Consecutive Losses: {max_cl}")
        for tr in ("Base", "B1", "O1"):
            sub = [t for t in self.closed_trades if t["track"] == tr]
            wins = [t["pnl"] for t in sub if t["pnl"] > 0]
            losses = [abs(t["pnl"]) for t in sub if t["pnl"] < 0]
            wr = (len(wins) / len(sub) * 100.0) if sub else 0.0
            pf = (sum(wins) / sum(losses)) if losses else (9.99 if wins else 0.0)
            net = sum(t["pnl"] for t in sub)
            avg_r = float(np.mean([t["r_mult"] for t in sub])) if sub else 0.0
            self.Log(f"[TRACK {tr:4s}] trades={len(sub):3d} | WR={wr:4.1f}% | PF={pf:4.2f} | AvgR={avg_r:+5.2f} | NetPnL=${net:+10,.0f}")
        delisted_cnt = sum(1 for t in self.closed_trades if t["reason"] == "delisted")
        self.Log(f"[DELISTED] Positions hit by real delisting events: {delisted_cnt}")
        self.Log("=" * 64)
