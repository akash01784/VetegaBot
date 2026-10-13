"""
High-performance Level 2 Local Order Book and Depth Analytics.
Maintains live bid/ask books, calculates order book imbalance within +/- 1% range,
and tracks liquidity walls.
"""

from __future__ import annotations
import time
from typing import Dict, List, Tuple, Optional
import numpy as np


class OrderBookLevel:
    __slots__ = ("price", "volume", "notional", "timestamp")

    def __init__(self, price: float, volume: float, timestamp: float = 0.0):
        self.price = price
        self.volume = volume
        self.notional = price * volume
        self.timestamp = timestamp or time.time()


class OrderBook:
    """
    Real-time Level 2 Order Book maintaining sorted bids and asks.
    Supports delta updates, snapshot resets, and high-frequency queries.
    """

    def __init__(self, symbol: str = "BTCUSDT"):
        self.symbol = symbol
        self.bids: Dict[float, float] = {}  # price -> volume
        self.asks: Dict[float, float] = {}  # price -> volume
        self.last_update_id: int = 0
        self.last_update_time: float = 0.0
        self._cache_best_bid: Tuple[float, float] = (0.0, 0.0)
        self._cache_best_ask: Tuple[float, float] = (0.0, 0.0)
        self._dirty_cache: bool = True

    def clear(self) -> None:
        self.bids.clear()
        self.asks.clear()
        self.last_update_id = 0
        self.last_update_time = time.time()
        self._cache_best_bid = (0.0, 0.0)
        self._cache_best_ask = (0.0, 0.0)
        self._dirty_cache = True

    def set_snapshot(
        self, 
        bids: List[Tuple[float, float]], 
        asks: List[Tuple[float, float]], 
        update_id: int = 0
    ) -> None:
        """Replace book with full Level 2 snapshot."""
        self.bids = {float(p): float(v) for p, v in bids if float(v) > 0}
        self.asks = {float(p): float(v) for p, v in asks if float(v) > 0}
        self.last_update_id = update_id
        self.last_update_time = time.time()
        self._dirty_cache = True

    def update_bid(self, price: float, volume: float) -> None:
        price = float(price)
        volume = float(volume)
        if volume <= 0:
            self.bids.pop(price, None)
        else:
            self.bids[price] = volume
        self._dirty_cache = True
        self.last_update_time = time.time()

    def update_ask(self, price: float, volume: float) -> None:
        price = float(price)
        volume = float(volume)
        if volume <= 0:
            self.asks.pop(price, None)
        else:
            self.asks[price] = volume
        self._dirty_cache = True
        self.last_update_time = time.time()

    def apply_deltas(
        self, 
        bids: List[Tuple[float, float]], 
        asks: List[Tuple[float, float]], 
        update_id: int = 0
    ) -> None:
        for p, v in bids:
            self.update_bid(p, v)
        for p, v in asks:
            self.update_ask(p, v)
        if update_id > 0:
            self.last_update_id = update_id

    def _refresh_cache(self) -> None:
        if not self._dirty_cache:
            return
        if self.bids:
            best_bid_p = max(self.bids.keys())
            self._cache_best_bid = (best_bid_p, self.bids[best_bid_p])
        else:
            self._cache_best_bid = (0.0, 0.0)

        if self.asks:
            best_ask_p = min(self.asks.keys())
            self._cache_best_ask = (best_ask_p, self.asks[best_ask_p])
        else:
            self._cache_best_ask = (0.0, 0.0)

        self._dirty_cache = False

    @property
    def best_bid(self) -> Tuple[float, float]:
        self._refresh_cache()
        return self._cache_best_bid

    @property
    def best_ask(self) -> Tuple[float, float]:
        self._refresh_cache()
        return self._cache_best_ask

    @property
    def mid_price(self) -> float:
        bb_p, _ = self.best_bid
        ba_p, _ = self.best_ask
        if bb_p > 0 and ba_p > 0:
            return (bb_p + ba_p) / 2.0
        return bb_p if bb_p > 0 else ba_p

    @property
    def spread(self) -> float:
        bb_p, _ = self.best_bid
        ba_p, _ = self.best_ask
        if bb_p > 0 and ba_p > 0:
            return max(0.0, ba_p - bb_p)
        return 0.0

    def get_top_bids(self, depth: int = 50) -> List[Tuple[float, float]]:
        """Return top N bids sorted descending by price (highest price first)."""
        sorted_prices = sorted(self.bids.keys(), reverse=True)[:depth]
        return [(p, self.bids[p]) for p in sorted_prices]

    def get_top_asks(self, depth: int = 50) -> List[Tuple[float, float]]:
        """Return top N asks sorted ascending by price (lowest price first)."""
        sorted_prices = sorted(self.asks.keys())[:depth]
        return [(p, self.asks[p]) for p in sorted_prices]

    def calculate_imbalance(self, depth_pct: float = 0.01) -> Dict[str, float]:
        """
        Calculate resting order book imbalance within depth_pct of mid price (default 1%).
        Returns:
            - mid_price
            - bid_volume: total bid volume within 1%
            - ask_volume: total ask volume within 1%
            - imbalance_ratio: bid_volume / (ask_volume + 1e-9)
            - normalized_imbalance: (bid_vol - ask_vol) / (bid_vol + ask_vol) [-1.0 to +1.0]
        """
        mid = self.mid_price
        if mid <= 0:
            return {
                "mid_price": 0.0,
                "bid_volume": 0.0,
                "ask_volume": 0.0,
                "imbalance_ratio": 1.0,
                "normalized_imbalance": 0.0,
                "bid_notional": 0.0,
                "ask_notional": 0.0,
            }

        min_bid_price = mid * (1.0 - depth_pct)
        max_ask_price = mid * (1.0 + depth_pct)

        bid_vol = 0.0
        bid_notional = 0.0
        for p, v in self.bids.items():
            if p >= min_bid_price:
                bid_vol += v
                bid_notional += p * v

        ask_vol = 0.0
        ask_notional = 0.0
        for p, v in self.asks.items():
            if p <= max_ask_price:
                ask_vol += v
                ask_notional += p * v

        total_vol = bid_vol + ask_vol
        ratio = (bid_vol / ask_vol) if ask_vol > 0 else (10.0 if bid_vol > 0 else 1.0)
        normalized = ((bid_vol - ask_vol) / total_vol) if total_vol > 0 else 0.0

        return {
            "mid_price": mid,
            "bid_volume": bid_vol,
            "ask_volume": ask_vol,
            "bid_notional": bid_notional,
            "ask_notional": ask_notional,
            "imbalance_ratio": ratio,
            "normalized_imbalance": normalized,
        }
