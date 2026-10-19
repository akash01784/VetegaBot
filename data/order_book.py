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
        self._cached_top_bids: Optional[List[Tuple[float, float]]] = None
        self._cached_top_asks: Optional[List[Tuple[float, float]]] = None
        self._dirty_cache: bool = True

    def clear(self) -> None:
        self.bids.clear()
        self.asks.clear()
        self.last_update_id = 0
        self.last_update_time = time.time()
        self._cache_best_bid = (0.0, 0.0)
        self._cache_best_ask = (0.0, 0.0)
        self._cached_top_bids = None
        self._cached_top_asks = None
        self._dirty_cache = True

    def set_snapshot(
        self, 
        bids: List[Tuple[float, float]], 
        asks: List[Tuple[float, float]], 
        update_id: int = 0
    ) -> None:
        """Replace book with full Level 2 snapshot in O(N)."""
        valid_bids = [(float(p), float(v)) for p, v in bids if float(v) > 0]
        valid_asks = [(float(p), float(v)) for p, v in asks if float(v) > 0]
        valid_bids.sort(key=lambda x: x[0], reverse=True)
        valid_asks.sort(key=lambda x: x[0])

        self.bids = dict(valid_bids)
        self.asks = dict(valid_asks)
        self._cached_top_bids = valid_bids
        self._cached_top_asks = valid_asks
        self._cache_best_bid = valid_bids[0] if valid_bids else (0.0, 0.0)
        self._cache_best_ask = valid_asks[0] if valid_asks else (0.0, 0.0)
        self.last_update_id = update_id
        self.last_update_time = time.time()
        self._dirty_cache = False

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
            sorted_p = sorted(self.bids.keys(), reverse=True)
            self._cached_top_bids = [(p, self.bids[p]) for p in sorted_p]
            best_bid_p = sorted_p[0]
            self._cache_best_bid = (best_bid_p, self.bids[best_bid_p])
        else:
            self._cached_top_bids = []
            self._cache_best_bid = (0.0, 0.0)

        if self.asks:
            sorted_ap = sorted(self.asks.keys())
            self._cached_top_asks = [(p, self.asks[p]) for p in sorted_ap]
            best_ask_p = sorted_ap[0]
            self._cache_best_ask = (best_ask_p, self.asks[best_ask_p])
        else:
            self._cached_top_asks = []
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
        """Return top N bids in O(1) slice from cached sorted array."""
        self._refresh_cache()
        if self._cached_top_bids is not None:
            return self._cached_top_bids[:depth]
        return []

    def get_top_asks(self, depth: int = 50) -> List[Tuple[float, float]]:
        """Return top N asks in O(1) slice from cached sorted array."""
        self._refresh_cache()
        if self._cached_top_asks is not None:
            return self._cached_top_asks[:depth]
        return []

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

    def calculate_top_class_imbalance(
        self,
        top_levels: int = 10,
        depth_pct: float = 0.0025,
    ) -> Dict[str, Any]:
        """
        Institutional Top-Class Order Book Imbalance Analysis:
        Evaluates Top N levels (Top 5 & Top 10), near-market micro depth,
        volume-weighted micro-price, and top-of-book pressure.
        """
        mid = self.mid_price
        bb_p, bb_v = self.best_bid
        ba_p, ba_v = self.best_ask

        if mid <= 0 or bb_p <= 0 or ba_p <= 0:
            return {
                "mid_price": mid,
                "top5_ratio": 1.0,
                "top5_norm": 0.0,
                "top10_ratio": 1.0,
                "top10_norm": 0.0,
                "depth_ratio": 1.0,
                "depth_norm": 0.0,
                "micro_price": mid,
                "micro_bias_usd": 0.0,
                "composite_score": 0.0,
                "top_bids_vol": 0.0,
                "top_asks_vol": 0.0,
            }

        # 1. Top N Levels
        top_bids = self.get_top_bids(depth=top_levels)
        top_asks = self.get_top_asks(depth=top_levels)

        # Top 5
        top5_bids_vol = sum(v for _, v in top_bids[:5])
        top5_asks_vol = sum(v for _, v in top_asks[:5])
        t5_tot = top5_bids_vol + top5_asks_vol
        top5_ratio = (top5_bids_vol / top5_asks_vol) if top5_asks_vol > 0 else (5.0 if top5_bids_vol > 0 else 1.0)
        top5_norm = ((top5_bids_vol - top5_asks_vol) / t5_tot) if t5_tot > 0 else 0.0

        # Top 10
        top10_bids_vol = sum(v for _, v in top_bids[:10])
        top10_asks_vol = sum(v for _, v in top_asks[:10])
        t10_tot = top10_bids_vol + top10_asks_vol
        top10_ratio = (top10_bids_vol / top10_asks_vol) if top10_asks_vol > 0 else (5.0 if top10_bids_vol > 0 else 1.0)
        top10_norm = ((top10_bids_vol - top10_asks_vol) / t10_tot) if t10_tot > 0 else 0.0

        # 2. Near-Market Depth (e.g. 0.25% for Gold)
        min_bid_price = mid * (1.0 - depth_pct)
        max_ask_price = mid * (1.0 + depth_pct)
        depth_bid_vol = sum(v for p, v in self.bids.items() if p >= min_bid_price)
        depth_ask_vol = sum(v for p, v in self.asks.items() if p <= max_ask_price)
        d_tot = depth_bid_vol + depth_ask_vol
        depth_ratio = (depth_bid_vol / depth_ask_vol) if depth_ask_vol > 0 else (5.0 if depth_bid_vol > 0 else 1.0)
        depth_norm = ((depth_bid_vol - depth_ask_vol) / d_tot) if d_tot > 0 else 0.0

        # 3. Micro-Price (Volume-Weighted Best Bid / Best Ask)
        # Formula: (best_bid * ask_vol + best_ask * bid_vol) / (bid_vol + ask_vol)
        best_tot = bb_v + ba_v
        if best_tot > 0:
            micro_price = (bb_p * ba_v + ba_p * bb_v) / best_tot
        else:
            micro_price = mid
        micro_bias_usd = micro_price - mid

        # 4. Composite Top-Class Imbalance Score (-1.0 to +1.0)
        composite_score = (0.45 * top5_norm) + (0.30 * top10_norm) + (0.25 * depth_norm)

        return {
            "mid_price": mid,
            "top5_ratio": round(top5_ratio, 2),
            "top5_norm": round(top5_norm, 3),
            "top10_ratio": round(top10_ratio, 2),
            "top10_norm": round(top10_norm, 3),
            "depth_ratio": round(depth_ratio, 2),
            "depth_norm": round(depth_norm, 3),
            "micro_price": round(micro_price, 2),
            "micro_bias_usd": round(micro_bias_usd, 3),
            "composite_score": round(composite_score, 3),
            "top_bids_vol": round(top10_bids_vol, 2),
            "top_asks_vol": round(top10_asks_vol, 2),
        }

