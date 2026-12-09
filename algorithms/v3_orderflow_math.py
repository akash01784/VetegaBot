"""
Order Flow Big Order & Big Absorption Imbalance Level V3 — Mathematical Engine.
Implements O(1) memory ring-buffers for:
1. Footprint Bar Delta (Δ_t) & Cumulative Volume Delta (CVD_t).
2. Confirmation 1 (C1): Diagonal Order Flow Imbalance Stack (N_stack >= 3, R_imb >= 3.0).
3. Confirmation 2 (C2): Big Order Z-Score Anomaly (Z_order >= 2.5 within ±2 ticks of C1 zone).
4. Confirmation 3 (C3): 95th-Percentile Absorption Ratio (Φ_abs) & Exhaustion Close Filter.
"""

from __future__ import annotations
import math
from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Any, Deque

from data.order_book import OrderBook


@dataclass
class V3ConfirmationResult:
    c1_pass: bool
    c1_direction: str  # "BUY", "SELL", or "NEUTRAL"
    c1_stack_count: int
    c1_zone_low: float
    c1_zone_high: float

    c2_pass: bool
    c2_z_score: float
    c2_big_order_price: float
    c2_big_order_usd: float

    c3_pass: bool
    c3_absorption_ratio: float
    c3_absorption_pct: float  # percentile rank 0-100
    c3_wick_ratio: float
    c3_absorption_extreme: float  # extreme low (BUY) or extreme high (SELL)
    bar_delta: float
    cvd: float
    all_confirmed: bool
    action: str  # "BUY", "SELL", or "NONE"
    c3_direction: str = "NEUTRAL"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "c1_pass": self.c1_pass,
            "c1_direction": self.c1_direction,
            "c1_stack_count": self.c1_stack_count,
            "c1_zone": [round(self.c1_zone_low, 2), round(self.c1_zone_high, 2)],
            "c2_pass": self.c2_pass,
            "c2_z_score": round(self.c2_z_score, 2),
            "c2_big_order_price": round(self.c2_big_order_price, 2),
            "c2_big_order_usd": round(self.c2_big_order_usd, 0),
            "c3_pass": self.c3_pass,
            "c3_direction": self.c3_direction,
            "c3_absorption_ratio": round(self.c3_absorption_ratio, 2),
            "c3_absorption_pct": round(self.c3_absorption_pct, 1),
            "c3_wick_ratio": round(self.c3_wick_ratio, 2),
            "c3_absorption_extreme": round(self.c3_absorption_extreme, 2),
            "bar_delta": round(self.bar_delta, 4),
            "cvd": round(self.cvd, 4),
            "all_confirmed": self.all_confirmed,
            "action": self.action,
        }


class V3OrderFlowMathEngine:
    """
    O(1) Ring-Buffer Mathematical Engine for the 3-Confirmation V3 Strategy.
    """

    def __init__(self, window_size: int = 50):
        self.window_size = window_size
        self.cvd: float = 0.0
        self.current_bar_ask_vol: float = 0.0
        self.current_bar_bid_vol: float = 0.0
        self._last_bar_ts: float = 0.0

        self._bar_deltas: Deque[float] = deque(maxlen=window_size)
        self._order_volumes: Deque[float] = deque(maxlen=window_size)
        self._abs_ratios: Deque[float] = deque(maxlen=window_size)

    def record_trade(self, volume: float, is_buyer_maker: bool, bar_timestamp: float = 0.0) -> None:
        """
        Update Footprint Ask/Bid volume, Bar Delta, and CVD.
        is_buyer_maker=False -> Aggressive Buy (executed at Ask).
        is_buyer_maker=True  -> Aggressive Sell (executed at Bid).
        """
        if volume <= 0:
            return
        if bar_timestamp > 0 and self._last_bar_ts > 0 and bar_timestamp != self._last_bar_ts:
            bar_delta = self.current_bar_ask_vol - self.current_bar_bid_vol
            self._bar_deltas.append(bar_delta)
            self.current_bar_ask_vol = 0.0
            self.current_bar_bid_vol = 0.0

        if bar_timestamp > 0:
            self._last_bar_ts = bar_timestamp

        if is_buyer_maker:
            self.current_bar_bid_vol += volume
            self.cvd -= volume
        else:
            self.current_bar_ask_vol += volume
            self.cvd += volume

    @property
    def current_bar_delta(self) -> float:
        return self.current_bar_ask_vol - self.current_bar_bid_vol

    def _delta_std(self) -> float:
        if len(self._bar_deltas) < 4:
            return 1.0
        mean_d = sum(self._bar_deltas) / len(self._bar_deltas)
        var_d = sum((x - mean_d) ** 2 for x in self._bar_deltas) / len(self._bar_deltas)
        return max(math.sqrt(var_d), 1e-6)

    @staticmethod
    def detect_diagonal_imbalance_stack(
        book: OrderBook,
        r_imb: float = 3.0,
        min_stack: int = 3,
    ) -> Tuple[bool, str, int, float, float]:
        """
        Confirmation 1 (C1): Diagonal Order Flow Imbalance Stack.
        - Bullish: V_ask(p) / V_bid(p-1) >= R_imb for >= min_stack consecutive levels.
        - Bearish: V_bid(p) / V_ask(p+1) >= R_imb for >= min_stack consecutive levels.
        Returns: (passed, direction, max_stack_count, zone_low, zone_high)
        """
        bids = book.get_top_bids(25)  # descending price
        asks = book.get_top_asks(25)  # ascending price
        if len(bids) < min_stack + 1 or len(asks) < min_stack + 1:
            return False, "NEUTRAL", 0, 0.0, 0.0

        # Check Bullish Diagonal Stack (comparing ascending ask[k] vs bid[k])
        # Note: bids[0] is highest bid, asks[0] is lowest ask; align by index step across inside book
        bull_run = 0
        best_bull_run = 0
        bull_low, bull_high = 0.0, 0.0
        cur_low = 0.0

        pair_count = min(len(bids), len(asks))
        for k in range(pair_count):
            ask_p, ask_v = asks[k]
            _, bid_v_below = bids[k]
            ratio = ask_v / max(bid_v_below, 1e-9)
            if ratio >= r_imb and ask_v > 0:
                if bull_run == 0:
                    cur_low = ask_p
                bull_run += 1
                if bull_run > best_bull_run:
                    best_bull_run = bull_run
                    bull_low = cur_low
                    bull_high = ask_p
            else:
                bull_run = 0

        # Check Bearish Diagonal Stack (comparing bid[k] vs ask[k])
        bear_run = 0
        best_bear_run = 0
        bear_low, bear_high = 0.0, 0.0
        cur_high = 0.0

        for k in range(pair_count):
            bid_p, bid_v = bids[k]
            _, ask_v_above = asks[k]
            ratio = bid_v / max(ask_v_above, 1e-9)
            if ratio >= r_imb and bid_v > 0:
                if bear_run == 0:
                    cur_high = bid_p
                bear_run += 1
                if bear_run > best_bear_run:
                    best_bear_run = bear_run
                    bear_high = cur_high
                    bear_low = bid_p
            else:
                bear_run = 0

        if best_bull_run >= min_stack and best_bull_run >= best_bear_run:
            return True, "BUY", best_bull_run, bull_low, bull_high
        if best_bear_run >= min_stack and best_bear_run > best_bull_run:
            return True, "SELL", best_bear_run, bear_low, bear_high

        return False, "NEUTRAL", max(best_bull_run, best_bear_run), 0.0, 0.0

    def detect_big_order_zscore(
        self,
        book: OrderBook,
        zone_low: float,
        zone_high: float,
        atr: float,
        z_threshold: float = 2.5,
        min_whale_usd: float = 10000.0,
    ) -> Tuple[bool, float, float, float]:
        """
        Confirmation 2 (C2): Big Order Z-Score Anomaly inside or near C1 Imbalance Zone.
        Returns: (passed, z_score, order_price, order_usd)
        """
        levels = book.get_top_bids(30) + book.get_top_asks(30)
        if not levels:
            return False, 0.0, 0.0, 0.0

        notionals = [p * q for p, q in levels if p > 0 and q > 0]
        if not notionals:
            return False, 0.0, 0.0, 0.0

        max_usd = max(notionals)
        self._order_volumes.append(max_usd)

        # Compute Z-score over rolling window (or current book if warming up)
        ref = list(self._order_volumes) if len(self._order_volumes) >= 5 else notionals
        mean_v = sum(ref) / len(ref)
        var_v = sum((x - mean_v) ** 2 for x in ref) / len(ref)
        std_v = max(math.sqrt(var_v), 1e-6)

        # Find largest order inside or within ±0.5*ATR of C1 zone (or best in book if no C1 zone)
        tol = max(0.5 * atr, 0.25)
        best_p, best_usd, best_z = 0.0, 0.0, 0.0
        for p, q in levels:
            usd = p * q
            in_zone = (zone_low <= 0) or ((zone_low - tol) <= p <= (zone_high + tol))
            if in_zone and usd > best_usd:
                best_usd = usd
                best_p = p
                best_z = (usd - mean_v) / std_v

        passed = best_usd >= min_whale_usd and best_z >= z_threshold
        return passed, best_z, best_p, best_usd

    def detect_absorption_and_exhaustion(
        self,
        direction: str,
        candles: List[Dict[str, Any]],
        total_volume: float,
        abs_percentile: float = 95.0,
        append_history: bool = True,
    ) -> Tuple[bool, float, float, float, float]:
        """
        Confirmation 3 (C3): Absorption Ratio Φ_abs >= 95th percentile + Exhaustion Wick Close.
        Returns: (passed, abs_ratio, percentile_rank, wick_close_ratio, extreme_price)
        """
        if not candles or len(candles) < 2:
            return False, 0.0, 0.0, 0.0, 0.0

        cur = candles[-1]
        prev = candles[-2]
        c_open = float(cur.get("open", 0.0))
        c_high = float(cur.get("high", 0.0))
        c_low = float(cur.get("low", 0.0))
        c_close = float(cur.get("close", 0.0))
        prev_low = float(prev.get("low", c_low))
        prev_high = float(prev.get("high", c_high))

        vol = total_volume if total_volume > 0 else float(cur.get("volume", 1.0))
        body = abs(c_close - c_open)
        eps = max((c_high - c_low) * 0.05, 1e-6)
        phi_abs = vol / (body + eps)
        if append_history:
            self._abs_ratios.append(phi_abs)

        # Percentile rank in rolling history
        sorted_r = sorted(self._abs_ratios)
        below = sum(1 for x in sorted_r if x <= phi_abs)
        pct_rank = (below / len(sorted_r)) * 100.0 if sorted_r else 100.0
        pct_ok = pct_rank >= abs_percentile or len(self._abs_ratios) < 5

        bar_range = max(c_high - c_low, 1e-6)
        delta_now = self.current_bar_delta
        delta_sigma = self._delta_std() * 0.5  # accessible threshold in live/backtest

        if direction == "BUY":
            wick_ratio = (c_close - c_low) / bar_range
            tested_low = c_low <= prev_low or wick_ratio >= 0.65
            neg_delta = delta_now < -delta_sigma or len(self._bar_deltas) == 0
            passed = pct_ok and tested_low and neg_delta and (wick_ratio >= 0.65)
            return passed, phi_abs, pct_rank, wick_ratio, c_low

        elif direction == "SELL":
            wick_ratio = (c_high - c_close) / bar_range
            tested_high = c_high >= prev_high or wick_ratio >= 0.65
            pos_delta = delta_now > delta_sigma or len(self._bar_deltas) == 0
            passed = pct_ok and tested_high and pos_delta and (wick_ratio >= 0.65)
            return passed, phi_abs, pct_rank, wick_ratio, c_high

        return False, phi_abs, pct_rank, 0.0, 0.0

    def evaluate_3_confirmations(
        self,
        book: OrderBook,
        candles: List[Dict[str, Any]],
        atr: float,
        r_imb: float = 3.0,
        min_stack: int = 3,
        z_threshold: float = 2.5,
        abs_percentile: float = 95.0,
        min_whale_usd: float = 10000.0,
    ) -> V3ConfirmationResult:
        """
        Evaluate all 3 Mathematical Confirmations together.
        ALL 3 (C1 + C2 + C3) must be True for an entry signal.
        """
        c1_ok, c1_dir, stack_cnt, z_low, z_high = self.detect_diagonal_imbalance_stack(
            book=book, r_imb=r_imb, min_stack=min_stack
        )
        c2_ok, z_ord, ord_p, ord_usd = self.detect_big_order_zscore(
            book=book, zone_low=z_low, zone_high=z_high, atr=atr,
            z_threshold=z_threshold, min_whale_usd=min_whale_usd,
        )
        total_v = self.current_bar_ask_vol + self.current_bar_bid_vol
        if c1_dir in ("BUY", "SELL"):
            c3_dir = c1_dir
            c3_ok, phi_abs, pct_rank, wick_r, abs_ext = self.detect_absorption_and_exhaustion(
                direction=c1_dir,
                candles=candles,
                total_volume=total_v,
                abs_percentile=abs_percentile,
            )
        else:
            # Check BOTH sides symmetrically so bearish exhaustion drops aren't blind when C1 is neutral
            b_ok, b_phi, b_pct, b_wick, b_ext = self.detect_absorption_and_exhaustion(
                direction="BUY", candles=candles, total_volume=total_v, abs_percentile=abs_percentile, append_history=True
            )
            s_ok, s_phi, s_pct, s_wick, s_ext = self.detect_absorption_and_exhaustion(
                direction="SELL", candles=candles, total_volume=total_v, abs_percentile=abs_percentile, append_history=False
            )
            if (s_ok and not b_ok) or (s_wick > b_wick and (s_ok or not b_ok)):
                c3_dir, c3_ok, phi_abs, pct_rank, wick_r, abs_ext = "SELL", s_ok, s_phi, s_pct, s_wick, s_ext
            else:
                c3_dir, c3_ok, phi_abs, pct_rank, wick_r, abs_ext = ("BUY" if b_ok else "NEUTRAL"), b_ok, b_phi, b_pct, b_wick, b_ext

        all_ok = c1_ok and c2_ok and c3_ok and c1_dir in ("BUY", "SELL")
        return V3ConfirmationResult(
            c1_pass=c1_ok,
            c1_direction=c1_dir,
            c1_stack_count=stack_cnt,
            c1_zone_low=z_low,
            c1_zone_high=z_high,
            c2_pass=c2_ok,
            c2_z_score=z_ord,
            c2_big_order_price=ord_p,
            c2_big_order_usd=ord_usd,
            c3_pass=c3_ok,
            c3_direction=c3_dir if c3_ok else (c3_dir if c3_dir != "NEUTRAL" else c1_dir),
            c3_absorption_ratio=phi_abs,
            c3_absorption_pct=pct_rank,
            c3_wick_ratio=wick_r,
            c3_absorption_extreme=abs_ext,
            bar_delta=self.current_bar_delta,
            cvd=self.cvd,
            all_confirmed=all_ok,
            action=c1_dir if all_ok else "NONE",
        )
