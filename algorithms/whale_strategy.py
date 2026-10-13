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
        self.signal_cooldown_seconds: float = 30.0  # Cooldown between new signals
        self.anchored_walls: Dict[str, LiquidityWall] = {}  # tracked for open positions

        # Tested wall memory: wall_key -> (wall, first_tested_time, tested_mid_price)
        self._tested_bid_walls: Dict[str, Tuple[LiquidityWall, float, float]] = {}
        self._tested_ask_walls: Dict[str, Tuple[LiquidityWall, float, float]] = {}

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

        # 1. Calculate resting order book imbalance within configured depth (default 1%)
        self.latest_imbalance = book.calculate_imbalance(depth_pct=self.settings.whale.imbalance_depth_pct)

        # 2. Scan for Liquidity Walls (> std dev and min notional)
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
        delta_ratio = self.tape_tracker.delta_ratio

        # Clean up stale tested wall memories (> 60s)
        self._tested_bid_walls = {
            k: v for k, v in self._tested_bid_walls.items() if (now - v[1]) <= 60.0
        }
        self._tested_ask_walls = {
            k: v for k, v in self._tested_ask_walls.items() if (now - v[1]) <= 60.0
        }

        # ---------------------------------------------------------
        # 1. UPDATE TESTED WALL MEMORY (Proximity detection <= 0.25%)
        # ---------------------------------------------------------
        for b_wall in self.active_bid_walls:
            dist_pct = (mid - b_wall.price) / mid
            if 0.0 <= dist_pct <= 0.0025:  # Within 0.25% above Bid Wall
                key = f"{round(b_wall.price, 0)}"
                if key not in self._tested_bid_walls:
                    self._tested_bid_walls[key] = (b_wall, now, mid)

        for a_wall in self.active_ask_walls:
            dist_pct = (a_wall.price - mid) / mid
            if 0.0 <= dist_pct <= 0.0025:  # Within 0.25% below Ask Wall
                key = f"{round(a_wall.price, 0)}"
                if key not in self._tested_ask_walls:
                    self._tested_ask_walls[key] = (a_wall, now, mid)

        # ---------------------------------------------------------
        # 2. STRATEGY A: BOUNCE OFF TESTED SUPPORT / RESISTANCE WALL
        # ---------------------------------------------------------
        # Check BUY Bounce off tested Bid Support
        for key, (b_wall, tested_time, tested_price) in list(self._tested_bid_walls.items()):
            time_since_test = now - tested_time
            if 1.0 <= time_since_test <= 45.0:
                dist_from_wall = (mid - b_wall.price) / mid
                bounce_gain = (mid - tested_price) / tested_price if tested_price > 0 else 0.0

                # Price bounced up between 0.03% and 0.50% from the test price & is above wall
                if dist_from_wall > 0.0003 and bounce_gain >= 0.0003 and dist_from_wall <= 0.0050:
                    imb_favors_buyers = ratio >= 1.15 or norm_imb >= 0.07
                    tape_favors_buyers = delta_ratio >= 0.51

                    if imb_favors_buyers or tape_favors_buyers:
                        self.last_signal_time = now
                        self._tested_bid_walls.pop(key, None)
                        reason = (
                            f"Bounced off Whale Bid Support @ ${b_wall.price:,.2f} (Z={b_wall.z_score:.1f}, "
                            f"${b_wall.notional:,.0f}). Gain: +{bounce_gain*100:.2f}%, Imbalance: {ratio:.2f}, "
                            f"Delta: {delta_ratio:.2f}"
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

        # Check SELL Rejection off tested Ask Resistance
        for key, (a_wall, tested_time, tested_price) in list(self._tested_ask_walls.items()):
            time_since_test = now - tested_time
            if 1.0 <= time_since_test <= 45.0:
                dist_from_wall = (a_wall.price - mid) / mid
                rejection_drop = (tested_price - mid) / tested_price if tested_price > 0 else 0.0

                # Price rejected down between 0.03% and 0.50% from the test price & is below wall
                if dist_from_wall > 0.0003 and rejection_drop >= 0.0003 and dist_from_wall <= 0.0050:
                    imb_favors_sellers = ratio <= 0.85 or norm_imb <= -0.07
                    tape_favors_sellers = delta_ratio <= 0.49

                    if imb_favors_sellers or tape_favors_sellers:
                        self.last_signal_time = now
                        self._tested_ask_walls.pop(key, None)
                        reason = (
                            f"Rejected at Whale Ask Resistance @ ${a_wall.price:,.2f} (Z={a_wall.z_score:.1f}, "
                            f"${a_wall.notional:,.0f}). Drop: -{rejection_drop*100:.2f}%, Imbalance: {ratio:.2f}, "
                            f"Delta: {delta_ratio:.2f}"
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

        # ---------------------------------------------------------
        # 3. STRATEGY B: INSTITUTIONAL WALL ABSORPTION AT SUPPORT / RESISTANCE
        # ---------------------------------------------------------
        # Strong Buy Absorption at a solid Bid Wall
        for b_wall in self.active_bid_walls:
            dist_pct = (mid - b_wall.price) / mid
            if 0.0 <= dist_pct <= 0.0018 and b_wall.notional >= 25000.0:
                if ratio >= 1.30 or norm_imb >= 0.15 or delta_ratio >= 0.53:
                    self.last_signal_time = now
                    reason = (
                        f"Support Absorption at Whale Bid Wall @ ${b_wall.price:,.2f} "
                        f"(${b_wall.notional:,.0f}). Imbalance: {ratio:.2f}, Delta: {delta_ratio:.2f}"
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

        # Strong Sell Absorption / Defense at an Ask Wall
        for a_wall in self.active_ask_walls:
            dist_pct = (a_wall.price - mid) / mid
            if 0.0 <= dist_pct <= 0.0018 and a_wall.notional >= 25000.0:
                if ratio <= 0.75 or norm_imb <= -0.15 or delta_ratio <= 0.47:
                    self.last_signal_time = now
                    reason = (
                        f"Resistance Defense at Whale Ask Wall @ ${a_wall.price:,.2f} "
                        f"(${a_wall.notional:,.0f}). Imbalance: {ratio:.2f}, Delta: {delta_ratio:.2f}"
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

        # ---------------------------------------------------------
        # 4. STRATEGY C: HEAVY ORDER BOOK IMBALANCE + TAPE MOMENTUM
        # ---------------------------------------------------------
        # Strong Buyer Imbalance & Buying Flow
        if (ratio >= 2.0 or norm_imb >= 0.35) and delta_ratio >= 0.55:
            nearest_bid = self.active_bid_walls[0].price if self.active_bid_walls else (mid - current_atr)
            self.last_signal_time = now
            reason = (
                f"Heavy Institutional Bid Imbalance (Ratio: {ratio:.2f}, Norm: {norm_imb:.2f}) "
                f"with Aggressive Tape Delta: {delta_ratio:.2f}"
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
                imbalance_ratio=ratio,
                normalized_imbalance=norm_imb,
                timestamp=now,
                reason=reason,
                anchored_wall_id="",
            )
            logger.info(f"GENERATED SIGNAL: BUY @ {mid} - {reason}")
            return sig

        # Strong Seller Imbalance & Selling Flow
        if (ratio <= 0.50 or norm_imb <= -0.35) and delta_ratio <= 0.45:
            nearest_ask = self.active_ask_walls[0].price if self.active_ask_walls else (mid + current_atr)
            self.last_signal_time = now
            reason = (
                f"Heavy Institutional Ask Imbalance (Ratio: {ratio:.2f}, Norm: {norm_imb:.2f}) "
                f"with Aggressive Tape Delta: {delta_ratio:.2f}"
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
                imbalance_ratio=ratio,
                normalized_imbalance=norm_imb,
                timestamp=now,
                reason=reason,
                anchored_wall_id="",
            )
            logger.info(f"GENERATED SIGNAL: SELL @ {mid} - {reason}")
            return sig

        return None

