"""
Comprehensive Mathematical Verification Suite for VetegaBot.

Tests mathematical invariants, identities, BUY/SELL mirror symmetry,
boundary/edge-case stability, and cross-module equation consistency across:
1. OrderBook (imbalance ratios, micro-price theorem, composite bounds)
2. LiquidityWallDetector (Samuelson Z-score bound) & AggressiveTradeTracker (delta conservation)
3. ATRCalculator (True Range & Wilder smoothing) & TrendAnalyzer (vertical mirror symmetry)
4. OrderFlowMapper & TradingBrain (live Hyper-Math, absorption, alignment, safety filters)
5. V3OrderFlowMathEngine (C1 diagonal stack, C2 Z-score, C3 absorption & wick ratio)
6. GoldOrderFlowStrategy & WhaleOrderFlowStrategy (all sub-models + RiskManager R:R)
7. 11-Skill DayTrader Suite <-> RiskManager exact SL/TP/R:R/Expectancy/Lot consistency
8. RiskManager (dynamic SL/TP, move_scale, BE/Trailing monotonicity, circuit breaker)
"""

import math
import time
from typing import Dict, List, Any

import pytest

from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.liquidity_walls import LiquidityWallDetector
from algorithms.aggressive_trades import AggressiveTradeTracker
from algorithms.atr_calculator import ATRCalculator
from algorithms.trend_analyzer import TrendAnalyzer
from algorithms.order_flow_mapper import OrderFlowMapper
from algorithms.v3_orderflow_math import V3OrderFlowMathEngine
from algorithms.trading_brain import TradingBrain
from algorithms.gold_strategy import GoldOrderFlowStrategy
from algorithms.whale_strategy import WhaleOrderFlowStrategy, TradeSignal
from algorithms.day_trader_data import CandleFetchResult, MultiSourceCandleProvider
from algorithms.day_trader_skills import DayTraderSkillSuite, TimeMachineSkill
from algorithms.day_trader_engine import DayTraderAutoEngine
from risk.risk_manager import RiskManager


def _make_trend_candles(
    start_price: float,
    step: float,
    count: int = 30,
    spread_w: float = 0.8,
    base_ts: float = 1_700_000_000.0,
) -> List[Dict[str, Any]]:
    candles: List[Dict[str, Any]] = []
    for i in range(count):
        o = start_price + (i * step)
        c = o + step * 0.85
        hi = max(o, c) + spread_w
        lo = min(o, c) - spread_w
        candles.append({
            "timestamp": base_ts + (i * 900.0),
            "open": round(o, 4),
            "high": round(hi, 4),
            "low": round(lo, 4),
            "close": round(c, 4),
            "volume": 100.0 + i,
        })
    return candles


def _mirror_candles_vertically(candles: List[Dict[str, Any]], pivot: float) -> List[Dict[str, Any]]:
    """Mirror every candle vertically around pivot: p' = 2 * pivot - p."""
    mirrored: List[Dict[str, Any]] = []
    for c in candles:
        o = 2.0 * pivot - float(c["open"])
        cl = 2.0 * pivot - float(c["close"])
        hi = 2.0 * pivot - float(c["low"])
        lo = 2.0 * pivot - float(c["high"])
        mirrored.append({
            "timestamp": c.get("timestamp", 0.0),
            "open": o,
            "high": max(hi, lo, o, cl),
            "low": min(hi, lo, o, cl),
            "close": cl,
            "volume": c.get("volume", 1.0),
        })
    return mirrored


def _make_orb_breakout_candles(
    base_price: float,
    step: float,
    side: str = "BUY",
    count: int = 25,
    base_ts: float = 1_700_000_000.0,
) -> List[Dict[str, Any]]:
    """
    Build realistic alternating consolidation candles followed by a clean ORB breakout bar
    so RSI stays in healthy trend range (35..67) rather than degenerate 100.0 / 0.0.
    """
    candles: List[Dict[str, Any]] = []
    sgn = 1.0 if side.upper() == "BUY" else -1.0
    p = base_price
    for i in range(count - 1):
        delta = (step if i % 2 == 0 else -step * 0.90) * sgn
        o = p
        c = o + delta
        hi = max(o, c) + (step * 0.6)
        lo = min(o, c) - (step * 0.6)
        candles.append({
            "timestamp": base_ts + (i * 900.0),
            "open": round(o, 4),
            "high": round(hi, 4),
            "low": round(lo, 4),
            "close": round(c, 4),
            "volume": 100.0 + i,
        })
        p = c
    # Clean breakout candle
    o_last = p
    c_last = p + (step * 2.2 * sgn)
    candles.append({
        "timestamp": base_ts + ((count - 1) * 900.0),
        "open": round(o_last, 4),
        "high": round(max(o_last, c_last) + step * 0.3, 4),
        "low": round(min(o_last, c_last) - step * 0.2, 4),
        "close": round(c_last, 4),
        "volume": 135.0,
    })
    return candles


def _seed_candles(atr_calc: ATRCalculator, candles: List[Dict[str, Any]]) -> None:
    for c in candles:
        atr_calc.add_candle(
            open_p=float(c["open"]),
            high_p=float(c["high"]),
            low_p=float(c["low"]),
            close_p=float(c["close"]),
            volume=float(c.get("volume", 0.0)),
            timestamp=float(c.get("timestamp", 0.0)),
        )


# =====================================================================
# 1. ORDER BOOK MATHEMATICAL IDENTITIES & DEGENERATE BOUNDARIES
# =====================================================================

def test_order_book_algebraic_identities_and_antisymmetry():
    """
    Verify:
    - normalized_imbalance == (ratio - 1) / (ratio + 1)
    - micro_price - mid == top1_norm * (spread / 2)
    - composite_score == 0.45*top5_norm + 0.30*top10_norm + 0.25*depth_norm in [-1, +1]
    - Exact sign negation under Bid <-> Ask volume mirror symmetry
    """
    bids = [(3000.0 - i * 0.5, 4.0 + i * 0.3) for i in range(12)]
    asks = [(3001.0 + i * 0.5, 1.5 + i * 0.1) for i in range(12)]

    book_bull = OrderBook("PAXGUSDT")
    book_bull.set_snapshot(bids=bids, asks=asks)

    imb = book_bull.calculate_imbalance(depth_pct=0.01)
    ratio = imb["imbalance_ratio"]
    norm = imb["normalized_imbalance"]
    assert norm == pytest.approx((ratio - 1.0) / (ratio + 1.0), abs=1e-9)
    assert ratio == pytest.approx((1.0 + norm) / (1.0 - norm), rel=1e-9)

    top = book_bull.calculate_top_class_imbalance(top_levels=10, depth_pct=0.005)
    bb_p, bb_v = book_bull.best_bid
    ba_p, ba_v = book_bull.best_ask
    expected_micro = (bb_p * ba_v + ba_p * bb_v) / (bb_v + ba_v)
    expected_bias = ((bb_v - ba_v) / (bb_v + ba_v)) * (book_bull.spread / 2.0)

    assert bb_p <= expected_micro <= ba_p
    assert top["micro_price"] == pytest.approx(round(expected_micro, 2), abs=1e-6)
    assert top["micro_bias_usd"] == pytest.approx(round(expected_bias, 3), abs=1e-6)
    assert abs(top["micro_bias_usd"]) <= (book_bull.spread / 2.0) + 1e-6
    assert -1.0 <= top["composite_score"] <= 1.0
    # Ensure keys expected by TradingBrain Hyper-Math are populated cleanly
    assert top["near_norm"] == top["depth_norm"]
    assert top["top5_bid_usd"] > top["top5_ask_usd"] > 0.0

    # Mirror Bid <-> Ask volumes around the same price ladder
    mid = book_bull.mid_price
    bids_m = [(round(2.0 * mid - p, 6), v) for p, v in asks]
    asks_m = [(round(2.0 * mid - p, 6), v) for p, v in bids]
    book_bear = OrderBook("PAXGUSDT")
    book_bear.set_snapshot(bids=bids_m, asks=asks_m)

    imb_m = book_bear.calculate_imbalance(depth_pct=0.01)
    top_m = book_bear.calculate_top_class_imbalance(top_levels=10, depth_pct=0.005)
    assert imb_m["normalized_imbalance"] == pytest.approx(-norm, abs=1e-9)
    assert top_m["top5_norm"] == pytest.approx(-top["top5_norm"], abs=2e-3)
    assert top_m["top10_norm"] == pytest.approx(-top["top10_norm"], abs=2e-3)
    assert top_m["composite_score"] == pytest.approx(-top["composite_score"], abs=2e-3)
    assert top_m["micro_bias_usd"] == pytest.approx(-top["micro_bias_usd"], abs=2e-3)


def test_order_book_degenerate_edge_cases():
    """Empty book, zero-spread book, and one-sided book must not divide by zero."""
    empty = OrderBook("XAUUSD")
    assert empty.mid_price == 0.0
    assert empty.spread == 0.0
    imb_empty = empty.calculate_imbalance()
    assert imb_empty["imbalance_ratio"] == 1.0
    assert imb_empty["normalized_imbalance"] == 0.0
    top_empty = empty.calculate_top_class_imbalance()
    assert top_empty["composite_score"] == 0.0
    assert top_empty["top5_bid_usd"] == 0.0

    # One-sided book (only bids)
    one_side = OrderBook("XAUUSD")
    one_side.set_snapshot(bids=[(3000.0, 5.0)], asks=[])
    imb_one = one_side.calculate_imbalance()
    assert imb_one["imbalance_ratio"] == 10.0
    assert imb_one["normalized_imbalance"] == 1.0

    # Zero-spread crossed/locked edge case
    zero_sp = OrderBook("XAUUSD")
    zero_sp.set_snapshot(bids=[(3000.0, 8.0)], asks=[(3000.0, 2.0)])
    top_zs = zero_sp.calculate_top_class_imbalance()
    assert zero_sp.spread == 0.0
    assert top_zs["micro_price"] == 3000.0
    assert top_zs["micro_bias_usd"] == 0.0


# =====================================================================
# 2. LIQUIDITY WALL SAMUELSON BOUND & TAPE CONSERVATION
# =====================================================================

def test_liquidity_wall_samuelson_z_bound_and_detection():
    """
    Samuelson's inequality proves any single sample z-score on N points satisfies z <= sqrt(N - 1).
    Thus std_multiplier=3.0 mathematically requires N >= 10, while N=8 caps z <= sqrt(7) ~= 2.646.
    """
    det = LiquidityWallDetector(std_multiplier=3.0, min_notional_usd=1000.0, scan_depth_pct=0.05)

    # N = 8 levels: even with huge outlier, z <= sqrt(7) < 3.0 -> 0 detected
    bids_small = {3000.0 - i: 1.0 for i in range(7)}
    bids_small[2990.0] = 1_000_000.0
    asks_small = {3001.0 + i: 1.0 for i in range(8)}
    b_walls, a_walls, _ = det.scan(bids_small, asks_small, mid_price=3000.5)
    assert len(b_walls) == 0

    # N = 12 levels: sqrt(11) ~= 3.317 > 3.0 -> huge wall IS detected with z <= sqrt(11)
    bids_ok = {3000.0 - i: 1.0 for i in range(11)}
    bids_ok[2988.0] = 1_000_000.0
    asks_ok = {3001.0 + i: 1.0 for i in range(12)}
    b_walls2, _, _ = det.scan(bids_ok, asks_ok, mid_price=3000.5)
    assert len(b_walls2) == 1
    assert 3.0 <= b_walls2[0].z_score <= math.sqrt(11.0) + 1e-9


def test_aggressive_trade_tracker_delta_conservation():
    """Verify rolling volume delta, CVD, delta_ratio in [0,1], and rolling window expiry."""
    tracker = AggressiveTradeTracker(whale_notional_threshold=50000.0, window_seconds=60)
    t0 = 1000.0

    tracker.add_trade({"price": 3000.0, "volume": 10.0, "side": "BUY", "timestamp": t0})
    tracker.add_trade({"price": 3000.0, "volume": 30.0, "side": "SELL", "timestamp": t0 + 10.0})

    assert tracker.rolling_volume_delta == pytest.approx(-20.0)
    assert tracker.cumulative_volume_delta == pytest.approx(-20.0)
    assert tracker.delta_ratio == pytest.approx(30000.0 / 120000.0)
    assert 0.0 <= tracker.delta_ratio <= 1.0

    # Advance past 60s window for first trade; second stays in window
    tracker.add_trade({"price": 3000.0, "volume": 10.0, "side": "BUY", "timestamp": t0 + 65.0})
    # Rolling now holds trade #2 (SELL 30) and trade #3 (BUY 10) -> delta = -20, ratio = 10/40 = 0.25
    assert tracker.rolling_volume_delta == pytest.approx(-20.0)
    assert tracker.cumulative_volume_delta == pytest.approx(-10.0)
    assert tracker.delta_ratio == pytest.approx(0.25)


# =====================================================================
# 3. ATR CALCULATOR & TREND ANALYZER SYMMETRY
# =====================================================================

def test_atr_calculator_wilder_smoothing_exact_match():
    """Verify ATRCalculator matches analytical Wilder smoothing TR formula exactly."""
    calc = ATRCalculator(period=5, timeframe="15m", symbol="PAXGUSDT")
    candles = [
        {"timestamp": 1000 + i * 900, "open": 3000 + i, "high": 3003 + i * 1.2, "low": 2999 + i * 0.8, "close": 3001 + i * 1.1, "volume": 50.0}
        for i in range(10)
    ]
    _seed_candles(calc, candles)

    # Analytical TR & Wilder ATR(period=5)
    trs: List[float] = []
    prev_c = candles[0]["close"]
    for i in range(1, len(candles)):
        h, l, c = candles[i]["high"], candles[i]["low"], candles[i]["close"]
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)
        prev_c = c

    atr_ref = sum(trs[:5]) / 5.0
    for tr in trs[5:]:
        atr_ref = ((atr_ref * 4.0) + tr) / 5.0

    assert calc.get_atr() == pytest.approx(atr_ref, rel=1e-9)

    # Empty fallback check = 0.35% of fallback price
    empty_calc = ATRCalculator(period=14)
    assert empty_calc.get_atr(fallback_price=3000.0) == pytest.approx(3000.0 * 0.0035, rel=1e-9)


def test_trend_analyzer_vertical_mirror_symmetry_and_bounds():
    """Flipping candle series vertically must invert UP <-> DOWN with identical strength & move_scale."""
    up_candles = _make_trend_candles(start_price=3000.0, step=1.5, count=25, spread_w=0.6)
    up_price = up_candles[-1]["close"] + 1.2
    atr = 2.5

    pivot = 3020.0
    down_candles = _mirror_candles_vertically(up_candles, pivot=pivot)
    down_price = 2.0 * pivot - up_price

    t_up = TrendAnalyzer.analyze(up_candles, current_price=up_price, atr=atr)
    t_dn = TrendAnalyzer.analyze(down_candles, current_price=down_price, atr=atr)

    assert t_up.direction == "UP"
    assert t_dn.direction == "DOWN"
    assert t_up.is_major_trend is True
    assert t_dn.is_major_trend is True
    assert t_up.strength == pytest.approx(t_dn.strength, abs=1e-9)
    assert t_up.move_scale == pytest.approx(t_dn.move_scale, abs=1e-9)
    assert t_up.displacement_atr == pytest.approx(-t_dn.displacement_atr, abs=1e-9)
    assert 0.0 <= t_up.strength <= 1.0
    assert 0.90 <= t_up.move_scale <= 2.40


# =====================================================================
# 4. LIVE ORDERBOOK -> BRAIN HYPER-MATH, MAPPER & FILTER CONSISTENCY
# =====================================================================

def test_live_order_book_drives_brain_hyper_math_and_absorption():
    """
    Verify REAL OrderBook.calculate_top_class_imbalance feeds Brain.compute_hyper_math_and_absorption
    with non-zero near_norm and live top5_bid_usd / top5_ask_usd so Absorption actually fires!
    """
    settings = AppSettings()
    brain = TradingBrain(settings)
    mid = 3000.0

    # Feed 5 OrderBook snapshots: heavy selling tape (delta=0.35), price flat (+0.05),
    # while Top-5 resting Bids grow strongly from 100 oz to 180 oz -> BULLISH_ABSORPTION!
    res: Dict[str, Any] = {}
    for i in range(5):
        book = OrderBook("PAXGUSDT")
        bid_mult = 1.0 + (i * 0.20)
        bids = [(2999.8 - k * 0.2, 20.0 * bid_mult) for k in range(15)]
        asks = [(3000.2 + k * 0.2, 10.0) for k in range(15)]
        book.set_snapshot(bids=bids, asks=asks)

        top_imb = book.calculate_top_class_imbalance(top_levels=10, depth_pct=0.005)
        macro_imb = book.calculate_imbalance(depth_pct=0.01)

        res = brain.compute_hyper_math_and_absorption(
            symbol="PAXGUSDT",
            mid=book.mid_price + (i * 0.01),
            atr=2.0,
            top_imbalance=top_imb,
            macro_imbalance=macro_imb,
            delta_ratio=0.35,
        )

    assert res["absorption"] == "BULLISH_ABSORPTION"
    assert res["absorption_strength"] > 0.0
    assert res["absorption_efficiency"] > 0.0
    assert -1.0 <= res["hyper_score"] <= 1.0
    assert res["coherence"] > 0.0


def test_order_flow_mapper_reach_and_brain_filter_symmetry():
    """Verify OrderFlowMapper liq/wall symmetry and Brain anti-chasing / SL filter mirror symmetry."""
    mapper = OrderFlowMapper()
    book = OrderBook("BTCUSDT")
    bids = [(50000.0 - i * 25.0, 1.0) for i in range(15)]
    asks = [(50020.0 + i * 25.0, 1.0) for i in range(15)]
    bids[6] = (49660.0, 8.0)   # $397k Bid wall ~ 3.5x ATR below
    asks[6] = (50360.0, 8.0)   # $403k Ask wall ~ 3.5x ATR above
    book.set_snapshot(bids=bids, asks=asks)

    fmap = mapper.generate_full_map(book, atr=100.0, min_notional_usd=100000.0)
    assert len(fmap["liquidation_zones"]) == 8  # 4 long + 4 short leverage tiers

    # 100x zones symmetric at +/- 0.9%
    z100 = [z for z in fmap["liquidation_zones"] if z["leverage_tier"] == "100x"]
    long100 = next(z for z in z100 if z["zone_type"] == "LONG_LIQUIDATION_ZONE")
    short100 = next(z for z in z100 if z["zone_type"] == "SHORT_LIQUIDATION_ZONE")
    mid = fmap["mid_price"]
    assert (mid - long100["center_price"]) == pytest.approx(short100["center_price"] - mid, abs=0.05)

    # Optimal reach magnet inside [1.8*ATR, 8.0*ATR]
    r_buy, scale_b, _ = OrderFlowMapper.estimate_optimal_reach(
        "BUY", entry_price=50010.0, atr=100.0,
        big_bids=fmap["big_bids"], big_asks=fmap["big_asks"], liq_zones=fmap["liquidation_zones"],
    )
    r_sell, scale_s, _ = OrderFlowMapper.estimate_optimal_reach(
        "SELL", entry_price=50010.0, atr=100.0,
        big_bids=fmap["big_bids"], big_asks=fmap["big_asks"], liq_zones=fmap["liquidation_zones"],
    )
    assert r_buy == pytest.approx(50360.0 - 15.0, abs=0.1)
    assert r_sell == pytest.approx(49660.0 + 15.0, abs=0.1)
    assert 1.0 <= scale_b <= 2.4 and 1.0 <= scale_s <= 2.4

    # Mirror anti-chasing filter test
    up_c = _make_trend_candles(3000.0, step=1.8, count=12, spread_w=0.4)
    pivot = 3010.0
    dn_c = _mirror_candles_vertically(up_c, pivot=pivot)

    top_mid = up_c[-1]["high"] + 0.5
    bot_mid = 2.0 * pivot - top_mid
    ok_buy_chase, _ = TradingBrain.check_entry_quality("BUY", mid=top_mid, atr=2.0, candles=up_c)
    ok_sell_chase, _ = TradingBrain.check_entry_quality("SELL", mid=bot_mid, atr=2.0, candles=dn_c)
    assert ok_buy_chase is False
    assert ok_sell_chase is False

    # SL safety filter counter-color candle mirror check
    red_c = up_c[:-1] + [{"open": 3022.0, "high": 3023.0, "low": 3019.0, "close": 3020.0}]
    green_c = _mirror_candles_vertically(red_c, pivot=pivot)
    ok_b_cc, _ = TradingBrain.verify_sl_safety_filter("BUY", mid=3019.5, atr=2.0, candles=red_c)
    ok_s_cc, _ = TradingBrain.verify_sl_safety_filter("SELL", mid=2.0 * pivot - 3019.5, atr=2.0, candles=green_c)
    assert ok_b_cc is False and ok_s_cc is False


# =====================================================================
# 5. V3 3-CONFIRMATION MATH ENGINE MIRROR & BOUNDARY VERIFICATION
# =====================================================================

def test_v3_math_mirror_symmetry_and_absorption_formula():
    """Verify V3 C1 diagonal stack symmetry and exact C3 Phi_abs & wick ratio formulas."""
    # C1 mirror: swapping bid/ask volume magnitude must mirror BUY <-> SELL with identical stack count
    book_b = OrderBook("BTCUSDT")
    book_b.set_snapshot(
        bids=[(64990.0 - i * 5.0, 0.5) for i in range(15)],
        asks=[(65000.0 + i * 5.0, 3.0 if i < 4 else 0.5) for i in range(15)],
    )
    ok_b, dir_b, cnt_b, _, _ = V3OrderFlowMathEngine.detect_diagonal_imbalance_stack(book_b, r_imb=3.0, min_stack=3)

    book_s = OrderBook("BTCUSDT")
    book_s.set_snapshot(
        bids=[(64990.0 - i * 5.0, 3.0 if i < 4 else 0.5) for i in range(15)],
        asks=[(65000.0 + i * 5.0, 0.5) for i in range(15)],
    )
    ok_s, dir_s, cnt_s, _, _ = V3OrderFlowMathEngine.detect_diagonal_imbalance_stack(book_s, r_imb=3.0, min_stack=3)

    assert ok_b is True and dir_b == "BUY"
    assert ok_s is True and dir_s == "SELL"
    assert cnt_b == cnt_s == 4

    # C3 analytical Phi_abs and wick ratio
    eng = V3OrderFlowMathEngine()
    candles = [
        {"open": 100.0, "high": 105.0, "low": 98.0, "close": 101.0, "volume": 10.0},
        {"open": 101.0, "high": 104.0, "low": 94.0, "close": 102.0, "volume": 40.0},
    ]
    passed, phi, pct, wick, ext = eng.detect_absorption_and_exhaustion("BUY", candles, total_volume=40.0)
    bar_range = 104.0 - 94.0  # 10.0
    eps = 0.05 * bar_range    # 0.5
    body = abs(102.0 - 101.0) # 1.0
    assert phi == pytest.approx(40.0 / (body + eps), rel=1e-9)
    assert wick == pytest.approx((102.0 - 94.0) / 10.0, rel=1e-9)  # 0.80 >= 0.65
    assert passed is True and ext == 94.0

    # Mirror SELL C3
    candles_m = _mirror_candles_vertically(candles, pivot=100.0)
    eng_m = V3OrderFlowMathEngine()
    passed_s, phi_s, _, wick_s, _ = eng_m.detect_absorption_and_exhaustion("SELL", candles_m, total_volume=40.0)
    assert passed_s is True
    assert phi_s == pytest.approx(phi, rel=1e-9)
    assert wick_s == pytest.approx(wick, rel=1e-9)


# =====================================================================
# 6. GOLD & WHALE STRATEGIES + DOWNSTREAM RISK R:R VALIDATION
# =====================================================================

def test_gold_and_whale_strategies_symmetric_signals_and_valid_rr():
    """
    Verify both GoldOrderFlowStrategy and WhaleOrderFlowStrategy generate valid BUY & SELL signals
    whose parameters yield valid positive R:R >= 1.8 in RiskManager.
    """
    # --- Gold Strategy BUY & SELL ---
    s_gold = AppSettings()
    s_gold.apply_preset("gold")
    s_gold.risk.anchor_sl_to_wall = True
    rm_gold = RiskManager(s_gold)

    # Trend UP -> Major Trend Expansion BUY
    g_buy_strat = GoldOrderFlowStrategy(s_gold)
    up_c = _make_trend_candles(3000.0, step=2.0, count=20, spread_w=0.5)
    _seed_candles(g_buy_strat.atr_calc, up_c)
    mid_up = up_c[-1]["close"] + 1.0

    g_book_b = OrderBook("PAXGUSDT")
    g_book_b.set_snapshot(
        bids=[(mid_up - 0.1 - i * 0.2, 5.0) for i in range(15)],
        asks=[(mid_up + 0.1 + i * 0.2, 2.0) for i in range(15)],
    )
    g_buy_strat.on_trade({"price": mid_up, "volume": 10.0, "side": "BUY", "timestamp": time.time()})
    sig_gb = g_buy_strat.on_order_book_update(g_book_b)
    assert sig_gb is not None and sig_gb.signal_type == "BUY"
    p_gb = rm_gold.calculate_trade_parameters(sig_gb, account_balance=1000.0)
    assert p_gb["sl"] < sig_gb.price < p_gb["tp"]
    assert p_gb["rr_ratio"] >= 1.8

    # Mirror Gold Strategy SELL
    g_sell_strat = GoldOrderFlowStrategy(s_gold)
    dn_c = _mirror_candles_vertically(up_c, pivot=3020.0)
    _seed_candles(g_sell_strat.atr_calc, dn_c)
    mid_dn = 2.0 * 3020.0 - mid_up

    g_book_s = OrderBook("PAXGUSDT")
    g_book_s.set_snapshot(
        bids=[(mid_dn - 0.1 - i * 0.2, 2.0) for i in range(15)],
        asks=[(mid_dn + 0.1 + i * 0.2, 5.0) for i in range(15)],
    )
    g_sell_strat.on_trade({"price": mid_dn, "volume": 10.0, "side": "SELL", "timestamp": time.time()})
    sig_gs = g_sell_strat.on_order_book_update(g_book_s)
    assert sig_gs is not None and sig_gs.signal_type == "SELL"
    p_gs = rm_gold.calculate_trade_parameters(sig_gs, account_balance=1000.0)
    assert p_gs["tp"] < sig_gs.price < p_gs["sl"]
    assert p_gs["rr_ratio"] >= 1.8
    assert p_gb["rr_ratio"] == pytest.approx(p_gs["rr_ratio"], abs=0.05)

    # --- Whale Strategy Imbalance Sweep BUY & SELL ---
    s_btc = AppSettings()
    s_btc.apply_preset("crypto")
    rm_btc = RiskManager(s_btc)

    w_buy = WhaleOrderFlowStrategy(s_btc, warmup_seconds=0.0, min_wall_persistence_s=0.0, min_book_updates=1)
    btc_book_b = OrderBook("BTCUSDT")
    btc_book_b.set_snapshot(
        bids=[(65000.0 - i * 5.0, 6.0) for i in range(15)],
        asks=[(65005.0 + i * 5.0, 1.5) for i in range(15)],
    )
    w_buy.on_trade({"price": 65002.5, "volume": 2.0, "side": "BUY", "timestamp": time.time()})
    sig_wb = w_buy.on_order_book_update(btc_book_b)
    assert sig_wb is not None and sig_wb.signal_type == "BUY"
    p_wb = rm_btc.calculate_trade_parameters(sig_wb, account_balance=1000.0)
    assert p_wb["sl"] < sig_wb.price < p_wb["tp"]
    assert p_wb["rr_ratio"] >= 1.8

    w_sell = WhaleOrderFlowStrategy(s_btc, warmup_seconds=0.0, min_wall_persistence_s=0.0, min_book_updates=1)
    btc_book_s = OrderBook("BTCUSDT")
    btc_book_s.set_snapshot(
        bids=[(65000.0 - i * 5.0, 1.5) for i in range(15)],
        asks=[(65005.0 + i * 5.0, 6.0) for i in range(15)],
    )
    w_sell.on_trade({"price": 65002.5, "volume": 2.0, "side": "SELL", "timestamp": time.time()})
    sig_ws = w_sell.on_order_book_update(btc_book_s)
    assert sig_ws is not None and sig_ws.signal_type == "SELL"
    p_ws = rm_btc.calculate_trade_parameters(sig_ws, account_balance=1000.0)
    assert p_ws["tp"] < sig_ws.price < p_ws["sl"]
    assert p_ws["rr_ratio"] >= 1.8


# =====================================================================
# 7. 11-SKILL DAYTRADER <-> RISKMANAGER MATHEMATICAL CONSISTENCY
# =====================================================================

def test_time_machine_probability_and_expectancy_identity():
    """Verify P(target_all) + P(stop) + P(neither) == 1 and exact Expected R consistency."""
    provider = MultiSourceCandleProvider()
    candles = _make_trend_candles(start_price=3700.0, step=1.2, count=30, spread_w=1.5)
    # Mix a few pullbacks so some paths hit SL, some hit TP, and some expire as neither
    for idx in (4, 9, 14, 19, 24):
        candles[idx]["close"] = candles[idx]["open"] - 2.2
        candles[idx]["low"] = candles[idx]["close"] - 1.0

    tm = TimeMachineSkill(provider)
    plan = {"symbol": "XAUUSD", "side": "buy", "entry": 3735.0, "stop": 3730.0, "target": 3747.5}
    c_res = CandleFetchResult(symbol="PAXGUSDT", mt5_symbol="XAUUSD", timeframe="15m", candles=candles, source="TEST")
    res = tm.run("XAUUSD", plan_data=plan, candles_res=c_res, replays=500, seed=42, write_files=False)

    mc = res.data["monte_carlo"]
    prob_sum = mc["p_target_all"] + mc["p_stop"] + mc["p_neither"]
    assert prob_sum == pytest.approx(1.0, abs=0.005)
    assert 0.0 <= mc["p_target"] <= 1.0
    assert mc["p_green"] >= mc["p_target_all"]

    # When p_neither == 0 on tight barriers, expected_r == p_target_all * 2.5 - p_stop exactly
    plan_tight = {"symbol": "XAUUSD", "side": "buy", "entry": 3735.0, "stop": 3734.5, "target": 3736.25}
    res2 = tm.run("XAUUSD", plan_data=plan_tight, candles_res=c_res, replays=500, seed=7, write_files=False)
    mc2 = res2.data["monte_carlo"]
    if mc2["p_neither"] == 0.0:
        assert mc2["expected_r"] == pytest.approx((mc2["p_target_all"] * 2.5) - mc2["p_stop"], abs=0.01)


def test_day_trader_11_skills_and_risk_manager_exact_sl_tp_rr_handoff(tmp_path):
    """
    Verify End-to-End mathematical consistency from DayTraderAutoEngine (11 Skills)
    into RiskManager.calculate_trade_parameters for BOTH Gold (XAUUSD) and Bitcoin (BTCUSD),
    for both BUY and SELL, ensuring ZERO silent drift in SL, TP, R:R, or Contract Sizing!
    """
    for preset, sym, mt5_sym, base_p, step, contract_sz, side in (
        ("gold", "PAXGUSDT", "XAUUSD", 3700.0, 0.9, 100.0, "BUY"),
        ("gold", "PAXGUSDT", "XAUUSD", 3720.0, 0.9, 100.0, "SELL"),
        ("crypto", "BTCUSDT", "BTCUSD", 65000.0, 45.0, 1.0, "BUY"),
        ("crypto", "BTCUSDT", "BTCUSD", 65500.0, 45.0, 1.0, "SELL"),
    ):
        settings = AppSettings()
        settings.apply_preset(preset)
        settings.risk.fixed_lot_size = None
        settings.risk.risk_per_trade_pct = 2.0
        settings.risk.anchor_sl_to_wall = True

        dt_engine = DayTraderAutoEngine(settings)
        dt_engine.skill_suite.trader_dir = tmp_path
        for sk in (
            dt_engine.skill_suite.scanner, dt_engine.skill_suite.news,
            dt_engine.skill_suite.entry, dt_engine.skill_suite.exit,
            dt_engine.skill_suite.timemachine, dt_engine.skill_suite.budget,
            dt_engine.skill_suite.risk, dt_engine.skill_suite.broker,
            dt_engine.skill_suite.alerts, dt_engine.skill_suite.analyst,
            dt_engine.skill_suite.flow,
        ):
            sk.trader_dir = tmp_path

        bars = _make_orb_breakout_candles(base_price=base_p, step=step, side=side, count=25)

        dt_engine.provider._http_get = lambda u, t: (404, "")
        sig, report, _ = dt_engine.evaluate_with_11_skills(
            crypto_symbol=sym,
            mt5_symbol=mt5_sym,
            fallback_candles=bars,
            account_balance=1000.0,
            write_plan=False,
            run_news_check=False,
            min_p_target=0.30,
            consume_session=True,
        )
        assert sig is not None, f"Expected approved 11-skill {side} signal for {mt5_sym}, got None: {report['skills']}"
        assert sig.signal_type == side
        plan = report["approved_plan"]
        assert sig.model == "DAY_TRADER_AUTO_ORB"
        assert sig.wall_price == pytest.approx(plan["stop"], abs=1e-6)
        assert sig.target_reach_price == pytest.approx(plan["target"], abs=1e-6)

        # RiskManager must honor DayTrader's exact ExitPlanner/TimeMachine SL, TP, and 2.50 R:R!
        rm = RiskManager(settings)
        params = rm.calculate_trade_parameters(sig, account_balance=1000.0)

        assert params["sl"] == pytest.approx(plan["stop"], abs=0.01)
        assert params["tp"] == pytest.approx(plan["target"], abs=0.01)
        assert params["rr_ratio"] == pytest.approx(2.50, abs=0.02)
        assert params["anchored_wall_price"] is None  # OR-mid SL must not be treated as pulled limit wall

        # Check Risk $ consistency: lot * sl_dist * contract_size <= $20 (2% of $1000) unless min-lot floor 0.01 applies
        dollar_risk = params["lot_size"] * params["sl_distance"] * contract_sz
        if params["lot_size"] > 0.01:
            assert dollar_risk == pytest.approx(20.0, abs=0.02 * params["sl_distance"] * contract_sz)


# =====================================================================
# 8. RISK MANAGER: SCALE, CONTRACT UNITS, MONOTONIC TRAILING & CIRCUIT BREAKER
# =====================================================================

def test_risk_manager_unit_scaling_mirror_symmetry_and_monotonic_stops():
    """
    Verify:
    - Gold (100 oz/lot) vs BTC (1 coin/lot) position sizing ratio
    - BUY vs SELL exact mirror SL/TP distances & move_scale scaling
    - Monotonic non-loosening invariant on BE + Trailing SL updates
    - Circuit Breaker exact peak-to-equity drawdown threshold
    """
    settings = AppSettings()
    settings.risk.fixed_lot_size = None
    settings.risk.risk_per_trade_pct = 1.0
    settings.risk.sl_atr_mult = 1.5
    settings.risk.tp_atr_mult = 3.0
    settings.risk.anchor_sl_to_wall = False
    settings.risk.enable_break_even = True
    settings.risk.be_shift_atr_mult = 1.0
    settings.risk.be_profit_lock_atr = 0.2
    settings.risk.trail_start_atr_mult = 2.0
    settings.risk.trail_distance_atr_mult = 1.0
    settings.risk.max_drawdown_pct = 5.0

    rm = RiskManager(settings)

    sig_buy = TradeSignal(
        signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3000.0, atr=2.0, wall_price=0.0, wall_volume=0.0, wall_notional=0.0,
        wall_type="BID", imbalance_ratio=2.0, normalized_imbalance=0.33, move_scale=1.5,
    )
    sig_sell = TradeSignal(
        signal_type="SELL", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3000.0, atr=2.0, wall_price=0.0, wall_volume=0.0, wall_notional=0.0,
        wall_type="ASK", imbalance_ratio=0.5, normalized_imbalance=-0.33, move_scale=1.5,
    )

    p_b = rm.calculate_trade_parameters(sig_buy, account_balance=5000.0)
    p_s = rm.calculate_trade_parameters(sig_sell, account_balance=5000.0)

    # Exact BUY vs SELL symmetry
    assert (3000.0 - p_b["sl"]) == pytest.approx(p_s["sl"] - 3000.0, abs=1e-6)
    assert (p_b["tp"] - 3000.0) == pytest.approx(3000.0 - p_s["tp"], abs=1e-6)
    assert p_b["lot_size"] == p_s["lot_size"]
    assert p_b["rr_ratio"] == p_s["rr_ratio"] >= 1.8

    # sl_scale for move_scale=1.5 is min(1.35, 0.85 + 0.30*1.5) = 1.30
    expected_sl_dist = 1.5 * 1.30 * 2.0  # 3.90 (within [1.50, 5.50])
    assert p_b["sl_distance"] == pytest.approx(expected_sl_dist, abs=0.01)
    # Risk = 1% of $5000 = $50 -> loss/lot = 3.90 * 100 = $390 -> 50/390 = 0.13 lots
    assert p_b["lot_size"] == pytest.approx(round(50.0 / (expected_sl_dist * 100.0), 2), abs=0.01)

    # Monotonic non-loosening invariant for both BUY and SELL across tick trajectory
    tb = rm.register_trade(1, "XAUUSD", "BUY", 3000.0, 0.1, 2.0, p_b["sl"], p_b["tp"])
    ts = rm.register_trade(2, "XAUUSD", "SELL", 3000.0, 0.1, 2.0, p_s["sl"], p_s["tp"])

    prev_b_sl = tb.current_sl
    prev_s_sl = ts.current_sl
    for step_atr in (0.5, 1.0, 1.6, 2.1, 3.0, 2.8, 3.8):
        rm.evaluate_price_tick(3000.0 + step_atr * 2.0, symbol="XAUUSD")
        assert tb.current_sl >= prev_b_sl
        prev_b_sl = tb.current_sl

    # Remove tb so only SELL runs in descending sweep
    rm.remove_trade(1)
    for step_atr in (0.5, 1.0, 1.6, 2.1, 3.0, 2.8, 3.8):
        rm.evaluate_price_tick(3000.0 - step_atr * 2.0, symbol="XAUUSD")
        assert ts.current_sl <= prev_s_sl
        prev_s_sl = ts.current_sl

    assert tb.break_even_activated is True and tb.trailing_activated is True
    assert ts.break_even_activated is True and ts.trailing_activated is True

    # Circuit Breaker boundary: 4.99% DD allowed, 5.00% DD tripped
    assert rm.update_account_state(1000.0, 1000.0) is True
    assert rm.update_account_state(1000.0, 950.1) is True
    assert rm.update_account_state(1000.0, 950.0) is False
    assert rm.is_circuit_breaker_tripped is True


# =====================================================================
# 9. TRI-EXCHANGE UNCROSSING, MOCK P&L CONTRACT PARITY & OFFSET INVARIANCE
# =====================================================================

def test_crossed_book_micro_price_never_inverts_and_tri_exchange_uncrosses():
    """
    1. A momentarily crossed OrderBook (best_bid > best_ask) must NEVER invert micro_bias_usd sign.
    2. FeedManager tri-exchange aggregation must uncross inter-exchange spreads and ignore >1.5% outlier feeds.
    """
    from data.feed_manager import FeedManager

    crossed = OrderBook("PAXGUSDT")
    crossed.set_snapshot(bids=[(3005.0, 100.0)], asks=[(3003.0, 1.0)])
    top = crossed.calculate_top_class_imbalance()
    assert top["micro_price"] == pytest.approx(crossed.mid_price, abs=1e-6)
    assert top["micro_bias_usd"] == 0.0

    # Tri-Exchange FeedManager: Binance (3000/3001), Coinbase slightly higher (3003/3004 -> crosses 3001),
    # Bybit stale outlier (+3% away at 3090/3092 -> filtered out)
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.exchange.exchange = "all"
    fm = FeedManager(settings=settings)

    b_bin = OrderBook("PAXGUSDT")
    b_cb = OrderBook("PAXGUSDT")
    b_byb = OrderBook("PAXGUSDT")
    b_bin.set_snapshot(bids=[(3000.0, 5.0), (2999.0, 5.0)], asks=[(3001.0, 2.0), (3005.0, 3.0)])
    b_cb.set_snapshot(bids=[(3003.0, 4.0), (3000.5, 2.0)], asks=[(3004.0, 3.0), (3006.0, 4.0)])
    b_byb.set_snapshot(bids=[(3090.0, 50.0)], asks=[(3092.0, 50.0)])  # >1.5% outlier
    fm._source_books = {"binance": b_bin, "coinbase": b_cb, "bybit": b_byb}
    fm._last_agg_emit_time = 0.0
    fm._on_source_book_update("binance", b_bin)

    bb_p, _ = fm.order_book.best_bid
    ba_p, _ = fm.order_book.best_ask
    assert bb_p > 0 and ba_p > 0
    assert bb_p < ba_p  # Cleanly uncrossed!
    assert ba_p < 3050.0  # Outlier 3092 ask filtered out!


def test_mt5_mock_gold_and_crypto_pnl_symmetry_and_equity_parity():
    """Verify MT5MockEngine uses 100x contract size for Gold (XAUUSD) and 1x for BTCUSD."""
    import asyncio
    from execution.execution_manager import ExecutionManager

    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    settings.risk.fixed_lot_size = 0.02
    settings.risk.allow_double_entries = True
    settings.risk.max_open_positions = 2
    rm = RiskManager(settings)
    em = ExecutionManager(settings=settings, risk_manager=rm)

    async def _run():
        await em.start()
        sig_gold = TradeSignal(
            signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
            price=3000.0, atr=2.0, wall_price=2995.0, wall_volume=1.0, wall_notional=3000.0,
            wall_type="BID", imbalance_ratio=2.0, normalized_imbalance=0.33,
        )
        res_g = await em.process_signal(sig_gold)
        assert res_g and res_g["ticket"]
        t_g = res_g["ticket"]

        # Gold moves +$5.00 -> 0.02 lots * $5.00 * 100 oz = +$10.00 unrealized & equity
        await em.on_market_tick(3005.0, symbol="XAUUSD")
        acc = await em.bridge.get_account_info()
        assert em.bridge._mock_engine.positions[t_g].profit == pytest.approx(10.0, abs=1e-6)
        assert acc["equity"] == pytest.approx(10010.0, abs=1e-6)

        # BTC SELL: 0.02 lots moves -$200.00 -> 0.02 * $200 * 1.0 = +$4.00
        sig_btc = TradeSignal(
            signal_type="SELL", symbol="BTCUSDT", mt5_symbol="BTCUSD",
            price=65000.0, atr=100.0, wall_price=65250.0, wall_volume=1.0, wall_notional=65000.0,
            wall_type="ASK", imbalance_ratio=0.5, normalized_imbalance=-0.33,
        )
        res_b = await em.process_signal(sig_btc)
        assert res_b and res_b["ticket"]
        t_b = res_b["ticket"]

        await em.on_market_tick(64800.0, symbol="BTCUSD")
        assert em.bridge._mock_engine.positions[t_b].profit == pytest.approx(4.0, abs=1e-6)

        c_g = await em.bridge.close_position(t_g)
        c_b = await em.bridge.close_position(t_b)
        assert c_g["profit"] == pytest.approx(10.0, abs=1e-6)
        assert c_b["profit"] == pytest.approx(4.0, abs=1e-6)
        await em.stop()

    asyncio.run(_run())


def test_coordinate_translation_invariance_and_no_sl_trend_exit_symmetry():
    """
    Verify:
    1. Live broker quote translation (broker_price - sensor_price) keeps SL/TP distances exact.
    2. CoreTradingEngine.evaluate_no_sl_trend_exit BUY vs SELL exact mirror symmetry on EMA9/21 cross.
    """
    import asyncio
    from core_engine import CoreTradingEngine
    from execution.execution_manager import ExecutionManager

    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = False
    settings.risk.fixed_lot_size = 0.01
    settings.risk.anchor_sl_to_wall = True
    rm = RiskManager(settings)
    em = ExecutionManager(settings=settings, risk_manager=rm)

    opened_orders = []

    async def _connected():
        return True

    async def _empty_pos(symbol=None):
        return []

    async def _acc():
        return {"balance": 1000.0, "equity": 1000.0}

    async def _quote(sym):
        return (3012.0, 3012.20)  # +12.20 USD offset from Binance 3000.0

    async def _open_pos(symbol, action, volume, sl, tp, comment="", price=0.0):
        opened_orders.append({"price": price, "sl": sl, "tp": tp})
        return {"retcode": 10009, "ticket": 9901, "price": price}

    em.bridge.use_mock = False
    em.bridge.is_connected = _connected
    em.bridge.get_open_positions = _empty_pos
    em.bridge.get_account_info = _acc
    em.bridge.get_symbol_price = _quote
    em.bridge.open_position = _open_pos
    em.is_running = True

    sig = TradeSignal(
        signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3000.0, atr=2.0, wall_price=2996.0, wall_volume=5.0, wall_notional=15000.0,
        wall_type="BID", imbalance_ratio=3.0, normalized_imbalance=0.5,
        model="DAY_TRADER_AUTO_ORB", target_reach_price=3010.0,
    )
    asyncio.run(em.process_signal(sig))
    assert len(opened_orders) == 1
    o = opened_orders[0]
    # Exact 4.00 SL distance & 10.00 TP distance (2.5R) invariant under +12.20 offset translation!
    assert (o["price"] - o["sl"]) == pytest.approx(4.0, abs=0.01)
    assert (o["tp"] - o["price"]) == pytest.approx(10.0, abs=0.01)

    # Symmetric No-SL/No-TP EMA9/21 reversal exit check
    s2 = AppSettings()
    s2.apply_preset("gold")
    s2.mt5.simulation_mode = True
    s2.risk.no_sl_no_tp_mode = True
    eng = CoreTradingEngine(settings=s2)

    bars_up = _make_trend_candles(3000.0, step=1.2, count=28, spread_w=0.5)
    # Reversal leg (8 bars down) so EMA9 genuinely crosses below EMA21
    for _k in range(8):
        prev_c = bars_up[-1]["close"]
        bars_up.append({
            "timestamp": bars_up[-1]["timestamp"] + 900.0,
            "open": prev_c,
            "high": prev_c + 0.2,
            "low": prev_c - 4.0,
            "close": prev_c - 3.5,
            "volume": 120.0,
        })
    pivot = 3020.0
    bars_dn = _mirror_candles_vertically(bars_up, pivot=pivot)

    t_buy = rm.register_trade(10, "XAUUSD", "BUY", 3020.0, 0.01, 2.0, 0.0, 0.0)
    t_sell = rm.register_trade(11, "XAUUSD", "SELL", 2.0 * pivot - 3020.0, 0.01, 2.0, 0.0, 0.0)

    r_buy = eng.evaluate_no_sl_trend_exit(t_buy, current_price=bars_up[-1]["close"], candles=bars_up)
    r_sell = eng.evaluate_no_sl_trend_exit(t_sell, current_price=bars_dn[-1]["close"], candles=bars_dn)
    assert r_buy is not None and ("bearish" in r_buy.lower() or "DOWN" in r_buy)
    assert r_sell is not None and ("bullish" in r_sell.lower() or "UP" in r_sell)


# =====================================================================
# 10. INSTITUTIONAL CKS OFI, VPIN, PERSISTENT DECAYED BRAIN & NEWS FIX
# =====================================================================

def test_cks_ofi_antisymmetry_and_cancel_churn():
    """
    Verify Cont-Kukanov-Stoikov (CKS) Order Flow Imbalance:
    - First snapshot initializes cleanly to 0.0
    - Bid stepping up / size expansion -> cks_ofi > 0
    - Exact antisymmetry under Bid <-> Ask mirror swap
    - Cancel churn detected when bid liquidity cancels sharply
    """
    b1 = OrderBook("PAXGUSDT")
    b1.set_snapshot(bids=[(3000.0, 5.0), (2999.0, 5.0)], asks=[(3001.0, 5.0), (3002.0, 5.0)])
    t0 = b1.calculate_top_class_imbalance()
    assert t0["cks_ofi"] == 0.0
    assert t0["cks_ofi_norm"] == 0.0

    # Bullish event: best bid steps up to 3000.5 with size 10.0, ask stays unchanged
    b1.set_snapshot(bids=[(3000.5, 10.0), (2999.5, 5.0)], asks=[(3001.0, 5.0), (3002.0, 5.0)])
    t_bull = b1.calculate_top_class_imbalance()
    assert t_bull["cks_ofi"] > 0.0
    assert 0.0 < t_bull["cks_ofi_norm"] <= 1.0

    # Mirror Bearish event around mid=3000.5
    b2 = OrderBook("PAXGUSDT")
    b2.set_snapshot(bids=[(2999.0, 5.0), (2998.0, 5.0)], asks=[(3000.0, 5.0), (3001.0, 5.0)])
    b2.calculate_top_class_imbalance()
    b2.set_snapshot(bids=[(2999.0, 5.0), (2998.0, 5.0)], asks=[(2999.5, 10.0), (3000.5, 5.0)])
    t_bear = b2.calculate_top_class_imbalance()

    assert t_bear["cks_ofi"] == pytest.approx(-t_bull["cks_ofi"], rel=1e-4)
    assert t_bear["cks_ofi_norm"] == pytest.approx(-t_bull["cks_ofi_norm"], abs=1e-4)

    # Spoof/cancel churn: massive resting bids pulled back sharply
    b2.set_snapshot(bids=[(2998.0, 0.5), (2997.0, 0.5)], asks=[(2999.5, 10.0), (3000.5, 5.0)])
    t_pull = b2.calculate_top_class_imbalance()
    assert t_pull["cancel_churn_ratio"] > 0.30


def test_vpin_volume_buckets_and_toxicity_bounds():
    """Verify VPIN == 0.0 for balanced flow and VPIN == 1.0 for pure one-sided informed sweeps."""
    bal = AggressiveTradeTracker(whale_notional_threshold=20000.0, vpin_bucket_notional=10000.0)
    t0 = 1000.0
    for i in range(6):
        bal.add_trade({"price": 3000.0, "volume": 1.6666667, "side": "BUY", "notional": 5000.0, "timestamp": t0 + i})
        bal.add_trade({"price": 3000.0, "volume": 1.6666667, "side": "SELL", "notional": 5000.0, "timestamp": t0 + i + 0.1})
    assert bal.vpin == pytest.approx(0.0, abs=1e-4)

    toxic_buy = AggressiveTradeTracker(whale_notional_threshold=20000.0, vpin_bucket_notional=10000.0)
    toxic_buy.add_trade({"price": 3000.0, "volume": 10.0, "side": "BUY", "notional": 30000.0, "timestamp": t0})
    assert toxic_buy.vpin == pytest.approx(1.0, abs=1e-6)

    toxic_sell = AggressiveTradeTracker(whale_notional_threshold=20000.0, vpin_bucket_notional=10000.0)
    toxic_sell.add_trade({"price": 3000.0, "volume": 10.0, "side": "SELL", "notional": 30000.0, "timestamp": t0})
    assert toxic_sell.vpin == pytest.approx(1.0, abs=1e-6)
    assert 0.0 <= toxic_sell.get_summary()["vpin"] <= 1.0


def test_brain_persistent_decayed_memory_and_recency_audit(tmp_path):
    """
    Verify:
    - Brain saves & reloads segment_stats, model_stats, adaptive thresholds across restarts
    - Bayesian Beta-Binomial exponential decay matches analytical gamma=0.94 formula
    - Stale 4-day-old churn/tight-SL history does NOT widen SL when recent 48h regime is healthy
    """
    mem_file = tmp_path / "brain_memory.json"
    s1 = AppSettings()
    s1.risk.sl_atr_mult = 1.8
    s1.risk.min_trade_hold_seconds = 60.0
    b1 = TradingBrain(s1, memory_path=mem_file)

    now = 1_796_485_000.0
    deals = []
    # 5 stale churn & 6 tight SL losses 4 days ago
    for i in range(5):
        t_in = now - (4 * 86400) + i * 60
        deals.append({"position_id": 10 + i, "symbol": "XAUUSDm", "entry": 0, "type": 1, "time": t_in, "price": 3700.0, "profit": 0.0})
        deals.append({"position_id": 10 + i, "symbol": "XAUUSDm", "entry": 1, "type": 0, "time": t_in + 10.0, "price": 3701.0, "profit": -1.0})
    for i in range(6):
        t_in = now - (4 * 86400) + 1000 + i * 200
        deals.append({"position_id": 20 + i, "symbol": "XAUUSDm", "entry": 0, "type": 1, "time": t_in, "price": 3700.0, "profit": 0.0})
        deals.append({"position_id": 20 + i, "symbol": "XAUUSDm", "entry": 1, "type": 0, "time": t_in + 90.0, "price": 3705.0, "profit": -5.0})

    # 10 clean recent trades within last 24h (0 churn, 0 tight SL, 7 wins / 3 directional losses)
    for i in range(10):
        t_in = now - 36000 + i * 1800
        prof = 8.0 if i < 7 else -3.5
        deals.append({"position_id": 100 + i, "symbol": "XAUUSDm", "entry": 0, "type": 0, "time": t_in, "price": 3710.0, "profit": 0.0})
        deals.append({"position_id": 100 + i, "symbol": "XAUUSDm", "entry": 1, "type": 1, "time": t_in + 900.0, "price": 3718.0 if prof > 0 else 3706.5, "profit": prof})

    audit = b1.audit_mt5_deals(deals)
    assert audit["recent_48h"]["trades"] == 10
    assert audit["recent_48h"]["churn"] == 0
    # Stale 4-day-old churn/tight stops MUST NOT force sl_atr_mult widening or false hold hike
    assert s1.risk.sl_atr_mult == 1.8
    assert s1.risk.min_trade_hold_seconds == 60.0

    # Check GOLD:BUY belief > GOLD:SELL belief & file persisted cleanly
    gold_buy = b1.get_segment_belief("XAUUSDm", "BUY")
    gold_sell = b1.get_segment_belief("XAUUSDm", "SELL")
    assert gold_buy["p_post"] > 0.60
    assert gold_sell["p_post"] < 0.25
    assert mem_file.exists()

    # Reload into fresh Brain instance -> memory preserved & re-auditing same deals is idempotent
    b2 = TradingBrain(AppSettings(), memory_path=mem_file)
    b2_buy_before = b2.get_segment_belief("XAUUSDm", "BUY")
    assert b2_buy_before["p_post"] == gold_buy["p_post"]
    b2.audit_mt5_deals(deals)
    assert b2.get_segment_belief("XAUUSDm", "BUY")["wins"] == b2_buy_before["wins"]


def test_brain_meta_gate_vpin_and_fractional_kelly_brake():
    """
    Verify:
    - Weak (XAUUSD, SELL) posterior escalates minimum hyper_score from 0.12 to 0.26
    - Toxic VPIN >= 0.85 with opposing CKS OFI blocks BUY trap
    - Fractional Kelly Drawdown Brake scales risk smoothly under drawdown while exact 1.0 at peak
    """
    settings = AppSettings()
    brain = TradingBrain(settings)

    # Seed 8 losing GOLD:SELL trades -> p_post < 0.38, n_eff >= 6
    for k in range(8):
        brain.record_entry(500 + k, "XAUUSD", "SELL", 3700.0, 3704.0, 3690.0, 2.0)
        brain.diagnose_closed_trade(500 + k, exit_price=3704.0, net_profit=-4.0, hold_seconds=240.0)
    brain.cooloff_until = 0.0  # isolate meta-gate check

    weak_sell_hm = {"hyper_score": -0.18, "absorption": "NONE"}  # would pass normal 0.12, blocked by 0.26 meta-gate
    ok_weak, reason_weak = brain.verify_imbalance_alignment(
        action="SELL",
        top_imbalance={"top5_norm": -0.25, "top10_norm": -0.20, "composite_score": -0.22},
        macro_imbalance={"normalized_imbalance": -0.15},
        flow_map={"imbalances": [{"depth_pct": 0.25, "ratio": 0.70}, {"depth_pct": 1.00, "ratio": 0.75}]},
        delta_ratio=0.40,
        trend_direction="DOWN",
        hyper_math=weak_sell_hm,
        symbol="XAUUSD",
    )
    assert ok_weak is False and "0.26" in reason_weak

    # Toxic VPIN + bearish CKS OFI blocks BUY even with positive resting book
    ok_tox, reason_tox = brain.verify_imbalance_alignment(
        action="BUY",
        top_imbalance={"top5_norm": 0.25, "top10_norm": 0.20, "composite_score": 0.22, "cks_ofi_norm": -0.35},
        macro_imbalance={"normalized_imbalance": 0.15},
        flow_map={"imbalances": [{"depth_pct": 0.25, "ratio": 1.4}, {"depth_pct": 1.00, "ratio": 1.3}]},
        delta_ratio=0.58,
        trend_direction="UP",
        hyper_math={"hyper_score": 0.40, "absorption": "NONE"},
        vpin=0.90,
        symbol="BTCUSD",
    )
    assert ok_tox is False and "Toxic Flow" in reason_tox

    # Fractional Kelly Drawdown Brake
    s2 = AppSettings()
    s2.apply_preset("gold")
    s2.risk.fixed_lot_size = None
    s2.risk.risk_per_trade_pct = 2.0
    s2.risk.max_drawdown_pct = 10.0
    s2.risk.anchor_sl_to_wall = False
    rm = RiskManager(s2)
    sig = TradeSignal(
        signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3000.0, atr=2.0, wall_price=0.0, wall_volume=0.0, wall_notional=0.0,
        wall_type="BID", imbalance_ratio=2.0, normalized_imbalance=0.33,
    )
    rm.update_account_state(10000.0, 10000.0)
    lot_peak = rm.calculate_trade_parameters(sig, account_balance=10000.0)["lot_size"]
    rm.update_account_state(9500.0, 9500.0)  # 5% DD out of 10% max -> ~0.5x risk scale
    lot_dd = rm.calculate_trade_parameters(sig, account_balance=9500.0)["lot_size"]
    assert lot_dd < lot_peak


def test_news_guard_allows_benign_etf_and_csv16_alignment(tmp_path):
    """
    Verify:
    - Gold RSS titles mentioning 'ETF' or 'Warning'/'Forward' do NOT falsely trigger News Guard (#2)
    - Genuine macro shocks ('US CPI', 'FOMC', 'Fed') DO trigger CAUTION
    - Legacy 15-column CSV upgrades cleanly to 16-column header with aligned Block_Reasons
    """
    from algorithms.day_trader_skills import NewsSkill, BrokerTicketSkill

    xml_benign = (
        '<?xml version="1.0"?><rss><channel>'
        '<item><title>Gold Miners ETF Climbs 16% on Forward Demand</title></item>'
        '<item><title>Gold ETFs See Flows Amid Portfolio Warning</title></item>'
        '</channel></rss>'
    )
    p1 = MultiSourceCandleProvider(http_get=lambda u, t: (200, xml_benign))
    res_ok = NewsSkill(p1, tmp_path).run("XAUUSD")
    assert res_ok.status == "PASS"

    xml_shock = '<?xml version="1.0"?><rss><channel><item><title>US CPI hot print sparks Fed rate hike talk</title></item></channel></rss>'
    p2 = MultiSourceCandleProvider(http_get=lambda u, t: (200, xml_shock))
    res_bad = NewsSkill(p2, tmp_path).run("XAUUSD")
    assert res_bad.status == "CAUTION"

    # CSV 15 -> 16 column header alignment check
    csv_path = tmp_path / "day_trader_11skills_log.csv"
    csv_path.write_text(
        "Timestamp_UTC,Symbol,Side,Lot,Entry,Stop,Target,R_R,Risk_Verdict,Ready_MT5,Data_Source,TimeMachine_WinOdds,Macro_Bias,Flow_Bias,News_Status\n",
        encoding="utf-8-sig",
    )
    BrokerTicketSkill._append_csv(
        csv_path,
        {
            "timestamp": "2026-12-05T12:00:00Z", "symbol": "XAUUSD", "side": "BUY",
            "lot_size": 0.01, "entry": 3700.0, "stop": 3695.0, "target": 3712.5,
            "rr": 2.5, "risk_verdict": "BLOCK", "ready_for_mt5": False,
            "block_reasons": "Test shock", "skills": {"source": "MT5", "p_target": 0.65, "macro_bias": "BULLISH", "flow_bias": "NEUTRAL", "news_status": "CAUTION"},
        },
    )
    lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0].endswith(",Block_Reasons")
    assert len(lines[0].split(",")) == 16


