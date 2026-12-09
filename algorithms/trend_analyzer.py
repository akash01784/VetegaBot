"""
Institutional Trend & Move-Scale Analyzer.
Identifies major directional trends, momentum expansion regimes, and estimates
the potential scale of the move so SL/TP and trade exits adapt dynamically.
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import List, Dict, Any


@dataclass
class TrendState:
    direction: str  # "UP", "DOWN", or "NEUTRAL"
    strength: float  # 0.0 to 1.0
    move_scale: float  # 0.85 to 2.4 (multiplier for TP & SL breathing room)
    is_major_trend: bool
    ema_fast: float
    ema_slow: float
    displacement_atr: float
    reason: str = ""


def _ema(values: List[float], period: int) -> List[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append((v * alpha) + (out[-1] * (1.0 - alpha)))
    return out


class TrendAnalyzer:
    """
    Analyzes live candle series to classify market regime:
    - Major Trend Expansion (high directional displacement + EMA alignment)
    - Standard Trend / Range
    """

    @staticmethod
    def analyze(candles: List[Dict[str, Any]], current_price: float, atr: float) -> TrendState:
        if not candles or len(candles) < 8 or current_price <= 0 or atr <= 0:
            return TrendState(
                direction="NEUTRAL",
                strength=0.0,
                move_scale=1.0,
                is_major_trend=False,
                ema_fast=current_price,
                ema_slow=current_price,
                displacement_atr=0.0,
                reason="Insufficient candle history",
            )

        closes = [float(c["close"]) for c in candles if float(c.get("close", 0)) > 0]
        if len(closes) < 8:
            return TrendState(
                direction="NEUTRAL",
                strength=0.0,
                move_scale=1.0,
                is_major_trend=False,
                ema_fast=current_price,
                ema_slow=current_price,
                displacement_atr=0.0,
                reason="Insufficient valid closes",
            )

        # Include live current_price as latest point
        series = closes + [current_price]
        ema_fast_series = _ema(series, period=9)
        ema_slow_series = _ema(series, period=21)

        ema_fast = ema_fast_series[-1]
        ema_slow = ema_slow_series[-1]
        ema_fast_prev = ema_fast_series[-4] if len(ema_fast_series) >= 4 else ema_fast_series[0]

        ema_gap_atr = (ema_fast - ema_slow) / atr
        slope_atr = (ema_fast - ema_fast_prev) / atr

        # Multi-bar displacement over last 6 candles
        lookback_idx = max(0, len(series) - 7)
        displacement_atr = (current_price - series[lookback_idx]) / atr

        # Consecutive directional candle count (last 5)
        recent = candles[-5:]
        bull_bars = sum(1 for c in recent if float(c["close"]) > float(c["open"]))
        bear_bars = sum(1 for c in recent if float(c["close"]) < float(c["open"]))

        # Determine direction & strength
        if ema_gap_atr > 0.25 and slope_atr > 0.15 and displacement_atr > 0.8:
            direction = "UP"
            raw_strength = min(1.0, (abs(ema_gap_atr) * 0.35) + (abs(displacement_atr) * 0.25) + (bull_bars * 0.08))
        elif ema_gap_atr < -0.25 and slope_atr < -0.15 and displacement_atr < -0.8:
            direction = "DOWN"
            raw_strength = min(1.0, (abs(ema_gap_atr) * 0.35) + (abs(displacement_atr) * 0.25) + (bear_bars * 0.08))
        else:
            direction = "NEUTRAL"
            raw_strength = min(0.4, abs(ema_gap_atr) * 0.2)

        is_major = direction != "NEUTRAL" and (
            abs(displacement_atr) >= 1.5 or (raw_strength >= 0.60 and abs(ema_gap_atr) >= 0.45)
        )

        # Estimate potential move scale for dynamic SL/TP sizing
        if is_major:
            move_scale = min(2.4, 1.35 + (raw_strength * 0.85))
        elif direction != "NEUTRAL":
            move_scale = 1.15 + (raw_strength * 0.25)
        else:
            move_scale = 0.90

        return TrendState(
            direction=direction,
            strength=round(raw_strength, 2),
            move_scale=round(move_scale, 2),
            is_major_trend=is_major,
            ema_fast=round(ema_fast, 2),
            ema_slow=round(ema_slow, 2),
            displacement_atr=round(displacement_atr, 2),
            reason=(
                f"Trend={direction} | Strength={raw_strength:.0%} | Scale={move_scale:.2f}x | "
                f"Disp={displacement_atr:+.2f}xATR | EMA_Gap={ema_gap_atr:+.2f}xATR"
            ),
        )
