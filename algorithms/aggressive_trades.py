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
        vpin_bucket_notional: Optional[float] = None,
        vpin_window_buckets: int = 20,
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

        # Volume-Synchronized Probability of Informed Trading (VPIN) buckets in USD notional
        self.vpin_bucket_notional: float = float(
            vpin_bucket_notional if (vpin_bucket_notional and vpin_bucket_notional > 0)
            else max(1000.0, whale_notional_threshold * 0.5)
        )
        self._vpin_buckets: deque = deque(maxlen=max(5, int(vpin_window_buckets)))
        self._cur_bucket_buy: float = 0.0
        self._cur_bucket_sell: float = 0.0

    def add_trade(self, trade: Dict[str, Any]) -> Optional[WhaleTrade]:
        """
        Process a new market trade.
        Returns WhaleTrade if the trade exceeds whale_notional_threshold, else None.
        """
        now = trade.get("timestamp", time.time())
        raw_side = trade.get("side")
        if raw_side is not None and str(raw_side).strip():
            side = str(raw_side).strip().upper()
        elif "is_buyer_maker" in trade:
            side = "SELL" if bool(trade.get("is_buyer_maker")) else "BUY"
        else:
            side = "BUY"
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
        self._update_vpin_buckets(side=side, notional=notional)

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

    def _update_vpin_buckets(self, side: str, notional: float) -> None:
        """Partition incoming notional volume into fixed-size VPIN buckets."""
        if notional <= 0 or self.vpin_bucket_notional <= 0:
            return
        rem = notional
        cap = self.vpin_bucket_notional
        while rem > 1e-9:
            filled = self._cur_bucket_buy + self._cur_bucket_sell
            space = max(0.0, cap - filled)
            take = min(rem, space)
            if side == "BUY":
                self._cur_bucket_buy += take
            else:
                self._cur_bucket_sell += take
            rem -= take
            if (self._cur_bucket_buy + self._cur_bucket_sell) >= cap - 1e-9:
                imb = abs(self._cur_bucket_buy - self._cur_bucket_sell) / cap
                self._vpin_buckets.append(min(1.0, imb))
                self._cur_bucket_buy = 0.0
                self._cur_bucket_sell = 0.0

    @property
    def vpin(self) -> float:
        """
        Volume-Synchronized Probability of Informed Trading in [0.0, 1.0].
        High values (>= 0.70) signal heavily one-sided / informed toxic order flow.
        """
        if self._vpin_buckets:
            return round(sum(self._vpin_buckets) / len(self._vpin_buckets), 4)
        cur_tot = self._cur_bucket_buy + self._cur_bucket_sell
        if cur_tot >= 0.25 * self.vpin_bucket_notional:
            return round(abs(self._cur_bucket_buy - self._cur_bucket_sell) / cur_tot, 4)
        return 0.0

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
            "vpin": self.vpin,
        }
