"""
Gold Order Flow & Institutional Imbalance Strategy (Dedicated Strategy for Gold / XAU).
Engineered specifically for Gold (XAUUSD / PAXGUSDT) with:
1. Institutional Gold Liquidity Wall Support & Resistance Detection
2. Top-Class Order Book Imbalance (Top 5 & Top 10 levels, near-depth 0.25%, and Micro-Price)
3. Wall Bounce, Rejection, and Absorption Detection calibrated for Gold price action
4. Aggressive Market Tape Flow & Delta Ratio Confirmation
"""

from __future__ import annotations
import time
import logging
from typing import Dict, List, Optional, Tuple, Any, Callable

from data.order_book import OrderBook
from algorithms.whale_strategy import TradeSignal
from algorithms.liquidity_walls import LiquidityWallDetector, LiquidityWall
from algorithms.aggressive_trades import AggressiveTradeTracker, WhaleTrade
from algorithms.atr_calculator import ATRCalculator
from algorithms.trend_analyzer import TrendAnalyzer
from config.settings import AppSettings

logger = logging.getLogger("VetegaBot.GoldStrategy")


class GoldOrderFlowStrategy:
    """
    Dedicated algorithmic trading strategy for Gold (XAUUSD / PAXGUSDT).
    Fuses Top-Class Order Book Imbalance, Institutional Liquidity Walls,
    and Aggressive Flow for precise entries.
    """

    def __init__(
        self,
        settings: AppSettings,
        on_signal: Optional[Callable[[TradeSignal], None]] = None,
        on_wall_pulled: Optional[Callable[[LiquidityWall], None]] = None,
    ):
        self.settings = settings
        self.on_signal = on_signal
        self.on_wall_pulled = on_wall_pulled

        # Gold-tailored configuration
        gold_cfg = getattr(settings, "gold", None)
        min_notional = gold_cfg.min_wall_notional_usd if gold_cfg else 12000.0
        wall_std = gold_cfg.wall_std_multiplier if gold_cfg else 1.8
        tape_thresh = gold_cfg.aggressive_trade_threshold_usd if gold_cfg else 7500.0
        self.cooldown_seconds = gold_cfg.cooldown_seconds if gold_cfg else 20.0
        self.bounce_min_usd = gold_cfg.bounce_min_usd if gold_cfg else 0.40
        self.bounce_max_usd = gold_cfg.bounce_max_usd if gold_cfg else 3.50
        self.top_book_levels = gold_cfg.top_book_levels if gold_cfg else 10
        self.imbalance_depth_pct = gold_cfg.imbalance_depth_pct if gold_cfg else 0.0025

        # Sub-components tuned for Gold
        self.wall_detector = LiquidityWallDetector(
            std_multiplier=wall_std,
            min_notional_usd=min_notional,
            scan_depth_pct=0.03,  # within 3% (~$75 for gold)
        )
        self.tape_tracker = AggressiveTradeTracker(
            whale_notional_threshold=tape_thresh,
            window_seconds=settings.whale.rolling_window_seconds,
        )
        self.atr_calc = ATRCalculator(
            period=settings.risk.atr_period,
            timeframe=settings.risk.atr_timeframe,
            symbol=settings.exchange.crypto_symbol,
        )

        # State tracking
        self.latest_top_imbalance: Dict[str, Any] = {}
        self.latest_imbalance: Dict[str, float] = {}
        self.active_bid_walls: List[LiquidityWall] = []
        self.active_ask_walls: List[LiquidityWall] = []
        self.last_signal_time: float = 0.0

        # Memory of tested walls: wall_key -> (wall, tested_time, tested_mid_price)
        self._tested_bid_walls: Dict[str, Tuple[LiquidityWall, float, float]] = {}
        self._tested_ask_walls: Dict[str, Tuple[LiquidityWall, float, float]] = {}

    def on_trade(self, trade_data: Dict[str, Any]) -> None:
        """Handle incoming Gold trade tick."""
        price = float(trade_data.get("price", 0.0))
        volume = float(trade_data.get("volume", 0.0))
        ts = float(trade_data.get("timestamp", time.time()))

        if price <= 0:
            return

        self.atr_calc.update_tick(price=price, volume=volume, timestamp=ts)
        whale_trade = self.tape_tracker.add_trade(trade_data)
        if whale_trade:
            logger.info(
                f"[GOLD TAPE] Large Trade: {whale_trade.side} {whale_trade.volume:.2f} oz "
                f"@ ${whale_trade.price:,.2f} (${whale_trade.notional:,.2f})"
            )

    def on_order_book_update(self, book: OrderBook) -> Optional[TradeSignal]:
        """
        Evaluate full Gold Level 2 book:
        1. Top-Class Imbalance (Top 5 & 10 levels, near depth, micro-price)
        2. Gold Liquidity Walls (Support & Resistance)
        3. Wall Bounces, Absorption, and Top-Book Breakouts
        """
        mid = book.mid_price
        if mid <= 0:
            return None

        # 1. Calculate Top-Class Order Book Imbalance
        self.latest_top_imbalance = book.calculate_top_class_imbalance(
            top_levels=self.top_book_levels,
            depth_pct=self.imbalance_depth_pct,
        )
        # Standard imbalance for backwards-compatibility
        self.latest_imbalance = book.calculate_imbalance(depth_pct=self.imbalance_depth_pct)

        # 2. Scan for Gold Liquidity Walls
        bid_walls, ask_walls, pulled = self.wall_detector.scan(book.bids, book.asks, mid)
        self.active_bid_walls = bid_walls
        self.active_ask_walls = ask_walls

        # 3. Pulled walls notification
        if pulled and self.on_wall_pulled:
            for w in pulled:
                try:
                    self.on_wall_pulled(w)
                except Exception as e:
                    logger.error(f"Error notifying pulled Gold wall: {e}")

        # 4. Evaluate Gold trade signals
        signal = self._evaluate_gold_signals(book, mid)
        if signal and self.on_signal:
            try:
                self.on_signal(signal)
            except Exception as e:
                logger.error(f"Error dispatching Gold signal: {e}")

        return signal

    def _evaluate_gold_signals(self, book: OrderBook, mid: float) -> Optional[TradeSignal]:
        now = time.time()
        if (now - self.last_signal_time) < self.cooldown_seconds:
            return None

        top_imb = self.latest_top_imbalance
        top5_ratio = top_imb.get("top5_ratio", 1.0)
        top10_ratio = top_imb.get("top10_ratio", 1.0)
        top5_norm = top_imb.get("top5_norm", 0.0)
        composite_score = top_imb.get("composite_score", 0.0)
        micro_bias = top_imb.get("micro_bias_usd", 0.0)

        current_atr = max(self.atr_calc.get_atr(fallback_price=mid), 1.20)
        delta_ratio = self.tape_tracker.delta_ratio
        trend = TrendAnalyzer.analyze(self.atr_calc.get_candles(), mid, current_atr)

        # -----------------------------------------------------------------
        # STRATEGY 0: MAJOR TREND EXPANSION (Capture Big Directional Moves)
        # -----------------------------------------------------------------
        if trend.is_major_trend:
            if trend.direction == "UP" and (top5_ratio >= 1.12 or composite_score >= 0.05 or delta_ratio >= 0.52):
                nearest_bid = self.active_bid_walls[0].price if self.active_bid_walls else (mid - current_atr)
                self.last_signal_time = now
                reason = f"[GOLD MAJOR TREND] {trend.reason} | Top5: {top5_ratio:.2f}x | Delta: {delta_ratio:.2f}"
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
                    confidence=0.88,
                    model="MAJOR_TREND_EXPANSION",
                    move_scale=trend.move_scale,
                )
                logger.info(f"GENERATED GOLD MAJOR TREND SIGNAL: BUY @ {mid} - {reason}")
                return sig

            if trend.direction == "DOWN" and (top5_ratio <= 0.88 or composite_score <= -0.05 or delta_ratio <= 0.48):
                nearest_ask = self.active_ask_walls[0].price if self.active_ask_walls else (mid + current_atr)
                self.last_signal_time = now
                reason = f"[GOLD MAJOR TREND] {trend.reason} | Top5: {top5_ratio:.2f}x | Delta: {delta_ratio:.2f}"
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
                    confidence=0.88,
                    model="MAJOR_TREND_EXPANSION",
                    move_scale=trend.move_scale,
                )
                logger.info(f"GENERATED GOLD MAJOR TREND SIGNAL: SELL @ {mid} - {reason}")
                return sig

        # Expire old tested walls (> 45s)
        self._tested_bid_walls = {k: v for k, v in self._tested_bid_walls.items() if (now - v[1]) <= 45.0}
        self._tested_ask_walls = {k: v for k, v in self._tested_ask_walls.items() if (now - v[1]) <= 45.0}

        # -----------------------------------------------------------------
        # STEP 1: RECORD WALL TESTS (Price within $0.30 - $2.50 of a Wall)
        # -----------------------------------------------------------------
        for b_wall in self.active_bid_walls:
            dist_usd = mid - b_wall.price
            if 0.0 <= dist_usd <= max(2.50, current_atr * 0.8):
                key = f"{round(b_wall.price, 1)}"
                if key not in self._tested_bid_walls:
                    self._tested_bid_walls[key] = (b_wall, now, mid)

        for a_wall in self.active_ask_walls:
            dist_usd = a_wall.price - mid
            if 0.0 <= dist_usd <= max(2.50, current_atr * 0.8):
                key = f"{round(a_wall.price, 1)}"
                if key not in self._tested_ask_walls:
                    self._tested_ask_walls[key] = (a_wall, now, mid)

        # -----------------------------------------------------------------
        # STRATEGY 1: GOLD WALL BOUNCE / REJECTION WITH TOP-CLASS CONFIRMATION
        # -----------------------------------------------------------------
        # Check BUY Bounce off tested Gold Bid Support Wall
        for key, (b_wall, tested_time, tested_price) in list(self._tested_bid_walls.items()):
            time_since_test = now - tested_time
            if 0.0 <= time_since_test <= 40.0:
                dist_from_wall = mid - b_wall.price
                bounce_gain_usd = mid - tested_price

                # Price bounced up by at least bounce_min_usd and remains within reasonable distance
                if (
                    dist_from_wall >= 0.15
                    and bounce_gain_usd >= self.bounce_min_usd
                    and dist_from_wall <= (self.bounce_max_usd + (current_atr * 0.5))
                ):
                    # Confirmation from Top-Class Imbalance or Aggressive Tape
                    top_favors_buyers = top5_ratio >= 1.15 or composite_score >= 0.08 or micro_bias > 0.05
                    tape_favors_buyers = delta_ratio >= 0.51

                    if top_favors_buyers or tape_favors_buyers:
                        self.last_signal_time = now
                        self._tested_bid_walls.pop(key, None)
                        reason = (
                            f"[GOLD WALL BOUNCE] Bounced off Bid Support @ ${b_wall.price:,.2f} "
                            f"(+{bounce_gain_usd:.2f} USD). Top-5 Imb: {top5_ratio:.2f}x, "
                            f"Composite: {composite_score:+.2f}, Tape Delta: {delta_ratio:.2f}"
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
                            anchored_wall_id=f"GOLD_BID_{b_wall.price}",
                        )
                        logger.info(f"GENERATED GOLD SIGNAL: BUY @ {mid} - {reason}")
                        return sig

        # Check SELL Rejection off tested Gold Ask Resistance Wall
        for key, (a_wall, tested_time, tested_price) in list(self._tested_ask_walls.items()):
            time_since_test = now - tested_time
            if 0.0 <= time_since_test <= 40.0:
                dist_from_wall = a_wall.price - mid
                rejection_drop_usd = tested_price - mid

                if (
                    dist_from_wall >= 0.15
                    and rejection_drop_usd >= self.bounce_min_usd
                    and dist_from_wall <= (self.bounce_max_usd + (current_atr * 0.5))
                ):
                    top_favors_sellers = top5_ratio <= 0.85 or composite_score <= -0.08 or micro_bias < -0.05
                    tape_favors_sellers = delta_ratio <= 0.49

                    if top_favors_sellers or tape_favors_sellers:
                        self.last_signal_time = now
                        self._tested_ask_walls.pop(key, None)
                        reason = (
                            f"[GOLD WALL REJECTION] Rejected at Ask Resistance @ ${a_wall.price:,.2f} "
                            f"(-{rejection_drop_usd:.2f} USD). Top-5 Imb: {top5_ratio:.2f}x, "
                            f"Composite: {composite_score:+.2f}, Tape Delta: {delta_ratio:.2f}"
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
                            anchored_wall_id=f"GOLD_ASK_{a_wall.price}",
                        )
                        logger.info(f"GENERATED GOLD SIGNAL: SELL @ {mid} - {reason}")
                        return sig

        # -----------------------------------------------------------------
        # STRATEGY 2: INSTITUTIONAL WALL ABSORPTION AT SUPPORT / RESISTANCE
        # -----------------------------------------------------------------
        # Strong Buy Absorption at an active Gold Bid Wall (never catch a falling knife against a major downtrend)
        if not (trend.is_major_trend and trend.direction == "DOWN"):
            for b_wall in self.active_bid_walls:
                dist_usd = mid - b_wall.price
                if 0.0 <= dist_usd <= 1.20:
                    if top5_ratio >= 1.35 or composite_score >= 0.16 or delta_ratio >= 0.55:
                        self.last_signal_time = now
                        reason = (
                            f"[GOLD ABSORPTION] Support Defense at Bid Wall @ ${b_wall.price:,.2f} "
                            f"(${b_wall.notional:,.0f}). Top Imb: {top5_ratio:.2f}x, "
                            f"Score: {composite_score:+.2f}, Delta: {delta_ratio:.2f}"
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
                            anchored_wall_id=f"GOLD_BID_{b_wall.price}",
                        )
                        logger.info(f"GENERATED GOLD SIGNAL: BUY @ {mid} - {reason}")
                        return sig

        # Strong Sell Absorption / Defense at an active Gold Ask Wall (never short into a major uptrend)
        if not (trend.is_major_trend and trend.direction == "UP"):
            for a_wall in self.active_ask_walls:
                dist_usd = a_wall.price - mid
                if 0.0 <= dist_usd <= 1.20:
                    if top5_ratio <= 0.74 or composite_score <= -0.16 or delta_ratio <= 0.45:
                        self.last_signal_time = now
                        reason = (
                            f"[GOLD ABSORPTION] Resistance Defense at Ask Wall @ ${a_wall.price:,.2f} "
                            f"(${a_wall.notional:,.0f}). Top Imb: {top5_ratio:.2f}x, "
                            f"Score: {composite_score:+.2f}, Delta: {delta_ratio:.2f}"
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
                            anchored_wall_id=f"GOLD_ASK_{a_wall.price}",
                        )
                        logger.info(f"GENERATED GOLD SIGNAL: SELL @ {mid} - {reason}")
                        return sig

        # -----------------------------------------------------------------
        # STRATEGY 3: TOP-CLASS ORDER BOOK IMBALANCE + TAPE MOMENTUM
        # -----------------------------------------------------------------
        # Heavy Buyer Pressure in Top 5 & Top 10 with positive Micro-Price (blocked against major downtrend)
        if not (trend.is_major_trend and trend.direction == "DOWN") and (top5_ratio >= 1.60 or composite_score >= 0.25) and delta_ratio >= 0.53 and micro_bias >= 0.02:
            nearest_bid = self.active_bid_walls[0].price if self.active_bid_walls else (mid - current_atr)
            self.last_signal_time = now
            reason = (
                f"[GOLD TOP-CLASS IMBALANCE] Strong Buyer Dominance (Top-5: {top5_ratio:.2f}x, "
                f"Top-10: {top10_ratio:.2f}x, Score: {composite_score:+.2f}) with Micro-Price Bias: +{micro_bias:.2f} USD"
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
                move_scale=trend.move_scale,
            )
            logger.info(f"GENERATED GOLD SIGNAL: BUY @ {mid} - {reason}")
            return sig

        # Heavy Seller Pressure in Top 5 & Top 10 with negative Micro-Price (blocked against major uptrend)
        if not (trend.is_major_trend and trend.direction == "UP") and (top5_ratio <= 0.62 or composite_score <= -0.25) and delta_ratio <= 0.47 and micro_bias <= -0.02:
            nearest_ask = self.active_ask_walls[0].price if self.active_ask_walls else (mid + current_atr)
            self.last_signal_time = now
            reason = (
                f"[GOLD TOP-CLASS IMBALANCE] Strong Seller Dominance (Top-5: {top5_ratio:.2f}x, "
                f"Top-10: {top10_ratio:.2f}x, Score: {composite_score:+.2f}) with Micro-Price Bias: {micro_bias:.2f} USD"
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
                move_scale=trend.move_scale,
            )
            logger.info(f"GENERATED GOLD SIGNAL: SELL @ {mid} - {reason}")
            return sig

        return None
