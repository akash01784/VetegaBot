"""
Liquidity Wall Detector (Support & Resistance Institutional Block Identification).
Scans Level 2 Order Book for abnormally large limit orders (> 3 std dev above rolling average)
and monitors wall status (strengthening, absorbing, or pulled/cancelled).
"""

from __future__ import annotations
import time
from typing import Dict, List, Tuple, Optional
from dataclasses import dataclass
import numpy as np


@dataclass
class LiquidityWall:
    wall_type: str  # 'BID' (Support) or 'ASK' (Resistance)
    price: float
    volume: float
    notional: float
    z_score: float
    distance_pct: float
    detected_time: float
    last_seen_time: float
    is_active: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "wall_type": self.wall_type,
            "price": self.price,
            "volume": self.volume,
            "notional": self.notional,
            "z_score": round(self.z_score, 2),
            "distance_pct": round(self.distance_pct * 100, 3),
            "detected_time": self.detected_time,
            "last_seen_time": self.last_seen_time,
            "is_active": self.is_active,
        }


class LiquidityWallDetector:
    """
    Statistically analyzes order book depth to detect massive institutional limit orders.
    """

    def __init__(
        self,
        std_multiplier: float = 3.0,
        min_notional_usd: float = 250000.0,
        scan_depth_pct: float = 0.05,  # Scan within 5% of mid price
    ):
        self.std_multiplier = std_multiplier
        self.min_notional_usd = min_notional_usd
        self.scan_depth_pct = scan_depth_pct

        self.active_bid_walls: Dict[float, LiquidityWall] = {}
        self.active_ask_walls: Dict[float, LiquidityWall] = {}
        self.pulled_walls: List[LiquidityWall] = []

    def scan(
        self,
        bids: Dict[float, float],
        asks: Dict[float, float],
        mid_price: float,
    ) -> Tuple[List[LiquidityWall], List[LiquidityWall], List[LiquidityWall]]:
        """
        Scan bids and asks for walls.
        Returns (current_bid_walls, current_ask_walls, newly_pulled_walls).
        """
        now = time.time()
        if mid_price <= 0 or (not bids and not asks):
            return [], [], []

        # 1. Filter within scan_depth_pct
        min_bid_price = mid_price * (1.0 - self.scan_depth_pct)
        max_ask_price = mid_price * (1.0 + self.scan_depth_pct)

        valid_bids = [(p, v) for p, v in bids.items() if p >= min_bid_price]
        valid_asks = [(p, v) for p, v in asks.items() if p <= max_ask_price]

        # 2. Analyze Bids (Support Walls)
        detected_bids: Dict[float, LiquidityWall] = {}
        if len(valid_bids) >= 5:
            bid_vols = np.array([v for _, v in valid_bids], dtype=np.float64)
            b_mean = float(np.mean(bid_vols))
            b_std = float(np.std(bid_vols))
            threshold_vol = b_mean + (self.std_multiplier * b_std) if b_std > 0 else b_mean * 3.0

            for p, v in valid_bids:
                notional = p * v
                if v >= threshold_vol and notional >= self.min_notional_usd:
                    z = (v - b_mean) / b_std if b_std > 0 else 3.0
                    dist = (mid_price - p) / mid_price
                    detected_bids[p] = LiquidityWall(
                        wall_type="BID",
                        price=p,
                        volume=v,
                        notional=notional,
                        z_score=z,
                        distance_pct=dist,
                        detected_time=self.active_bid_walls.get(p, LiquidityWall("BID", p, v, notional, z, dist, now, now)).detected_time,
                        last_seen_time=now,
                        is_active=True,
                    )

        # 3. Analyze Asks (Resistance Walls)
        detected_asks: Dict[float, LiquidityWall] = {}
        if len(valid_asks) >= 5:
            ask_vols = np.array([v for _, v in valid_asks], dtype=np.float64)
            a_mean = float(np.mean(ask_vols))
            a_std = float(np.std(ask_vols))
            threshold_vol = a_mean + (self.std_multiplier * a_std) if a_std > 0 else a_mean * 3.0

            for p, v in valid_asks:
                notional = p * v
                if v >= threshold_vol and notional >= self.min_notional_usd:
                    z = (v - a_mean) / a_std if a_std > 0 else 3.0
                    dist = (p - mid_price) / mid_price
                    detected_asks[p] = LiquidityWall(
                        wall_type="ASK",
                        price=p,
                        volume=v,
                        notional=notional,
                        z_score=z,
                        distance_pct=dist,
                        detected_time=self.active_ask_walls.get(p, LiquidityWall("ASK", p, v, notional, z, dist, now, now)).detected_time,
                        last_seen_time=now,
                        is_active=True,
                    )

        # 4. Check for pulled / cancelled walls
        newly_pulled: List[LiquidityWall] = []
        for p, wall in list(self.active_bid_walls.items()):
            if p not in detected_bids:
                # Wall is either pulled or executed
                wall.is_active = False
                newly_pulled.append(wall)
                self.pulled_walls.append(wall)

        for p, wall in list(self.active_ask_walls.items()):
            if p not in detected_asks:
                wall.is_active = False
                newly_pulled.append(wall)
                self.pulled_walls.append(wall)

        # Limit pulled walls history
        if len(self.pulled_walls) > 100:
            self.pulled_walls = self.pulled_walls[-100:]

        self.active_bid_walls = detected_bids
        self.active_ask_walls = detected_asks

        # Sorted lists
        sorted_bids = sorted(detected_bids.values(), key=lambda w: w.price, reverse=True)
        sorted_asks = sorted(detected_asks.values(), key=lambda w: w.price)

        return sorted_bids, sorted_asks, newly_pulled
