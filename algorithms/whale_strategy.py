"""
Whale Detection Algorithm & Institutional Order Flow Strategy (The Brain).
Orchestrates:
1. 1% Order Book Imbalance
2. Liquidity Wall Support/Resistance detection (> 3 std dev)
3. Aggressive Market Tape tracking
4. Signal generation on wall bounces with volume confirmation
5. Anchored wall cancellation tracking
"""

from __future__ import annotations
import time
import logging
from typing import Dict, List, Optional, Tuple, Any, Callable
from dataclasses import dataclass, field

from data.order_book import OrderBook
from algorithms.liquidity_walls import LiquidityWallDetector, LiquidityWall
from algorithms.aggressive_trades import AggressiveTradeTracker, WhaleTrade
from algorithms.atr_calculator import ATRCalculator
from config.settings import AppSettings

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
        }


class WhaleOrderFlowStrategy:
    """
    Main algorithmic strategy engine that analyzes depth and tape to generate high-probability
    institutional order block trading signals.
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
        self.active_bid_walls: List[LiquidityWall] = []
        self.active_ask_walls: List[LiquidityWall] = []
        self.last_signal_time: float = 0.0
        self.signal_cooldown_seconds: float = 60.0  # Cooldown between new signals
        self.anchored_walls: Dict[str, LiquidityWall] = {}  # tracked for open positions

        # Price proximity bounce memory (tracks whether price recently tested the wall)
        self._tested_bid_walls: Dict[float, float] = {}  # wall_price -> test_timestamp
        self._tested_ask_walls: Dict[float, float] = {}  # wall_price -> test_timestamp

    def on_trade(self, trade_data: Dict[str, Any]) -> None:
        """Handle incoming live market trade."""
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
                f"@ ${whale_trade.price:,.2f} (${whale_trade.notional:,.2f})"
            )

    def on_order_book_update(self, book: OrderBook) -> Optional[TradeSignal]:
        """
        Evaluate full order book snapshot / delta for imbalance, walls, and signals.
        """
        mid = book.mid_price
        if mid <= 0:
            return None

        # 1. Calculate resting order book imbalance within 1% of mid
        self.latest_imbalance = book.calculate_imbalance(depth_pct=self.settings.whale.imbalance_depth_pct)

        # 2. Scan for Liquidity Walls (> 3 std dev and min notional)
        bids_dict = book.bids
        asks_dict = book.asks
        bid_walls, ask_walls, pulled = self.wall_detector.scan(bids_dict, asks_dict, mid)
        self.active_bid_walls = bid_walls
        self.active_ask_walls = ask_walls

        # 3. Handle pulled walls (for risk management / early exit)
        if pulled and self.on_wall_pulled:
            for w in pulled:
                try:
                    self.on_wall_pulled(w)
                except Exception as e:
                    logger.error(f"Error notifying pulled wall: {e}")

        # 4. Evaluate potential trading signals
        signal = self._evaluate_signals(book, mid)
        if signal and self.on_signal:
            try:
                self.on_signal(signal)
            except Exception as e:
                logger.error(f"Error dispatching signal: {e}")

        return signal

    def _evaluate_signals(self, book: OrderBook, mid: float) -> Optional[TradeSignal]:
        now = time.time()
        if (now - self.last_signal_time) < self.signal_cooldown_seconds:
            return None

        imb = self.latest_imbalance
        ratio = imb.get("imbalance_ratio", 1.0)
        norm_imb = imb.get("normalized_imbalance", 0.0)
        current_atr = self.atr_calc.get_atr(fallback_price=mid)

        # Proximity test threshold: price touching within 0.10% of wall price
        touch_threshold = 0.0010
        # Bounce confirmation range: price bounced between 0.10% and 0.45% away from wall
        bounce_min_dist = 0.0010
        bounce_max_dist = 0.0045

        # -------------------
        # BUY SIGNAL CHECKS
        # -------------------
        # Condition 1: Looking for bounce off a massive Bid Wall (Support)
        for b_wall in self.active_bid_walls:
            dist_pct = (mid - b_wall.price) / mid

            # Step A: Price tests near the wall (touch / absorption phase)
            if 0.0 <= dist_pct <= touch_threshold:
                self._tested_bid_walls[b_wall.price] = now

            # Step B: Price bounces upward away from the wall
            last_tested = self._tested_bid_walls.get(b_wall.price, 0.0)
            if last_tested > 0 and (now - last_tested) <= 30.0 and bounce_min_dist < dist_pct <= bounce_max_dist:
                # Wall is holding, price bounced upwards
                # Confirmation: Order book imbalance favors buyers OR aggressive delta is positive
                delta_ratio = self.tape_tracker.delta_ratio
                imbalance_favors_buyers = ratio >= self.settings.whale.imbalance_threshold_ratio or norm_imb >= 0.10

                if imbalance_favors_buyers or delta_ratio >= 0.55:
                    self.last_signal_time = now
                    self._tested_bid_walls.pop(b_wall.price, None)
                    reason = (
                        f"Bounced off Whale Bid Support @ ${b_wall.price:,.2f} (Z={b_wall.z_score:.1f}, "
                        f"${b_wall.notional:,.0f}). Imbalance Ratio: {ratio:.2f}, Delta Ratio: {delta_ratio:.2f}"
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
                        imbalance_ratio=ratio,
                        normalized_imbalance=norm_imb,
                        timestamp=now,
                        reason=reason,
                        anchored_wall_id=f"BID_{b_wall.price}",
                    )
                    logger.info(f"GENERATED SIGNAL: BUY @ {mid} - {reason}")
                    return sig

        # --------------------
        # SELL SIGNAL CHECKS
        # --------------------
        # Condition 2: Looking for rejection off a massive Ask Wall (Resistance)
        for a_wall in self.active_ask_walls:
            dist_pct = (a_wall.price - mid) / mid

            # Step A: Price tests near the wall (touch / absorption phase)
            if 0.0 <= dist_pct <= touch_threshold:
                self._tested_ask_walls[a_wall.price] = now

            # Step B: Price bounces downward away from the wall
            last_tested = self._tested_ask_walls.get(a_wall.price, 0.0)
            if last_tested > 0 and (now - last_tested) <= 30.0 and bounce_min_dist < dist_pct <= bounce_max_dist:
                # Resistance wall held, price rejected downwards
                # Confirmation: Order book imbalance favors sellers OR aggressive delta is negative
                delta_ratio = self.tape_tracker.delta_ratio
                imbalance_threshold = 1.0 / self.settings.whale.imbalance_threshold_ratio
                imbalance_favors_sellers = ratio <= imbalance_threshold or norm_imb <= -0.10

                if imbalance_favors_sellers or delta_ratio <= 0.45:
                    self.last_signal_time = now
                    self._tested_ask_walls.pop(a_wall.price, None)
                    reason = (
                        f"Rejected at Whale Ask Resistance @ ${a_wall.price:,.2f} (Z={a_wall.z_score:.1f}, "
                        f"${a_wall.notional:,.0f}). Imbalance Ratio: {ratio:.2f}, Delta Ratio: {delta_ratio:.2f}"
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
                        imbalance_ratio=ratio,
                        normalized_imbalance=norm_imb,
                        timestamp=now,
                        reason=reason,
                        anchored_wall_id=f"ASK_{a_wall.price}",
                    )
                    logger.info(f"GENERATED SIGNAL: SELL @ {mid} - {reason}")
                    return sig

        return None
