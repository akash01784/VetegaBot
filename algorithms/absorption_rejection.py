"""
Institutional Real-Time Big Absorption & Top-Class Rejection Point Engine.

Synthesizes quantitative models from institutional order-flow platforms and
market-microstructure literature:
  1. Bookmap Volume Burst (mu + k * sigma) & Price-Escape Stall.
  2. ATAS Effort-vs-Result Absorption Ratio & Exhaustion Delta Trap.
  3. Quantower HVN Wick Saturation & Structural Wall/Sweep Confluence.
  4. Kyle's Lambda (price impact per unit volume) Suppression Ratio.
  5. CME Iceberg Replenishment Tracking & Top-Class Rejection Triggering.

Used by both TradingBrain / CoreTradingEngine (live signals & SL anchoring)
and ChartTab (real-time bubble & rejection point visualization) to keep math
100% consistent and DRY.
"""

from __future__ import annotations

import math
import statistics
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple


EPS = 1e-9


@dataclass
class RejectionPointSignal:
    """Confirmed Top-Class Rejection inflection point where price drops/bounces."""

    action: str  # "BUY" or "SELL"
    trigger_price: float
    absorption_zone_price: float
    structural_sl: float
    score: float
    vol_mult: float
    wick_ratio: float
    kyle_lambda_ratio: float
    iceberg_refills: int
    tags: List[str] = field(default_factory=list)
    bar_timestamp: float = 0.0
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "trigger_price": round(self.trigger_price, 4),
            "absorption_zone_price": round(self.absorption_zone_price, 4),
            "structural_sl": round(self.structural_sl, 4),
            "score": round(self.score, 4),
            "vol_mult": round(self.vol_mult, 2),
            "wick_ratio": round(self.wick_ratio, 3),
            "kyle_lambda_ratio": round(self.kyle_lambda_ratio, 3),
            "iceberg_refills": int(self.iceberg_refills),
            "tags": list(self.tags),
            "bar_timestamp": float(self.bar_timestamp),
            "reason": self.reason,
        }


@dataclass
class RealTimeAbsorptionState:
    """Real-time tick/L2 absorption and top-class rejection state."""

    absorption_type: str = "NONE"  # "NONE", "BULLISH_ABSORPTION", "BEARISH_ABSORPTION"
    absorption_strength: float = 0.0
    absorption_efficiency: float = 0.0
    absorption_price: float = 0.0
    kyle_lambda: float = 0.0
    kyle_lambda_ratio: float = 1.0
    iceberg_refill_count: int = 0
    volume_sigma_z: float = 0.0
    price_stall_score: float = 0.0
    rejection_point: Optional[RejectionPointSignal] = None


def compute_kyle_lambda(
    price_deltas: Sequence[float],
    volumes: Sequence[float],
) -> Tuple[float, float, float]:
    """
    Compute Kyle's Lambda (price impact per unit volume):
        lambda_i = |delta_P_i| / max(volume_i, EPS)

    Compares the most recent window (last element / 3-sample burst) against the
    historical median baseline. A suppression ratio <= 0.50 during high volume
    indicates passive institutional limit orders absorbing aggressive flow.

    Returns:
        (lambda_local, lambda_baseline, suppression_ratio)
    """
    pairs = [
        (abs(float(dp)), max(0.0, float(v)))
        for dp, v in zip(price_deltas, volumes)
        if float(v) > 0.0
    ]
    if not pairs:
        return 0.0, 0.0, 1.0

    lambdas = [dp / max(v, EPS) for dp, v in pairs]
    lambda_local = lambdas[-1]
    if len(lambdas) == 1:
        return lambda_local, lambda_local, 1.0

    hist = lambdas[:-1]
    pos_hist = [x for x in hist if x > 0.0]
    lambda_base = statistics.median(pos_hist) if pos_hist else max(statistics.mean(hist), EPS)
    if lambda_base <= EPS:
        return lambda_local, 0.0, 1.0
    ratio = lambda_local / lambda_base
    return lambda_local, lambda_base, ratio


def _near_any_level(price: float, levels: Sequence[float], tol: float) -> bool:
    return any(lv > 0.0 and abs(price - lv) <= tol for lv in levels)


def _compute_side_rejection_metrics(
    *,
    side: str,
    candle: Dict[str, Any],
    swing_high: float,
    swing_low: float,
    mean_close: float,
    std_close: float,
    atr: float,
    vol_mult: float,
    z_vol: float,
    kyle_ratio: float,
    near_wall: bool,
    is_live_bar: bool,
    l2_bias: float,
    delta_ratio: Optional[float],
    iceberg_refills: int,
) -> Dict[str, Any]:
    """
    Evaluate Top-Class Rejection score for one side ('BUY' at low or 'SELL' at high).
    Mirrors geometry completely symmetrically between lows and highs.
    """
    op = float(candle.get("open", 0.0) or 0.0)
    hi = float(candle.get("high", 0.0) or 0.0)
    lo = float(candle.get("low", 0.0) or 0.0)
    cl = float(candle.get("close", 0.0) or 0.0)
    rng = max(hi - lo, EPS)
    body_lo = min(op, cl)
    body_hi = max(op, cl)

    if side == "SELL":
        wick_ratio = max(0.0, hi - body_hi) / rng
        # Close/current price location measured away from swept extreme high (1.0 = closed right at low)
        reversal_pos = max(0.0, (hi - cl) / rng)
        swept_structural = hi >= (swing_high - max(0.15 * atr, 0.05))
        z_stretch = (hi - mean_close) / max(std_close, EPS)
        anchor_px = 0.5 * (hi + body_hi)
        extreme_px = hi
        sl_px = hi + max(0.45 * atr, 0.30)
        l2_confirm = -l2_bias  # Negative composite / ask dominance confirms SELL rejection
        # Trapped buyers on high effort OR live tape rolling bearish off extreme
        tape_confirm = 0.0 if delta_ratio is None else (
            1.0 if delta_ratio <= 0.48 else (0.65 if delta_ratio >= 0.56 and reversal_pos >= 0.55 else 0.0)
        )
        is_red_or_turned = (cl <= op) or (reversal_pos >= 0.58)
    else:
        wick_ratio = max(0.0, body_lo - lo) / rng
        # Reversal away from swept extreme low (1.0 = closed right at high)
        reversal_pos = max(0.0, (cl - lo) / rng)
        swept_structural = lo <= (swing_low + max(0.15 * atr, 0.05))
        z_stretch = (mean_close - lo) / max(std_close, EPS)
        anchor_px = 0.5 * (lo + body_lo)
        extreme_px = lo
        sl_px = lo - max(0.45 * atr, 0.30)
        l2_confirm = l2_bias
        tape_confirm = 0.0 if delta_ratio is None else (
            1.0 if delta_ratio >= 0.52 else (0.65 if delta_ratio <= 0.44 and reversal_pos >= 0.55 else 0.0)
        )
        is_red_or_turned = (cl >= op) or (reversal_pos >= 0.58)

    # Normalized sub-scores in [0.0, 1.0]
    wick_score = min(1.0, max(0.0, (wick_ratio - 0.25) / 0.40))
    close_rev_score = min(1.0, max(0.0, (reversal_pos - 0.35) / 0.45))
    vol_score = min(1.0, max(0.0, max(vol_mult - 1.0, 0.0) / 1.15, max(z_vol, 0.0) / 2.2))
    kyle_supp_score = min(1.0, max(0.0, (0.75 - kyle_ratio) / 0.55)) if kyle_ratio < 0.75 else 0.0
    effort_kyle_score = max(vol_score, 0.55 * vol_score + 0.45 * kyle_supp_score)
    if iceberg_refills >= 2 and is_live_bar:
        effort_kyle_score = min(1.0, effort_kyle_score + 0.25)

    stretch_score = min(1.0, max(0.0, (z_stretch - 0.6) / 1.4))
    sweep_wall_score = 0.0
    if near_wall and swept_structural:
        sweep_wall_score = 1.0
    elif near_wall or swept_structural:
        sweep_wall_score = 0.75
    elif rng >= max(0.8 * atr, EPS):
        sweep_wall_score = 0.35

    l2_score = min(1.0, max(0.0, l2_confirm / 0.25))
    flow_align = max(l2_score, tape_confirm) if (delta_ratio is not None or abs(l2_bias) > 1e-6) else (0.65 if is_red_or_turned else 0.20)

    rejection_score = (
        0.24 * wick_score
        + 0.20 * close_rev_score
        + 0.20 * effort_kyle_score
        + 0.14 * sweep_wall_score
        + 0.12 * stretch_score
        + 0.10 * flow_align
    )
    if not is_red_or_turned:
        rejection_score *= 0.80

    tags: List[str] = []
    if swept_structural:
        tags.append("SWEEP_HIGH" if side == "SELL" else "SWEEP_LOW")
    if z_stretch >= 1.5:
        tags.append("CLIMAX_STRETCH")
    if near_wall:
        tags.append("WALL_ZONE_TAP")
    if kyle_supp_score >= 0.35:
        tags.append("KYLE_LAMBDA_STALL")
    if vol_mult >= 1.25 or z_vol >= 1.05:
        tags.append("VOLUME_BURST")
    if is_live_bar and iceberg_refills >= 2:
        tags.append("ICEBERG_REFILL")
    if wick_ratio >= 0.42:
        tags.append("WICK_REJECT")

    return {
        "side": side,
        "anchor_px": anchor_px,
        "extreme_px": extreme_px,
        "trigger_px": cl,
        "structural_sl": sl_px,
        "wick_ratio": wick_ratio,
        "z_stretch": z_stretch,
        "reversal_pos": reversal_pos,
        "effort_kyle_score": effort_kyle_score,
        "rejection_score": rejection_score,
        "swept_structural": swept_structural,
        "near_wall": near_wall,
        "tags": tags,
    }


def detect_candle_absorption_and_rejection(
    candles: Sequence[Dict[str, Any]],
    *,
    atr: float = 0.0,
    buy_levels: Sequence[float] = (),
    sell_levels: Sequence[float] = (),
    live_l2_bias: float = 0.0,
    live_delta_ratio: Optional[float] = None,
    live_kyle_ratio: Optional[float] = None,
    live_iceberg_refills: int = 0,
    max_bubbles: int = 8,
    max_rejections: int = 5,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Shared zero-lag Big Absorption + Top-Class Rejection Point detector on candles.

    Uses closed-bar baseline statistics (mean_v, std_v, median Kyle's lambda) so
    the live forming bar reacts instantaneously without waiting for bar close.

    Returns:
        (bubbles, rejections) sorted strongest-first.
    """
    n = len(candles)
    if n < 5:
        return [], []

    vols = [max(0.0, float(c.get("volume", 0.0) or 0.0)) for c in candles]
    ranges = [max(abs(float(c["high"]) - float(c["low"])), EPS) for c in candles]
    hist_vols = vols[:-1] if n >= 6 else vols
    mean_v = sum(hist_vols) / max(len(hist_vols), 1)
    var_v = sum((v - mean_v) ** 2 for v in hist_vols) / max(len(hist_vols), 1)
    std_v = max(math.sqrt(var_v), 1e-6)

    # Bar-level Kyle's Lambda proxy: |close - open| / max(volume, EPS)
    hist_kyles = [
        (abs(float(candles[i]["close"]) - float(candles[i]["open"])) / max(vols[i], 1.0))
        for i in range(n - 1)
        if vols[i] > 0.0
    ]
    base_kyle = statistics.median(hist_kyles) if hist_kyles else 0.0

    atr_est = float(atr or 0.0)
    if atr_est <= 0.0:
        atr_est = sum(ranges[-14:]) / max(1, min(14, n))
    wall_tol = max(0.35 * atr_est, 1.0)

    bubbles: List[Dict[str, Any]] = []
    rejections: List[Dict[str, Any]] = []

    for idx, c in enumerate(candles):
        v = vols[idx]
        op = float(c["open"])
        hi = float(c["high"])
        lo = float(c["low"])
        cl = float(c["close"])
        rng = max(hi - lo, EPS)
        body = abs(cl - op)
        body_lo = min(op, cl)
        body_hi = max(op, cl)
        lower_wick = max(0.0, body_lo - lo) / rng
        upper_wick = max(0.0, hi - body_hi) / rng

        z_v = (v - mean_v) / std_v if mean_v > 0 else 0.0
        vol_mult = v / max(mean_v, 1.0) if mean_v > 0 else 1.0
        is_live_bar = (idx == n - 1)

        if base_kyle > EPS and v > 0.0:
            bar_kyle = body / max(v, 1.0)
            bar_kyle_ratio = bar_kyle / base_kyle
        else:
            bar_kyle_ratio = 1.0
        if is_live_bar and live_kyle_ratio is not None:
            bar_kyle_ratio = min(bar_kyle_ratio, float(live_kyle_ratio))

        look_start = max(0, idx - 20)
        prior = candles[look_start:idx] if idx > 0 else [c]
        swing_high = max(float(p["high"]) for p in prior)
        swing_low = min(float(p["low"]) for p in prior)
        prior_closes = [float(p["close"]) for p in prior]
        mean_close = sum(prior_closes) / max(len(prior_closes), 1)
        var_close = sum((x - mean_close) ** 2 for x in prior_closes) / max(len(prior_closes), 1)
        std_close = max(math.sqrt(var_close), atr_est * 0.35, 1e-6)

        near_buy = _near_any_level(lo, buy_levels, wall_tol)
        near_sell = _near_any_level(hi, sell_levels, wall_tol)

        is_high_effort = (mean_v > 0 and vol_mult >= 1.25) or (z_v >= 1.05) or (bar_kyle_ratio <= 0.45 and vol_mult >= 1.15)
        live_buy_react = is_live_bar and (lower_wick >= 0.28) and (near_buy or (mean_v > 0 and vol_mult >= 1.05) or (bar_kyle_ratio <= 0.50 and vol_mult >= 1.0))
        live_sell_react = is_live_bar and (upper_wick >= 0.28) and (near_sell or (mean_v > 0 and vol_mult >= 1.05) or (bar_kyle_ratio <= 0.50 and vol_mult >= 1.0))

        effort_score = max(vol_mult, 1.0 + max(0.0, z_v) * 0.5) * (rng / max(body, 0.20 * rng))
        if bar_kyle_ratio <= 0.50:
            effort_score *= (1.0 + max(0.0, 0.60 - bar_kyle_ratio))
        if is_live_bar:
            effort_score += 2.0

        ts = float(c.get("timestamp", 0.0) or 0.0)

        # Big Absorption Bubble detection (both sides symmetric, pick dominant wick if bar matches both)
        buy_abs = (is_high_effort and lower_wick >= 0.32 and lower_wick >= upper_wick) or (live_buy_react and lower_wick >= upper_wick)
        sell_abs = (is_high_effort and upper_wick >= 0.32 and upper_wick > lower_wick) or (live_sell_react and upper_wick > lower_wick)

        if buy_abs:
            bubbles.append({
                "bar_idx": idx,
                "timestamp": ts,
                "price": 0.5 * (lo + body_lo),
                "side": "BUY",
                "score": effort_score,
                "vol_mult": max(vol_mult, 1.0),
                "z_v": z_v,
                "kyle_ratio": round(bar_kyle_ratio, 3),
                "live_v3": is_live_bar,
            })
        elif sell_abs:
            bubbles.append({
                "bar_idx": idx,
                "timestamp": ts,
                "price": 0.5 * (hi + body_hi),
                "side": "SELL",
                "score": effort_score,
                "vol_mult": max(vol_mult, 1.0),
                "z_v": z_v,
                "kyle_ratio": round(bar_kyle_ratio, 3),
                "live_v3": is_live_bar,
            })

        # Top-Class Rejection Point evaluation
        eval_sell = _compute_side_rejection_metrics(
            side="SELL", candle=c, swing_high=swing_high, swing_low=swing_low,
            mean_close=mean_close, std_close=std_close, atr=atr_est,
            vol_mult=vol_mult, z_vol=z_v, kyle_ratio=bar_kyle_ratio, near_wall=near_sell,
            is_live_bar=is_live_bar, l2_bias=live_l2_bias if is_live_bar else 0.0,
            delta_ratio=live_delta_ratio if is_live_bar else None,
            iceberg_refills=live_iceberg_refills if is_live_bar else 0,
        )
        eval_buy = _compute_side_rejection_metrics(
            side="BUY", candle=c, swing_high=swing_high, swing_low=swing_low,
            mean_close=mean_close, std_close=std_close, atr=atr_est,
            vol_mult=vol_mult, z_vol=z_v, kyle_ratio=bar_kyle_ratio, near_wall=near_buy,
            is_live_bar=is_live_bar, l2_bias=live_l2_bias if is_live_bar else 0.0,
            delta_ratio=live_delta_ratio if is_live_bar else None,
            iceberg_refills=live_iceberg_refills if is_live_bar else 0,
        )
        best_rej = eval_sell if eval_sell["rejection_score"] >= eval_buy["rejection_score"] else eval_buy
        has_abs_catalyst = (
            vol_mult >= 1.25
            or z_v >= 1.05
            or (bar_kyle_ratio <= 0.48 and vol_mult >= 1.15)
            or (is_live_bar and live_iceberg_refills >= 2)
            or best_rej["near_wall"]
        )
        # Top-Class selectivity: strong wick >= 0.40, close reversal >= 0.45, score >= 0.72, sweep/wall + stretch, AND absorption catalyst
        if (
            best_rej["rejection_score"] >= 0.72
            and best_rej["wick_ratio"] >= 0.40
            and best_rej["reversal_pos"] >= 0.45
            and has_abs_catalyst
            and (best_rej["swept_structural"] or best_rej["near_wall"])
            and (best_rej["z_stretch"] >= 1.30 or best_rej["near_wall"])
        ):
            rejections.append({
                "bar_idx": idx,
                "timestamp": ts,
                "side": best_rej["side"],
                "extreme_price": best_rej["extreme_px"],
                "price": best_rej["trigger_px"],
                "anchor_price": best_rej["anchor_px"],
                "structural_sl": best_rej["structural_sl"],
                "score": round(best_rej["rejection_score"], 4),
                "wick_ratio": round(best_rej["wick_ratio"], 3),
                "vol_mult": round(max(vol_mult, 1.0), 2),
                "kyle_ratio": round(bar_kyle_ratio, 3),
                "tags": best_rej["tags"],
                "is_live": is_live_bar,
            })

    bubbles.sort(key=lambda b: b["score"], reverse=True)
    rejections.sort(key=lambda r: (r["score"] + (0.08 if r["is_live"] else 0.0)), reverse=True)
    return (
        _suppress_nearby_markers(bubbles, atr_est=atr_est, price_key="price", min_bar_gap=2, price_band_bars=8, limit=max_bubbles),
        _suppress_nearby_markers(rejections, atr_est=atr_est, price_key="extreme_price", min_bar_gap=2, price_band_bars=8, limit=max_rejections),
    )


def _suppress_nearby_markers(
    items: List[Dict[str, Any]],
    *,
    atr_est: float,
    price_key: str,
    min_bar_gap: int = 2,
    price_band_bars: int = 8,
    limit: int = 8,
) -> List[Dict[str, Any]]:
    """Non-Maximum Suppression: prevent repeated adjacent or same-zone bubbles/rejections of the same side."""
    if limit <= 0:
        return []
    kept: List[Dict[str, Any]] = []
    price_tol = max(0.35 * atr_est, 0.8)
    for item in items:
        idx = int(item.get("bar_idx", -1))
        side = str(item.get("side", "BUY")).upper()
        px = float(item.get(price_key, 0.0) or 0.0)
        duplicate = False
        for k in kept:
            if str(k.get("side", "")).upper() != side:
                continue
            bar_gap = abs(idx - int(k.get("bar_idx", -1)))
            px_gap = abs(px - float(k.get(price_key, 0.0) or 0.0))
            if bar_gap <= min_bar_gap or (bar_gap <= price_band_bars and px_gap <= price_tol):
                duplicate = True
                break
        if not duplicate:
            kept.append(item)
            if len(kept) >= limit:
                break
    return kept


class InstitutionalAbsorptionTracker:
    """
    Real-Time L2 + Tape Microstructure Tracker for Big Absorption & Rejection Points.

    Detects:
      - Classic Wall Growth Absorption (heavy opposing tape + resting depth growth >= +5%).
      - Hidden Iceberg Replenishment (aggressive hitting at near-constant price while resting liquidity reloads).
      - Kyle's Lambda Suppression (heavy volume burst with suppressed price displacement).
      - Immediate Top-Class Rejection Point (real-time inflection right at the high/low reversal).
    """

    def __init__(self, maxlen: int = 36):
        self._snaps: Dict[str, Deque[Dict[str, Any]]] = defaultdict(lambda: deque(maxlen=maxlen))
        self._refill_streaks: Dict[Tuple[str, str], int] = defaultdict(int)
        self._cum_vol_baseline: Dict[str, float] = {}

    def update(
        self,
        *,
        symbol: str,
        mid: float,
        atr: float,
        top5_bid_usd: float,
        top5_ask_usd: float,
        delta_ratio: float,
        composite_score: float,
        interval_volume: float = 0.0,
        best_bid_price: float = 0.0,
        best_ask_price: float = 0.0,
        candles: Optional[Sequence[Dict[str, Any]]] = None,
        buy_levels: Sequence[float] = (),
        sell_levels: Sequence[float] = (),
        now: Optional[float] = None,
    ) -> RealTimeAbsorptionState:
        """Analyze live snapshot stream + optional candle context in O(W)."""
        if mid <= 0.0 or atr <= 0.0:
            return RealTimeAbsorptionState()

        ts = float(now if now is not None else time.time())
        snaps = self._snaps[symbol]
        prev_snap = snaps[-1] if snaps else None

        # Derive instantaneous volume proxy if interval_volume isn't supplied directly
        est_vol = max(0.0, float(interval_volume or 0.0))
        if est_vol <= 0.0 and candles:
            est_vol = max(0.0, float(candles[-1].get("volume", 0.0) or 0.0))
        if est_vol <= 0.0:
            # Bookmap activity proxy: aggressive skew intensity * near-book liquidity
            est_vol = max(1.0, abs(delta_ratio - 0.5) * max(top5_bid_usd + top5_ask_usd, 1000.0) * 0.01)

        dp = abs(mid - prev_snap["mid"]) if prev_snap else 0.0
        snap = {
            "t": ts,
            "mid": mid,
            "dp": dp,
            "vol": est_vol,
            "bid_usd": top5_bid_usd,
            "ask_usd": top5_ask_usd,
            "best_bid": best_bid_price,
            "best_ask": best_ask_price,
            "delta": delta_ratio,
        }
        snaps.append(snap)

        # 1. Bookmap Rolling Volume Z-Score & Kyle's Lambda Suppression
        vols = [s["vol"] for s in snaps]
        dps = [s["dp"] for s in snaps]
        if len(vols) >= 5:
            hist_v = vols[:-1]
            mu_v = sum(hist_v) / len(hist_v)
            var_v = sum((x - mu_v) ** 2 for x in hist_v) / len(hist_v)
            std_v = max(math.sqrt(var_v), 1e-6)
            z_vol = (est_vol - mu_v) / std_v
        else:
            z_vol = 0.0

        k_local, _k_base, k_ratio = compute_kyle_lambda(dps, vols)

        # 2. Iceberg Refill Streak Detection
        price_tol = max(0.12 * atr, mid * 1e-4)
        bid_iceberg = 0
        ask_iceberg = 0
        if prev_snap is not None:
            near_same_price = abs(mid - prev_snap["mid"]) <= price_tol
            # Aggressive sellers hitting Bid while Top-5 Bids hold/reload (>= 88% of prior size) at same level
            bid_held = top5_bid_usd >= 0.88 * max(prev_snap["bid_usd"], 1.0)
            if delta_ratio < 0.45 and near_same_price and bid_held and top5_bid_usd > 0:
                self._refill_streaks[(symbol, "BUY")] += 1
            else:
                self._refill_streaks[(symbol, "BUY")] = max(0, self._refill_streaks[(symbol, "BUY")] - 1)

            # Aggressive buyers hitting Ask while Top-5 Asks hold/reload (>= 88% of prior size) at same level
            ask_held = top5_ask_usd >= 0.88 * max(prev_snap["ask_usd"], 1.0)
            if delta_ratio > 0.55 and near_same_price and ask_held and top5_ask_usd > 0:
                self._refill_streaks[(symbol, "SELL")] += 1
            else:
                self._refill_streaks[(symbol, "SELL")] = max(0, self._refill_streaks[(symbol, "SELL")] - 1)

        bid_iceberg = self._refill_streaks[(symbol, "BUY")]
        ask_iceberg = self._refill_streaks[(symbol, "SELL")]
        refill_count = max(bid_iceberg, ask_iceberg)

        # 3. Real-Time Absorption State (Classic Wall Growth OR Kyle Lambda Stall OR Iceberg Refill)
        abs_type = "NONE"
        abs_strength = 0.0
        abs_efficiency = 0.0
        abs_price = mid
        stall_score = 0.0

        if len(snaps) >= 4:
            oldest = snaps[0]
            price_disp_atr = (mid - oldest["mid"]) / atr
            abs_disp = max(abs(price_disp_atr), 0.05)
            bid_growth = (top5_bid_usd - oldest["bid_usd"]) / max(oldest["bid_usd"], 1.0)
            ask_growth = (top5_ask_usd - oldest["ask_usd"]) / max(oldest["ask_usd"], 1.0)
            stall_score = min(1.0, max(0.0, 1.0 - (abs(price_disp_atr) / 0.35)))

            bull_classic = delta_ratio < 0.46 and price_disp_atr >= -0.25 and bid_growth >= 0.05
            bull_iceberg = delta_ratio < 0.45 and price_disp_atr >= -0.20 and (bid_iceberg >= 3 or (k_ratio <= 0.48 and bid_growth >= -0.05))
            bear_classic = delta_ratio > 0.54 and price_disp_atr <= 0.25 and ask_growth >= 0.05
            bear_iceberg = delta_ratio > 0.55 and price_disp_atr <= 0.20 and (ask_iceberg >= 3 or (k_ratio <= 0.48 and ask_growth >= -0.05))

            if bull_classic or bull_iceberg:
                abs_type = "BULLISH_ABSORPTION"
                k_bonus = 0.20 if k_ratio <= 0.48 else 0.0
                ice_bonus = min(0.25, bid_iceberg * 0.06)
                abs_efficiency = round(((0.50 - delta_ratio) * (1.0 + k_bonus)) / abs_disp, 2)
                abs_strength = round(min(1.0, (0.50 - delta_ratio) * 3.0 + min(0.5, max(0.0, bid_growth)) + ice_bonus + k_bonus), 2)
                abs_price = best_bid_price if best_bid_price > 0 else mid
            elif bear_classic or bear_iceberg:
                abs_type = "BEARISH_ABSORPTION"
                k_bonus = 0.20 if k_ratio <= 0.48 else 0.0
                ice_bonus = min(0.25, ask_iceberg * 0.06)
                abs_efficiency = round(((delta_ratio - 0.50) * (1.0 + k_bonus)) / abs_disp, 2)
                abs_strength = round(min(1.0, (delta_ratio - 0.50) * 3.0 + min(0.5, max(0.0, ask_growth)) + ice_bonus + k_bonus), 2)
                abs_price = best_ask_price if best_ask_price > 0 else mid

        # 4. Top-Class Rejection Point Detection (when live bar + microstructure snap confirm reversal drop/bounce)
        rejection_sig: Optional[RejectionPointSignal] = None
        if candles and len(candles) >= 5:
            _bubbles, rejs = detect_candle_absorption_and_rejection(
                candles,
                atr=atr,
                buy_levels=buy_levels,
                sell_levels=sell_levels,
                live_l2_bias=composite_score,
                live_delta_ratio=delta_ratio,
                live_kyle_ratio=k_ratio,
                live_iceberg_refills=refill_count,
                max_bubbles=4,
                max_rejections=3,
            )
            cur_c = candles[-1]
            cur_rng = abs(float(cur_c.get("high", 0.0)) - float(cur_c.get("low", 0.0)))
            fresh_rollover = len(candles) >= 6 and cur_rng <= (0.25 * atr)
            eligible_idxs = {len(candles) - 1}
            if fresh_rollover:
                eligible_idxs.add(len(candles) - 2)
            live_rejs = [r for r in rejs if int(r.get("bar_idx", -1)) in eligible_idxs]
            if live_rejs:
                top_r = live_rejs[0]
                side = str(top_r["side"])
                # Require direction consistency if live L2/absorption strongly favors that reversal
                tags = list(top_r["tags"])
                if abs_type == "BEARISH_ABSORPTION" and side == "SELL" and "BEARISH_ABSORPTION" not in tags:
                    tags.append("BEARISH_ABSORPTION")
                elif abs_type == "BULLISH_ABSORPTION" and side == "BUY" and "BULLISH_ABSORPTION" not in tags:
                    tags.append("BULLISH_ABSORPTION")

                boosted_score = float(top_r["score"])
                if (side == "SELL" and abs_type == "BEARISH_ABSORPTION") or (side == "BUY" and abs_type == "BULLISH_ABSORPTION"):
                    boosted_score = min(1.0, boosted_score + 0.12 * abs_strength)

                if boosted_score >= 0.68:
                    # Confirmed candle-level exhaustion absorption promotes absorption state when L2 agrees
                    if abs_type == "NONE" and boosted_score >= 0.74 and float(top_r["wick_ratio"]) >= 0.45:
                        if side == "SELL" and composite_score <= -0.05:
                            abs_type = "BEARISH_ABSORPTION"
                            abs_strength = round(min(1.0, boosted_score), 2)
                            abs_efficiency = max(abs_efficiency, round(float(top_r["vol_mult"]) * float(top_r["wick_ratio"]) * 2.0, 2))
                            abs_price = float(top_r["anchor_price"])
                            if "BEARISH_ABSORPTION" not in tags:
                                tags.append("BEARISH_ABSORPTION")
                        elif side == "BUY" and composite_score >= 0.05:
                            abs_type = "BULLISH_ABSORPTION"
                            abs_strength = round(min(1.0, boosted_score), 2)
                            abs_efficiency = max(abs_efficiency, round(float(top_r["vol_mult"]) * float(top_r["wick_ratio"]) * 2.0, 2))
                            abs_price = float(top_r["anchor_price"])
                            if "BULLISH_ABSORPTION" not in tags:
                                tags.append("BULLISH_ABSORPTION")

                    rejection_sig = RejectionPointSignal(
                        action=side,
                        trigger_price=mid,
                        absorption_zone_price=float(top_r["extreme_price"]),
                        structural_sl=float(top_r["structural_sl"]),
                        score=round(boosted_score, 4),
                        vol_mult=float(top_r["vol_mult"]),
                        wick_ratio=float(top_r["wick_ratio"]),
                        kyle_lambda_ratio=float(top_r["kyle_ratio"]),
                        iceberg_refills=refill_count,
                        tags=tags,
                        bar_timestamp=float(top_r.get("timestamp", 0.0)),
                        reason=(
                            f"[TOP-CLASS {side} REJECTION] Score={boosted_score:.2f} | "
                            f"Wick={top_r['wick_ratio']:.0%} | Kyle={top_r['kyle_ratio']:.2f} | "
                            f"{'+'.join(tags[:4])}"
                        ),
                    )

        return RealTimeAbsorptionState(
            absorption_type=abs_type,
            absorption_strength=abs_strength,
            absorption_efficiency=abs_efficiency,
            absorption_price=round(abs_price, 4),
            kyle_lambda=round(k_local, 8),
            kyle_lambda_ratio=round(k_ratio, 3),
            iceberg_refill_count=refill_count,
            volume_sigma_z=round(z_vol, 2),
            price_stall_score=round(stall_score, 3),
            rejection_point=rejection_sig,
        )
