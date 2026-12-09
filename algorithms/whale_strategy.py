"""
Autonomous Institutional Order Flow & Liquidation Engine (The Brain) - V3 Master.
Top-Class Institutional Strategy Architecture with:
1. Multi-Tier Order Book Imbalance Identification (Micro Top-5, Top-10, VWAP Micro-Price, and Macro-Depth).
2. Real-Time Liquidation Cascade & Stop-Hunt Hunter (Long Flushes & Short Squeezes).
3. Adaptive Institutional Volatility Regimes (Auto-adapts to market conditions).
4. Four Autonomous High-Probability Institutional Trade Models:
   - Model 1: Liquidation Stop-Hunt Flush & Wick Absorption (High-Winrate Counter-Sweep)
   - Model 2: Multi-Tier Imbalance & Tape Momentum Sweep (Trend Expansion)
   - Model 3: Institutional Wall Bounce & Defense (Order Block Anchor)
   - Model 4: Micro-Price Skew & Order Book Absorption
5. Strict Single-Position Execution & Dynamic Protective Safeguards.
"""

from __future__ import annotations
import logging
import time
from typing import Dict, List, Optional, Any, Tuple, Callable
from dataclasses import dataclass, field

from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.liquidity_walls import LiquidityWallDetector, LiquidityWall
from algorithms.aggressive_trades import AggressiveTradeTracker
from algorithms.atr_calculator import ATRCalculator
from algorithms.trend_analyzer import TrendAnalyzer

logger = logging.getLogger("VetegaBot.WhaleStrategy")


@dataclass
class TradeSignal:
    signal_type: str  # 'BUY' or 'SELL'
    symbol: str
    mt5_symbol: str
    price: float
    atr: float
    wall_price: float
    wall_volume: float
    wall_notional: float
    wall_type: str  # 'BID' or 'ASK'
    imbalance_ratio: float
    normalized_imbalance: float
    timestamp: float = field(default_factory=time.time)
    reason: str = ""
    anchored_wall_id: str = ""
    confidence: float = 0.0  # Signal confidence score 0.0 - 1.0
    model: str = "INSTITUTIONAL_CORE"  # Which model generated the signal
    move_scale: float = 1.0  # Estimated potential move scale (1.0 = normal, 1.5-2.5 = major trend)
    target_reach_price: float = 0.0  # Optimal structural market reach (opposing liquidity magnet)
    reach_reason: str = ""
    absorption_extreme_price: float = 0.0  # Extreme low/high wick of V3 Absorption candle for SL anchoring

    def to_dict(self) -> Dict[str, Any]:
        return {
            "signal_type": self.signal_type,
            "symbol": self.symbol,
            "mt5_symbol": self.mt5_symbol,
            "price": self.price,
            "atr": round(self.atr, 2),
            "wall_price": self.wall_price,
            "wall_volume": round(self.wall_volume, 4),
            "wall_notional": round(self.wall_notional, 2),
            "wall_type": self.wall_type,
            "imbalance_ratio": round(self.imbalance_ratio, 2),
            "normalized_imbalance": round(self.normalized_imbalance, 3),
            "timestamp": self.timestamp,
            "reason": self.reason,
            "anchored_wall_id": self.anchored_wall_id,
            "confidence": round(self.confidence, 2),
            "model": self.model,
        }


class WhaleOrderFlowStrategy:
    """
    Unified Autonomous Institutional Master Order Flow Strategy.
    Automatically detects market regime, order book imbalances, liquidation cascades,
    and institutional limit walls to generate precision trading signals.
    """

    def __init__(
        self,
        settings: AppSettings,
        on_signal: Optional[Callable[[TradeSignal], None]] = None,
        on_wall_pulled: Optional[Callable[[LiquidityWall], None]] = None,
        warmup_seconds: float = 0.0,
        min_wall_persistence_s: float = 0.0,
        min_book_updates: int = 1,
    ):
        self.settings = settings
        self.on_signal = on_signal
        self.on_wall_pulled = on_wall_pulled

        # Sub-components
        self.wall_detector = LiquidityWallDetector(
            std_multiplier=settings.whale.wall_std_multiplier,
            min_notional_usd=settings.whale.min_wall_notional_usd,
        )
        self.tape_tracker = AggressiveTradeTracker(
            whale_notional_threshold=settings.whale.aggressive_trade_threshold_usd,
            window_seconds=settings.whale.rolling_window_seconds,
        )
        self.atr_calc = ATRCalculator(
            period=settings.risk.atr_period,
            timeframe=settings.risk.atr_timeframe,
            symbol=settings.exchange.crypto_symbol,
        )

        # State tracking
        self.latest_imbalance: Dict[str, float] = {}
        self.latest_top_imbalance: Dict[str, Any] = {}
        self.active_bid_walls: List[LiquidityWall] = []
        self.active_ask_walls: List[LiquidityWall] = []
        self.last_signal_time: float = 0.0
        self.signal_cooldown_seconds: float = 60.0  # Precision pacing for 10-20 high-conviction trades/day
        self.anchored_walls: Dict[str, LiquidityWall] = {}

        # Tested wall memory: wall_key -> (wall, first_tested_time, tested_mid_price)
        self._tested_bid_walls: Dict[str, Tuple[LiquidityWall, float, float]] = {}
        self._tested_ask_walls: Dict[str, Tuple[LiquidityWall, float, float]] = {}

        # Wall persistence
        self._wall_persistence: Dict[str, float] = {}
        self._MIN_WALL_PERSISTENCE_S: float = min_wall_persistence_s

        # Warmup and stability
        self._strategy_start_time: float = time.time()
        self._WARMUP_SECONDS: float = warmup_seconds
        self._min_book_updates: int = min_book_updates
        self._book_update_count: int = 0

        # High-Speed Liquidation Cascade Tracking
        # Store tuples of: (timestamp, symbol, side, notional_usd, price)
        self._liq_events: List[Tuple[float, str, str, float, float]] = []
        self._recent_long_liq_usd: float = 0.0   # Forced sells dumping price
        self._recent_short_liq_usd: float = 0.0  # Forced buys pumping price
        self._LIQ_WINDOW_S: float = 90.0         # 90s rolling cascade window

    def on_trade(self, trade_data: Dict[str, Any]) -> None:
        """Process incoming market trade."""
        price = float(trade_data.get("price", 0.0))
        volume = float(trade_data.get("volume", 0.0))
        ts = float(trade_data.get("timestamp", time.time()))

        if price <= 0:
            return

        self.atr_calc.update_tick(price=price, volume=volume, timestamp=ts)
        whale_trade = self.tape_tracker.add_trade(trade_data)
        if whale_trade:
            logger.info(
                f"WHALE TRADE DETECTED: {whale_trade.side} {whale_trade.volume:.4f} {whale_trade.symbol} "
                f"@ ${whale_trade.price:,.2f} (${whale_trade.notional:,.0f})"
            )

    def on_liquidation_event(self, liq_data: Dict[str, Any]) -> None:
        """
        Record live liquidation event and update rolling cascade metrics.
        """
        sym = liq_data.get("symbol", self.settings.exchange.crypto_symbol)
        side = liq_data.get("side", "")
        price = float(liq_data.get("price", 0.0))
        notional = float(liq_data.get("notional_usd", 0.0))
        ts = float(liq_data.get("timestamp", time.time()))

        # On Binance Futures:
        # Forced 'SELL' = Long position liquidated (bearish dump flush)
        # Forced 'BUY' = Short position squeezed (bullish spike squeeze)
        is_long_liq = "SELL" in side.upper() or "LONG" in side.upper()
        norm_side = "LONG_LIQ" if is_long_liq else "SHORT_LIQ"

        self._liq_events.append((ts, sym, norm_side, notional, price))
        if norm_side == "LONG_LIQ":
            self._recent_long_liq_usd += notional
        else:
            self._recent_short_liq_usd += notional

        self._prune_liquidation_events()

        logger.info(
            f"⚡ LIQUIDATION INTERCEPTED: {norm_side} ${notional:,.0f} {sym} @ ${price:,.2f} | "
            f"Rolling 90s Flushes: Longs=${self._recent_long_liq_usd:,.0f}, Shorts=${self._recent_short_liq_usd:,.0f}"
        )

    def _prune_liquidation_events(self) -> None:
        """Remove liquidations older than 90 seconds."""
        now = time.time()
        cutoff = now - self._LIQ_WINDOW_S
        while self._liq_events and self._liq_events[0][0] < cutoff:
            _, _, side, notional, _ = self._liq_events.pop(0)
            if side == "LONG_LIQ":
                self._recent_long_liq_usd = max(0.0, self._recent_long_liq_usd - notional)
            else:
                self._recent_short_liq_usd = max(0.0, self._recent_short_liq_usd - notional)

    def get_liquidation_cascade_state(self) -> Dict[str, Any]:
        """
        Evaluate current liquidation cascade conditions.
        Returns cascade intensity and directional bias.
        """
        self._prune_liquidation_events()
        total_liq = self._recent_long_liq_usd + self._recent_short_liq_usd

        # Relative bias between Long flushes and Short squeezes
        if total_liq > 0:
            # Positive = Short Squeeze dominant; Negative = Long Liquidation dump dominant
            bias = (self._recent_short_liq_usd - self._recent_long_liq_usd) / total_liq
        else:
            bias = 0.0

        is_long_flush = self._recent_long_liq_usd >= 25000.0 and bias <= -0.25
        is_short_squeeze = self._recent_short_liq_usd >= 25000.0 and bias >= 0.25

        return {
            "total_usd": total_liq,
            "long_liq_usd": self._recent_long_liq_usd,
            "short_liq_usd": self._recent_short_liq_usd,
            "bias": bias,
            "is_long_flush": is_long_flush,
            "is_short_squeeze": is_short_squeeze,
            "count": len(self._liq_events),
        }

    def _is_wall_persistent(self, wall: LiquidityWall) -> bool:
        """Check if a wall has survived long enough to qualify as institutional."""
        if self._MIN_WALL_PERSISTENCE_S <= 0.0:
            return True
        wk = f"{wall.wall_type}_{round(wall.price, 0)}"
        first_seen = self._wall_persistence.get(wk)
        if first_seen is None:
            return False
        return (time.time() - first_seen) >= self._MIN_WALL_PERSISTENCE_S

    def on_order_book_update(self, book: OrderBook) -> Optional[TradeSignal]:
        """
        Main algorithmic evaluation cycle on every order book tick/snapshot.
        """
        mid = book.mid_price
        if mid <= 0:
            return None

        self._book_update_count += 1
        now = time.time()

        # 1. Compute Resting Imbalances
        # Macro Imbalance (configured depth, default 1%)
        self.latest_imbalance = book.calculate_imbalance(depth_pct=self.settings.whale.imbalance_depth_pct)

        # Micro & Top-Class Imbalance (Top 5, Top 10, Micro-Price)
        self.latest_top_imbalance = book.calculate_top_class_imbalance(
            top_levels=10,
            depth_pct=0.005,  # 0.5% near-depth for crypto
        )

        # 2. Scan Liquidity Walls
        bid_walls, ask_walls, pulled = self.wall_detector.scan(book.bids, book.asks, mid)
        self.active_bid_walls = bid_walls
        self.active_ask_walls = ask_walls

        # Track wall persistence
        current_wall_keys = set()
        for w in (bid_walls + ask_walls):
            wk = f"{w.wall_type}_{round(w.price, 0)}"
            current_wall_keys.add(wk)
            if wk not in self._wall_persistence:
                self._wall_persistence[wk] = now

        stale_keys = [k for k in self._wall_persistence if k not in current_wall_keys]
        for k in stale_keys:
            self._wall_persistence.pop(k, None)

        # Notify pulled walls for position protection
        if pulled and self.on_wall_pulled:
            for w in pulled:
                try:
                    self.on_wall_pulled(w)
                except Exception as e:
                    logger.error(f"Error notifying pulled wall: {e}")

        # 3. Clean up stale tested wall memories (> 90s)
        self._tested_bid_walls = {
            k: v for k, v in self._tested_bid_walls.items() if (now - v[1]) <= 90.0
        }
        self._tested_ask_walls = {
            k: v for k, v in self._tested_ask_walls.items() if (now - v[1]) <= 90.0
        }

        # 4. Update Tested Wall Memory
        # Adaptive test distance based on volatility (ATR)
        current_atr = self.atr_calc.get_atr(fallback_price=mid)
        adaptive_test_dist_pct = max(0.0010, min(0.0040, (current_atr * 0.70) / mid))

        for b_wall in self.active_bid_walls:
            if not self._is_wall_persistent(b_wall):
                continue
            dist_pct = (mid - b_wall.price) / mid
            if 0.0 <= dist_pct <= adaptive_test_dist_pct:
                key = f"{round(b_wall.price, 0)}"
                if key not in self._tested_bid_walls:
                    self._tested_bid_walls[key] = (b_wall, now, mid)
                    logger.debug(f"Wall test registered: BID @ ${b_wall.price:,.2f} (${b_wall.notional:,.0f})")

        for a_wall in self.active_ask_walls:
            if not self._is_wall_persistent(a_wall):
                continue
            dist_pct = (a_wall.price - mid) / mid
            if 0.0 <= dist_pct <= adaptive_test_dist_pct:
                key = f"{round(a_wall.price, 0)}"
                if key not in self._tested_ask_walls:
                    self._tested_ask_walls[key] = (a_wall, now, mid)
                    logger.debug(f"Wall test registered: ASK @ ${a_wall.price:,.2f} (${a_wall.notional:,.0f})")

        # 5. Evaluate Signals through the 4 Institutional Models
        signal = self._evaluate_signals(book, mid, current_atr)
        if signal and self.on_signal:
            try:
                self.on_signal(signal)
            except Exception as e:
                logger.error(f"Error dispatching signal: {e}")

        return signal

    def _evaluate_signals(self, book: OrderBook, mid: float, current_atr: float) -> Optional[TradeSignal]:
        now = time.time()

        # Warmup guard
        if (now - self._strategy_start_time) < self._WARMUP_SECONDS:
            return None

        # Minimum book update guard
        if self._book_update_count < self._min_book_updates:
            return None

        # Cooldown guard
        if (now - self.last_signal_time) < self.signal_cooldown_seconds:
            return None

        # Extract order book & tape metrics
        imb = self.latest_imbalance
        macro_ratio = imb.get("imbalance_ratio", 1.0)
        norm_imb = imb.get("normalized_imbalance", 0.0)

        top_imb = self.latest_top_imbalance
        top5_ratio = top_imb.get("top5_ratio", 1.0)
        top5_norm = top_imb.get("top5_norm", 0.0)
        top10_ratio = top_imb.get("top10_ratio", 1.0)
        composite_score = top_imb.get("composite_score", 0.0)
        micro_bias_usd = top_imb.get("micro_bias_usd", 0.0)

        delta_ratio = self.tape_tracker.delta_ratio
        liq_state = self.get_liquidation_cascade_state()
        trend = TrendAnalyzer.analyze(self.atr_calc.get_candles(), mid, current_atr)

        # =========================================================================
        # MODEL 0: MAJOR TREND EXPANSION (Capture Big Directional Moves)
        # =========================================================================
        if trend.is_major_trend:
            if trend.direction == "UP" and (top5_ratio >= 1.15 or composite_score >= 0.08 or delta_ratio >= 0.54):
                anchor_wall = self.active_bid_walls[0] if self.active_bid_walls else None
                self.last_signal_time = now
                reason = f"[MAJOR TREND EXPANSION] {trend.reason} | Top5: {top5_ratio:.2f}x | Delta: {delta_ratio:.2f}"
                sig = TradeSignal(
                    signal_type="BUY",
                    symbol=self.settings.exchange.crypto_symbol,
                    mt5_symbol=self.settings.exchange.mt5_symbol,
                    price=mid,
                    atr=current_atr,
                    wall_price=anchor_wall.price if anchor_wall else (mid - current_atr),
                    wall_volume=anchor_wall.volume if anchor_wall else 0.0,
                    wall_notional=anchor_wall.notional if anchor_wall else 0.0,
                    wall_type="BID",
                    imbalance_ratio=macro_ratio,
                    normalized_imbalance=norm_imb,
                    timestamp=now,
                    reason=reason,
                    anchored_wall_id=f"BID_{anchor_wall.price}" if anchor_wall else "",
                    confidence=0.88,
                    model="MAJOR_TREND_EXPANSION",
                    move_scale=trend.move_scale,
                )
                logger.info(f"GENERATED MAJOR TREND SIGNAL: BUY @ {mid:.2f} - {reason}")
                return sig

            if trend.direction == "DOWN" and (top5_ratio <= 0.85 or composite_score <= -0.08 or delta_ratio <= 0.46):
                anchor_wall = self.active_ask_walls[0] if self.active_ask_walls else None
                self.last_signal_time = now
                reason = f"[MAJOR TREND EXPANSION] {trend.reason} | Top5: {top5_ratio:.2f}x | Delta: {delta_ratio:.2f}"
                sig = TradeSignal(
                    signal_type="SELL",
                    symbol=self.settings.exchange.crypto_symbol,
                    mt5_symbol=self.settings.exchange.mt5_symbol,
                    price=mid,
                    atr=current_atr,
                    wall_price=anchor_wall.price if anchor_wall else (mid + current_atr),
                    wall_volume=anchor_wall.volume if anchor_wall else 0.0,
                    wall_notional=anchor_wall.notional if anchor_wall else 0.0,
                    wall_type="ASK",
                    imbalance_ratio=macro_ratio,
                    normalized_imbalance=norm_imb,
                    timestamp=now,
                    reason=reason,
                    anchored_wall_id=f"ASK_{anchor_wall.price}" if anchor_wall else "",
                    confidence=0.88,
                    model="MAJOR_TREND_EXPANSION",
                    move_scale=trend.move_scale,
                )
                logger.info(f"GENERATED MAJOR TREND SIGNAL: SELL @ {mid:.2f} - {reason}")
                return sig

        # =========================================================================
        # MODEL 1: LIQUIDATION CASCADE STOP-HUNT REVERSAL (High Institutional Winrate)
        # =========================================================================
        # Scenario 1A: Long Liquidation Flush absorbed by Institutional Bid Liquidity -> BUY
        if liq_state["is_long_flush"] or (liq_state["long_liq_usd"] >= 40000.0 and liq_state["bias"] < -0.30):
            # Check if buyers are absorbing the flush
            is_buyer_absorption = (composite_score >= 0.04 or top5_ratio >= 1.15 or delta_ratio >= 0.48 or micro_bias_usd >= 0.0)
            if is_buyer_absorption:
                # Find nearest supporting bid wall
                anchor_wall = self.active_bid_walls[0] if self.active_bid_walls else None
                wall_price = anchor_wall.price if anchor_wall else (mid - current_atr)
                wall_vol = anchor_wall.volume if anchor_wall else 0.0
                wall_notional = anchor_wall.notional if anchor_wall else 0.0

                confidence = 0.70 + (0.15 if top5_ratio >= 1.30 else 0.05)
                self.last_signal_time = now
                reason = (
                    f"Institutional Long Liquidation Flush Absorbed! Forced Sells: ${liq_state['long_liq_usd']:,.0f} | "
                    f"Micro-Queue Flip: {top5_ratio:.2f}x | Composite: {composite_score:+.2f} | Confidence: {confidence:.0%}"
                )
                sig = TradeSignal(
                    signal_type="BUY",
                    symbol=self.settings.exchange.crypto_symbol,
                    mt5_symbol=self.settings.exchange.mt5_symbol,
                    price=mid,
                    atr=current_atr,
                    wall_price=wall_price,
                    wall_volume=wall_vol,
                    wall_notional=wall_notional,
                    wall_type="BID",
                    imbalance_ratio=top5_ratio,
                    normalized_imbalance=composite_score,
                    timestamp=now,
                    reason=reason,
                    anchored_wall_id=f"LIQ_FLUSH_BUY_{round(wall_price, 0)}",
                    confidence=confidence,
                    model="LIQUIDATION_FLUSH_ABSORPTION",
                )
                logger.info(f"⚡ GENERATED SIGNAL: BUY @ {mid:.2f} - {reason}")
                return sig

        # Scenario 1B: Short Squeeze Exhaustion rejected at Institutional Ask Resistance -> SELL
        if liq_state["is_short_squeeze"] or (liq_state["short_liq_usd"] >= 40000.0 and liq_state["bias"] > 0.30):
            # Check if sellers are defending the top
            is_seller_defense = (composite_score <= -0.04 or top5_ratio <= 0.85 or delta_ratio <= 0.52 or micro_bias_usd <= 0.0)
            if is_seller_defense:
                anchor_wall = self.active_ask_walls[0] if self.active_ask_walls else None
                wall_price = anchor_wall.price if anchor_wall else (mid + current_atr)
                wall_vol = anchor_wall.volume if anchor_wall else 0.0
                wall_notional = anchor_wall.notional if anchor_wall else 0.0

                confidence = 0.70 + (0.15 if top5_ratio <= 0.75 else 0.05)
                self.last_signal_time = now
                reason = (
                    f"Institutional Short Squeeze Exhausted! Forced Buys: ${liq_state['short_liq_usd']:,.0f} | "
                    f"Micro-Queue Defense: {top5_ratio:.2f}x | Composite: {composite_score:+.2f} | Confidence: {confidence:.0%}"
                )
                sig = TradeSignal(
                    signal_type="SELL",
                    symbol=self.settings.exchange.crypto_symbol,
                    mt5_symbol=self.settings.exchange.mt5_symbol,
                    price=mid,
                    atr=current_atr,
                    wall_price=wall_price,
                    wall_volume=wall_vol,
                    wall_notional=wall_notional,
                    wall_type="ASK",
                    imbalance_ratio=top5_ratio,
                    normalized_imbalance=composite_score,
                    timestamp=now,
                    reason=reason,
                    anchored_wall_id=f"LIQ_SQUEEZE_SELL_{round(wall_price, 0)}",
                    confidence=confidence,
                    model="SHORT_SQUEEZE_EXHAUSTION",
                )
                logger.info(f"⚡ GENERATED SIGNAL: SELL @ {mid:.2f} - {reason}")
                return sig

        # =========================================================================
        # MODEL 2: MULTI-TIER ORDER BOOK IMBALANCE & TAPE MOMENTUM
        # =========================================================================
        # Strong Buy Queue Imbalance + Aggressive Market Takers + Positive Micro-Price
        is_buy_imbalance = (
            (top5_ratio >= 1.55 or composite_score >= 0.14 or (macro_ratio >= 1.70 and top5_ratio >= 1.25))
            and delta_ratio >= 0.51
            and micro_bias_usd >= -0.05
        )
        if is_buy_imbalance:
            nearest_bid = self.active_bid_walls[0].price if self.active_bid_walls else (mid - current_atr)
            confidence = 0.65 + (0.15 if top5_ratio >= 1.80 else 0.05)
            self.last_signal_time = now
            reason = (
                f"Multi-Tier Buy Imbalance Sweep (Top-5: {top5_ratio:.2f}x, Top-10: {top10_ratio:.2f}x, "
                f"Composite: {composite_score:+.2f}) with Tape Delta {delta_ratio:.2f}"
            )
            sig = TradeSignal(
                signal_type="BUY",
                symbol=self.settings.exchange.crypto_symbol,
                mt5_symbol=self.settings.exchange.mt5_symbol,
                price=mid,
                atr=current_atr,
                wall_price=nearest_bid,
                wall_volume=0.0,
                wall_notional=0.0,
                wall_type="BID",
                imbalance_ratio=top5_ratio,
                normalized_imbalance=composite_score,
                timestamp=now,
                reason=reason,
                anchored_wall_id="",
                confidence=confidence,
                model="IMBALANCE_TAPE_SWEEP",
            )
            logger.info(f"GENERATED SIGNAL: BUY @ {mid:.2f} - {reason}")
            return sig

        # Strong Sell Queue Imbalance + Aggressive Market Sellers + Negative Micro-Price
        is_sell_imbalance = (
            (top5_ratio <= 0.65 or composite_score <= -0.14 or (macro_ratio <= 0.58 and top5_ratio <= 0.80))
            and delta_ratio <= 0.49
            and micro_bias_usd <= 0.05
        )
        if is_sell_imbalance:
            nearest_ask = self.active_ask_walls[0].price if self.active_ask_walls else (mid + current_atr)
            confidence = 0.65 + (0.15 if top5_ratio <= 0.55 else 0.05)
            self.last_signal_time = now
            reason = (
                f"Multi-Tier Sell Imbalance Sweep (Top-5: {top5_ratio:.2f}x, Top-10: {top10_ratio:.2f}x, "
                f"Composite: {composite_score:+.2f}) with Tape Delta {delta_ratio:.2f}"
            )
            sig = TradeSignal(
                signal_type="SELL",
                symbol=self.settings.exchange.crypto_symbol,
                mt5_symbol=self.settings.exchange.mt5_symbol,
                price=mid,
                atr=current_atr,
                wall_price=nearest_ask,
                wall_volume=0.0,
                wall_notional=0.0,
                wall_type="ASK",
                imbalance_ratio=top5_ratio,
                normalized_imbalance=composite_score,
                timestamp=now,
                reason=reason,
                anchored_wall_id="",
                confidence=confidence,
                model="IMBALANCE_TAPE_SWEEP",
            )
            logger.info(f"GENERATED SIGNAL: SELL @ {mid:.2f} - {reason}")
            return sig

        # =========================================================================
        # MODEL 3: INSTITUTIONAL WALL BOUNCE & DEFENSE (Order Block Anchor)
        # =========================================================================
        # BUY Bounce off tested Bid Support Wall
        for key, (b_wall, tested_time, tested_price) in list(self._tested_bid_walls.items()):
            time_since_test = now - tested_time
            if self._MIN_WALL_PERSISTENCE_S == 0.0 or (1.0 <= time_since_test <= 60.0):
                dist_from_wall = (mid - b_wall.price) / mid
                bounce_gain = (mid - tested_price) / tested_price if tested_price > 0 else 0.0

                if dist_from_wall > 0.00005 and bounce_gain >= 0.00015 and dist_from_wall <= 0.0050:
                    confidence = 0.55
                    factors = []

                    if top5_ratio >= 1.15 or composite_score >= 0.05:
                        confidence += 0.20
                        factors.append(f"Imbalance {top5_ratio:.2f}x")
                    if delta_ratio >= 0.48:
                        confidence += 0.15
                        factors.append(f"Tape Delta {delta_ratio:.2f}")

                    self.last_signal_time = now
                    self._tested_bid_walls.pop(key, None)
                    reason = (
                        f"Bounced off Whale Bid Support @ ${b_wall.price:,.2f} (${b_wall.notional:,.0f}). "
                        f"Gain: +{bounce_gain*100:.2f}%, Confidence: {confidence:.0%}"
                    )
                    sig = TradeSignal(
                        signal_type="BUY",
                        symbol=self.settings.exchange.crypto_symbol,
                        mt5_symbol=self.settings.exchange.mt5_symbol,
                        price=mid,
                        atr=current_atr,
                        wall_price=b_wall.price,
                        wall_volume=b_wall.volume,
                        wall_notional=b_wall.notional,
                        wall_type="BID",
                        imbalance_ratio=top5_ratio,
                        normalized_imbalance=composite_score,
                        timestamp=now,
                        reason=reason,
                        anchored_wall_id=f"BID_{b_wall.price}",
                        confidence=confidence,
                        model="WALL_BOUNCE_DEFENSE",
                    )
                    logger.info(f"GENERATED SIGNAL: BUY @ {mid:.2f} - {reason}")
                    return sig

        # SELL Rejection off tested Ask Resistance Wall
        for key, (a_wall, tested_time, tested_price) in list(self._tested_ask_walls.items()):
            time_since_test = now - tested_time
            if self._MIN_WALL_PERSISTENCE_S == 0.0 or (1.0 <= time_since_test <= 60.0):
                dist_from_wall = (a_wall.price - mid) / mid
                rejection_drop = (tested_price - mid) / tested_price if tested_price > 0 else 0.0

                if dist_from_wall > 0.00005 and rejection_drop >= 0.00015 and dist_from_wall <= 0.0050:
                    confidence = 0.55
                    factors = []

                    if top5_ratio <= 0.85 or composite_score <= -0.05:
                        confidence += 0.20
                        factors.append(f"Imbalance {top5_ratio:.2f}x")
                    if delta_ratio <= 0.52:
                        confidence += 0.15
                        factors.append(f"Tape Delta {delta_ratio:.2f}")

                    self.last_signal_time = now
                    self._tested_ask_walls.pop(key, None)
                    reason = (
                        f"Rejected at Whale Ask Resistance @ ${a_wall.price:,.2f} (${a_wall.notional:,.0f}). "
                        f"Drop: -{rejection_drop*100:.2f}%, Confidence: {confidence:.0%}"
                    )
                    sig = TradeSignal(
                        signal_type="SELL",
                        symbol=self.settings.exchange.crypto_symbol,
                        mt5_symbol=self.settings.exchange.mt5_symbol,
                        price=mid,
                        atr=current_atr,
                        wall_price=a_wall.price,
                        wall_volume=a_wall.volume,
                        wall_notional=a_wall.notional,
                        wall_type="ASK",
                        imbalance_ratio=top5_ratio,
                        normalized_imbalance=composite_score,
                        timestamp=now,
                        reason=reason,
                        anchored_wall_id=f"ASK_{a_wall.price}",
                        confidence=confidence,
                        model="WALL_REJECTION_DEFENSE",
                    )
                    logger.info(f"GENERATED SIGNAL: SELL @ {mid:.2f} - {reason}")
                    return sig

        # =========================================================================
        # MODEL 4: DIRECT INSTITUTIONAL BIG ORDER / WHALE WALL SCALP
        # (Executes high-conviction scalping entries directly at the largest order blocks)
        # =========================================================================
        # 4A. Big Bid Support Order Scalp (BUY): Price touching or near the largest Buy Wall
        if self.active_bid_walls:
            strongest_bid = max(self.active_bid_walls, key=lambda w: w.notional)
            dist_to_bid = (mid - strongest_bid.price) / mid
            max_scalp_dist = max(0.0010, min(0.0025, (current_atr * 0.45) / mid))
            if -0.0003 <= dist_to_bid <= max_scalp_dist:
                # Buyers defending the big order or absorbing selling volume
                is_supported = (
                    (top5_ratio >= 1.20 and delta_ratio >= 0.48)
                    or (composite_score >= 0.05 and delta_ratio >= 0.48)
                    or (top5_ratio >= 1.35)
                )
                if is_supported:
                    self.last_signal_time = now
                    confidence = 0.75 + (0.10 if strongest_bid.notional >= 200000.0 else 0.0)
                    reason = (
                        f"Big Order Scalp BUY @ ${strongest_bid.price:,.2f} | "
                        f"Wall Notional: ${strongest_bid.notional:,.0f} | Dist: {dist_to_bid*100:+.3f}%"
                    )
                    sig = TradeSignal(
                        signal_type="BUY",
                        symbol=self.settings.exchange.crypto_symbol,
                        mt5_symbol=self.settings.exchange.mt5_symbol,
                        price=mid,
                        atr=current_atr,
                        wall_price=strongest_bid.price,
                        wall_volume=strongest_bid.volume,
                        wall_notional=strongest_bid.notional,
                        wall_type="BID",
                        imbalance_ratio=top5_ratio,
                        normalized_imbalance=composite_score,
                        timestamp=now,
                        reason=reason,
                        anchored_wall_id=f"SCALP_BID_{round(strongest_bid.price, 0)}",
                        confidence=confidence,
                        model="BIG_ORDER_WALL_SCALP",
                    )
                    logger.info(f"⚡ GENERATED BIG ORDER SCALP: BUY @ {mid:.2f} - {reason}")
                    return sig

        # 4B. Big Ask Resistance Order Scalp (SELL): Price touching or near the largest Sell Wall
        if self.active_ask_walls:
            strongest_ask = max(self.active_ask_walls, key=lambda w: w.notional)
            dist_to_ask = (strongest_ask.price - mid) / mid
            max_scalp_dist = max(0.0010, min(0.0025, (current_atr * 0.45) / mid))
            if -0.0003 <= dist_to_ask <= max_scalp_dist:
                # Sellers defending the big order or capping buying volume
                is_defended = (
                    (top5_ratio <= 0.83 and delta_ratio <= 0.52)
                    or (composite_score <= -0.05 and delta_ratio <= 0.52)
                    or (top5_ratio <= 0.74)
                )
                if is_defended:
                    self.last_signal_time = now
                    confidence = 0.75 + (0.10 if strongest_ask.notional >= 200000.0 else 0.0)
                    reason = (
                        f"Big Order Scalp SELL @ ${strongest_ask.price:,.2f} | "
                        f"Wall Notional: ${strongest_ask.notional:,.0f} | Dist: {dist_to_ask*100:+.3f}%"
                    )
                    sig = TradeSignal(
                        signal_type="SELL",
                        symbol=self.settings.exchange.crypto_symbol,
                        mt5_symbol=self.settings.exchange.mt5_symbol,
                        price=mid,
                        atr=current_atr,
                        wall_price=strongest_ask.price,
                        wall_volume=strongest_ask.volume,
                        wall_notional=strongest_ask.notional,
                        wall_type="ASK",
                        imbalance_ratio=top5_ratio,
                        normalized_imbalance=composite_score,
                        timestamp=now,
                        reason=reason,
                        anchored_wall_id=f"SCALP_ASK_{round(strongest_ask.price, 0)}",
                        confidence=confidence,
                        model="BIG_ORDER_WALL_SCALP",
                    )
                    logger.info(f"⚡ GENERATED BIG ORDER SCALP: SELL @ {mid:.2f} - {reason}")
                    return sig

        return None
