"""
Institutional Order Flow, Depth Imbalance, and Liquidation Mapper.
Pre-maps:
1. Big Orders / Whale Blocks across the L2 Order Book depth.
2. Multi-tier Order Book Imbalances (0.25%, 0.5%, 1.0%, 2.5%, 5.0%).
3. Estimated Liquidation Clusters (10x, 25x, 50x, 100x Long & Short Squeeze Zones).
4. Real-time Binance Futures Liquidation (forceOrder) stream tracking.
"""

from __future__ import annotations
import time
import logging
from typing import Dict, List, Optional, Any, Tuple
from dataclasses import dataclass, field

from data.order_book import OrderBook

logger = logging.getLogger("VetegaBot.OrderFlowMapper")


@dataclass
class LiquidationEvent:
    symbol: str
    side: str  # 'LONG_LIQ' or 'SHORT_LIQ'
    price: float
    volume: float
    notional_usd: float
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "price": round(self.price, 2),
            "volume": round(self.volume, 4),
            "notional_usd": round(self.notional_usd, 2),
            "timestamp": self.timestamp,
        }


@dataclass
class LiquidationZone:
    zone_type: str  # 'LONG_LIQUIDATION_ZONE' or 'SHORT_LIQUIDATION_ZONE'
    leverage_tier: str  # '100x', '50x', '25x', '10x'
    center_price: float
    range_low: float
    range_high: float
    distance_pct: float
    risk_level: str  # 'CRITICAL', 'HIGH', 'MODERATE'

    def to_dict(self) -> Dict[str, Any]:
        return {
            "zone_type": self.zone_type,
            "leverage_tier": self.leverage_tier,
            "center_price": round(self.center_price, 2),
            "range_low": round(self.range_low, 2),
            "range_high": round(self.range_high, 2),
            "distance_pct": round(self.distance_pct, 2),
            "risk_level": self.risk_level,
        }


class OrderFlowMapper:
    """
    Analyzes live depth, order tape, and liquidations to map key institutional zones in advance.
    """

    def __init__(self, max_recent_liquidations: int = 50):
        self.max_recent_liquidations = max_recent_liquidations
        self.recent_liquidations: List[LiquidationEvent] = []
        self.total_long_liq_volume_usd: float = 0.0
        self.total_short_liq_volume_usd: float = 0.0

    def add_liquidation(
        self,
        symbol: str,
        side: str,  # 'BUY' or 'SELL' in forceOrder
        price: float,
        volume: float,
        timestamp: Optional[float] = None,
    ) -> LiquidationEvent:
        """
        Record a live forceOrder from Binance Futures.
        Note: When Binance sends a forced 'SELL', a Long position was liquidated!
        When Binance sends a forced 'BUY', a Short position was liquidated!
        """
        liq_side = "LONG_LIQ" if side.upper() == "SELL" else "SHORT_LIQ"
        notional = price * volume
        ts = timestamp or time.time()

        event = LiquidationEvent(
            symbol=symbol,
            side=liq_side,
            price=price,
            volume=volume,
            notional_usd=notional,
            timestamp=ts,
        )

        self.recent_liquidations.insert(0, event)
        if len(self.recent_liquidations) > self.max_recent_liquidations:
            self.recent_liquidations.pop()

        if liq_side == "LONG_LIQ":
            self.total_long_liq_volume_usd += notional
        else:
            self.total_short_liq_volume_usd += notional

        logger.info(
            f"LIQUIDATION INTERCEPTED: {liq_side} {volume:.4f} {symbol} @ ${price:,.2f} (${notional:,.0f})"
        )
        return event

    def map_big_orders(
        self,
        book: OrderBook,
        min_notional_usd: float = 10000.0,
        max_levels: int = 8,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Scan resting order book levels to map large limit orders / whale blocks in advance.
        """
        mid = book.mid_price
        if mid <= 0:
            return [], []

        mapped_bids: List[Dict[str, Any]] = []
        for price, vol in book.bids.items():
            notional = price * vol
            if notional >= min_notional_usd:
                dist_pct = ((mid - price) / mid) * 100.0
                tier = "WHALE" if notional >= 100000.0 else ("LARGE" if notional >= 25000.0 else "MEDIUM")
                mapped_bids.append({
                    "side": "BID",
                    "price": round(price, 2),
                    "volume": round(vol, 4),
                    "notional_usd": round(notional, 2),
                    "distance_pct": round(dist_pct, 2),
                    "tier": tier,
                })

        mapped_asks: List[Dict[str, Any]] = []
        for price, vol in book.asks.items():
            notional = price * vol
            if notional >= min_notional_usd:
                dist_pct = ((price - mid) / mid) * 100.0
                tier = "WHALE" if notional >= 100000.0 else ("LARGE" if notional >= 25000.0 else "MEDIUM")
                mapped_asks.append({
                    "side": "ASK",
                    "price": round(price, 2),
                    "volume": round(vol, 4),
                    "notional_usd": round(notional, 2),
                    "distance_pct": round(dist_pct, 2),
                    "tier": tier,
                })

        # Sort by notional descending & slice
        mapped_bids.sort(key=lambda x: x["notional_usd"], reverse=True)
        mapped_asks.sort(key=lambda x: x["notional_usd"], reverse=True)
        return mapped_bids[:max_levels], mapped_asks[:max_levels]

    def map_multi_tier_imbalances(self, book: OrderBook) -> List[Dict[str, Any]]:
        """
        Calculate cumulative resting order book imbalances across multiple depth tiers
        (0.25%, 0.50%, 1.00%, 2.50%, 5.00%).
        """
        tiers = [0.0025, 0.0050, 0.0100, 0.0250, 0.0500]
        results: List[Dict[str, Any]] = []

        for d_pct in tiers:
            imb = book.calculate_imbalance(depth_pct=d_pct)
            ratio = imb.get("imbalance_ratio", 1.0)
            norm_imb = imb.get("normalized_imbalance", 0.0)
            b_notional = imb.get("bid_notional", 0.0)
            a_notional = imb.get("ask_notional", 0.0)

            if norm_imb > 0.20:
                bias_label = "HEAVY BUYING PRESSURE"
            elif norm_imb > 0.05:
                bias_label = "MODERATE BUY BIAS"
            elif norm_imb < -0.20:
                bias_label = "HEAVY SELLING PRESSURE"
            elif norm_imb < -0.05:
                bias_label = "MODERATE SELL BIAS"
            else:
                bias_label = "BALANCED / NEUTRAL"

            results.append({
                "depth_pct": round(d_pct * 100.0, 2),
                "bid_notional_usd": round(b_notional, 2),
                "ask_notional_usd": round(a_notional, 2),
                "ratio": round(ratio, 2),
                "normalized_bias": round(norm_imb, 3),
                "bias_label": bias_label,
            })

        return results

    def map_liquidation_zones(
        self,
        mid_price: float,
        atr: float,
    ) -> List[LiquidationZone]:
        """
        Calculate estimated institutional liquidation pools & stop-hunt clusters
        based on leverage tiers:
        - 100x leverage: ~0.8% - 1.0% distance
        - 50x leverage:  ~1.8% - 2.0% distance
        - 25x leverage:  ~3.8% - 4.0% distance
        - 10x leverage:  ~9.5% - 10.0% distance
        """
        if mid_price <= 0:
            return []

        tiers = [
            ("100x", 0.009, "CRITICAL"),
            ("50x", 0.019, "HIGH"),
            ("25x", 0.038, "MODERATE"),
            ("10x", 0.095, "MODERATE"),
        ]

        zones: List[LiquidationZone] = []
        band_spread = max(atr * 0.5, mid_price * 0.002)

        # 1. Long Liquidation Zones (Underneath price - long stops triggering forced selling)
        for label, pct_dist, risk in tiers:
            center = mid_price * (1.0 - pct_dist)
            zones.append(LiquidationZone(
                zone_type="LONG_LIQUIDATION_ZONE",
                leverage_tier=label,
                center_price=center,
                range_low=center - band_spread,
                range_high=center + band_spread,
                distance_pct=pct_dist * 100.0,
                risk_level=risk,
            ))

        # 2. Short Liquidation Zones (Above price - short stops triggering short squeezes)
        for label, pct_dist, risk in tiers:
            center = mid_price * (1.0 + pct_dist)
            zones.append(LiquidationZone(
                zone_type="SHORT_LIQUIDATION_ZONE",
                leverage_tier=label,
                center_price=center,
                range_low=center - band_spread,
                range_high=center + band_spread,
                distance_pct=pct_dist * 100.0,
                risk_level=risk,
            ))

        return zones

    def generate_full_map(
        self,
        book: OrderBook,
        atr: float,
        min_notional_usd: float = 10000.0,
    ) -> Dict[str, Any]:
        """
        Generate complete institutional order flow & liquidation snapshot.
        """
        mid = book.mid_price
        big_bids, big_asks = self.map_big_orders(book, min_notional_usd=min_notional_usd)
        imbalances = self.map_multi_tier_imbalances(book)
        liq_zones = self.map_liquidation_zones(mid, atr)

        recent_liq_dicts = [l.to_dict() for l in self.recent_liquidations[:10]]

        return {
            "mid_price": round(mid, 2),
            "big_bids": big_bids,
            "big_asks": big_asks,
            "imbalances": imbalances,
            "liquidation_zones": [z.to_dict() for z in liq_zones],
            "recent_liquidations": recent_liq_dicts,
            "total_long_liq_usd": round(self.total_long_liq_volume_usd, 2),
            "total_short_liq_usd": round(self.total_short_liq_volume_usd, 2),
        }

    @staticmethod
    def estimate_optimal_reach(
        action: str,
        entry_price: float,
        atr: float,
        big_bids: List[Dict[str, Any]],
        big_asks: List[Dict[str, Any]],
        liq_zones: List[Dict[str, Any]],
        base_move_scale: float = 1.0,
    ) -> Tuple[float, float, str]:
        """
        Calculate the optimal market reach (target price) and refined move_scale
        from opposing institutional whale walls and liquidation clusters.
        Returns: (target_reach_price, refined_move_scale, reason)
        """
        if entry_price <= 0 or atr <= 0:
            return 0.0, base_move_scale, ""

        act = action.upper()
        min_reach = 1.8 * atr
        max_reach = 8.0 * atr

        if act == "BUY":
            # Opposing ASK walls above entry
            valid_asks = [
                w for w in big_asks
                if min_reach <= (float(w.get("price", 0.0)) - entry_price) <= max_reach
            ]
            if valid_asks:
                # Target just ahead of the strongest/nearest opposing sell wall
                valid_asks.sort(key=lambda w: float(w.get("price", 0.0)))
                target_wall = valid_asks[0]
                wall_p = float(target_wall["price"])
                reach_p = round(wall_p - (0.15 * atr), 2)
                reach_atr = (reach_p - entry_price) / atr
                scale = max(base_move_scale, min(2.4, reach_atr / 3.0))
                return reach_p, round(scale, 2), f"Ask Wall Magnet @ {wall_p:.2f} (+{reach_atr:.1f}x ATR)"

            # Otherwise look for Short Squeeze Liquidation Zone above entry
            short_liqs = [
                z for z in liq_zones
                if z.get("zone_type") == "SHORT_LIQUIDATION_ZONE"
                and (2.0 * atr) <= (float(z.get("center_price", 0.0)) - entry_price) <= max_reach
            ]
            if short_liqs:
                short_liqs.sort(key=lambda z: float(z.get("center_price", 0.0)))
                z_p = float(short_liqs[0]["center_price"])
                reach_atr = (z_p - entry_price) / atr
                scale = max(base_move_scale, min(2.4, reach_atr / 3.0))
                return round(z_p, 2), round(scale, 2), f"Short-Squeeze Liq Pool @ {z_p:.2f} (+{reach_atr:.1f}x ATR)"

        elif act == "SELL":
            # Opposing BID walls below entry
            valid_bids = [
                w for w in big_bids
                if min_reach <= (entry_price - float(w.get("price", 0.0))) <= max_reach
            ]
            if valid_bids:
                # Target just above the nearest opposing buy wall
                valid_bids.sort(key=lambda w: float(w.get("price", 0.0)), reverse=True)
                target_wall = valid_bids[0]
                wall_p = float(target_wall["price"])
                reach_p = round(wall_p + (0.15 * atr), 2)
                reach_atr = (entry_price - reach_p) / atr
                scale = max(base_move_scale, min(2.4, reach_atr / 3.0))
                return reach_p, round(scale, 2), f"Bid Wall Magnet @ {wall_p:.2f} (+{reach_atr:.1f}x ATR)"

            # Otherwise look for Long Flush Liquidation Zone below entry
            long_liqs = [
                z for z in liq_zones
                if z.get("zone_type") == "LONG_LIQUIDATION_ZONE"
                and (2.0 * atr) <= (entry_price - float(z.get("center_price", 0.0))) <= max_reach
            ]
            if long_liqs:
                long_liqs.sort(key=lambda z: float(z.get("center_price", 0.0)), reverse=True)
                z_p = float(long_liqs[0]["center_price"])
                reach_atr = (entry_price - z_p) / atr
                scale = max(base_move_scale, min(2.4, reach_atr / 3.0))
                return round(z_p, 2), round(scale, 2), f"Long-Flush Liq Pool @ {z_p:.2f} (+{reach_atr:.1f}x ATR)"

        return 0.0, base_move_scale, ""
