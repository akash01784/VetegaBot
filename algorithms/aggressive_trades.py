"""
Aggressive Market Order Tracker (Whale Tape Reader & Delta Momentum).
Tracks live trade executions, Cumulative Volume Delta (CVD), and identifies
whale market sweeps eating through liquidity.
"""

from __future__ import annotations
import time
from collections import deque
from typing import Dict, List, Any, Optional
from dataclasses import dataclass


@dataclass
class WhaleTrade:
    symbol: str
    price: float
    volume: float
    notional: float
    side: str  # 'BUY' or 'SELL'
    timestamp: float


class AggressiveTradeTracker:
    """
    Monitors live trade stream to calculate volume delta and catch aggressive institutional market sweeps.
    """

    def __init__(
        self,
        whale_notional_threshold: float = 75000.0,
        window_seconds: int = 60,
    ):
        self.whale_notional_threshold = whale_notional_threshold
        self.window_seconds = window_seconds

        self._trades: deque = deque()  # stores (timestamp, side, volume, notional)
        self.whale_trades: deque = deque(maxlen=50)

        self.cumulative_volume_delta: float = 0.0
        self.rolling_buy_volume: float = 0.0
        self.rolling_sell_volume: float = 0.0
        self.rolling_buy_notional: float = 0.0
        self.rolling_sell_notional: float = 0.0

    def add_trade(self, trade: Dict[str, Any]) -> Optional[WhaleTrade]:
        """
        Process a new market trade.
        Returns WhaleTrade if the trade exceeds whale_notional_threshold, else None.
        """
        now = trade.get("timestamp", time.time())
        side = trade.get("side", "BUY").upper()
        price = float(trade.get("price", 0.0))
        volume = float(trade.get("volume", 0.0))
        notional = float(trade.get("notional", price * volume))

        self._trades.append((now, side, volume, notional))

        # Update rolling totals
        if side == "BUY":
            self.rolling_buy_volume += volume
            self.rolling_buy_notional += notional
            self.cumulative_volume_delta += volume
        else:
            self.rolling_sell_volume += volume
            self.rolling_sell_notional += notional
            self.cumulative_volume_delta -= volume

        self._prune_old_trades(now)

        # Check if single trade is Whale sized
        whale_detected: Optional[WhaleTrade] = None
        if notional >= self.whale_notional_threshold:
            whale_detected = WhaleTrade(
                symbol=trade.get("symbol", ""),
                price=price,
                volume=volume,
                notional=notional,
                side=side,
                timestamp=now,
            )
            self.whale_trades.append(whale_detected)

        return whale_detected

    def _prune_old_trades(self, current_time: float) -> None:
        cutoff = current_time - self.window_seconds
        while self._trades and self._trades[0][0] < cutoff:
            ts, side, vol, notional = self._trades.popleft()
            if side == "BUY":
                self.rolling_buy_volume = max(0.0, self.rolling_buy_volume - vol)
                self.rolling_buy_notional = max(0.0, self.rolling_buy_notional - notional)
            else:
                self.rolling_sell_volume = max(0.0, self.rolling_sell_volume - vol)
                self.rolling_sell_notional = max(0.0, self.rolling_sell_notional - notional)

    @property
    def rolling_volume_delta(self) -> float:
        """Volume delta within the rolling window (Buy Volume - Sell Volume)."""
        return self.rolling_buy_volume - self.rolling_sell_volume

    @property
    def delta_ratio(self) -> float:
        """Ratio of buy notional to total notional in rolling window (0.0 to 1.0)."""
        total = self.rolling_buy_notional + self.rolling_sell_notional
        if total <= 0:
            return 0.5
        return self.rolling_buy_notional / total

    def get_summary(self) -> Dict[str, Any]:
        return {
            "rolling_buy_volume": self.rolling_buy_volume,
            "rolling_sell_volume": self.rolling_sell_volume,
            "rolling_volume_delta": self.rolling_volume_delta,
            "delta_ratio": self.delta_ratio,
            "cumulative_volume_delta": self.cumulative_volume_delta,
            "recent_whale_trades_count": len(self.whale_trades),
        }
