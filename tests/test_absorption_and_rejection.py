"""
Verification tests for Institutional Real-Time Big Absorption & Top-Class Rejection Point Engine.

Covers:
  1. Kyle's Lambda suppression formula under high volume burst & minimal price escape.
  2. CME Iceberg replenishment detection at constant resting ask/bid depth (symmetry).
  3. Top-Class Rejection Point mathematical scoring, mirror symmetry (SELL drop & BUY bounce), and structural SL.
  4. V3OrderFlowMathEngine neutral-C1 fix evaluating Bearish C3 exhaustion drops symmetrically.
  5. TradingBrain SL-safety pin-bar reversal allowance without weakening counter-color blocking.
  6. CoreTradingEngine live MARKET_DATA hyper_math/rejection telemetry & signal dispatch.
  7. ChartTab cross-venue basis translation and dual Bubble + ★ REJECT rendering.
"""

from __future__ import annotations

import asyncio
import time
import tkinter as tk
from queue import Queue
import pytest

from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.absorption_rejection import (
    InstitutionalAbsorptionTracker,
    compute_kyle_lambda,
    detect_candle_absorption_and_rejection,
)
from algorithms.v3_orderflow_math import V3OrderFlowMathEngine
from algorithms.trading_brain import TradingBrain
from core_engine import CoreTradingEngine
from gui.tabs.chart_tab import ChartTab


def _mirror_candles(candles, pivot: float):
    mirrored = []
    for c in candles:
        mirrored.append({
            "timestamp": c.get("timestamp", 0.0),
            "open": 2.0 * pivot - float(c["open"]),
            "high": 2.0 * pivot - float(c["low"]),
            "low": 2.0 * pivot - float(c["high"]),
            "close": 2.0 * pivot - float(c["close"]),
            "volume": float(c.get("volume", 100.0)),
        })
    return mirrored


def test_kyle_lambda_suppression_formula():
    """Verify Kyle's Lambda local/baseline ratio detects suppressed price impact."""
    # Baseline: dp ~ 0.50 per 10 vol -> lambda_base = 0.05
    # Burst:    dp ~ 0.05 per 25 vol -> lambda_local = 0.002 -> ratio = 0.04
    dps = [0.50, 0.40, 0.50, 0.50, 0.05]
    vols = [10.0, 10.0, 10.0, 10.0, 25.0]
    k_loc, k_base, k_ratio = compute_kyle_lambda(dps, vols)
    assert k_base == pytest.approx(0.05, rel=1e-6)
    assert k_loc == pytest.approx(0.002, rel=1e-6)
    assert k_ratio == pytest.approx(0.04, rel=1e-6)


def test_iceberg_refill_absorption_at_constant_depth_symmetric():
    """Verify hidden Iceberg replenishment is detected even when top-5 depth doesn't grow net +5%."""
    tracker_sell = InstitutionalAbsorptionTracker()
    # Aggressive buyers slam Asks (delta=0.68), mid stays pinned within 0.02 ATR, Asks reload repeatedly
    ask_series = [120000.0, 111000.0, 119000.0, 112000.0, 119500.0, 118500.0]
    state_sell = None
    for idx, ask_usd in enumerate(ask_series):
        state_sell = tracker_sell.update(
            symbol="PAXGUSDT",
            mid=3800.0 + (idx % 2) * 0.02,
            atr=2.0,
            top5_bid_usd=70000.0,
            top5_ask_usd=ask_usd,
            delta_ratio=0.68,
            composite_score=-0.12,
            interval_volume=220.0 if idx == len(ask_series) - 1 else 60.0,
            best_bid_price=3799.9,
            best_ask_price=3800.1,
            now=1700000000.0 + idx,
        )
    assert state_sell is not None
    assert state_sell.absorption_type == "BEARISH_ABSORPTION"
    assert state_sell.iceberg_refill_count >= 3
    assert state_sell.absorption_strength >= 0.45

    # Exact symmetric mirror: Aggressive sellers slam Bids (delta=0.32), Bids reload repeatedly -> BULLISH_ABSORPTION
    tracker_buy = InstitutionalAbsorptionTracker()
    state_buy = None
    for idx, bid_usd in enumerate(ask_series):
        state_buy = tracker_buy.update(
            symbol="PAXGUSDT",
            mid=3800.0 - (idx % 2) * 0.02,
            atr=2.0,
            top5_bid_usd=bid_usd,
            top5_ask_usd=70000.0,
            delta_ratio=0.32,
            composite_score=0.12,
            interval_volume=220.0 if idx == len(ask_series) - 1 else 60.0,
            best_bid_price=3799.9,
            best_ask_price=3800.1,
            now=1700000000.0 + idx,
        )
    assert state_buy is not None
    assert state_buy.absorption_type == "BULLISH_ABSORPTION"
    assert state_buy.iceberg_refill_count == state_sell.iceberg_refill_count
    assert state_buy.absorption_strength == pytest.approx(state_sell.absorption_strength, abs=1e-6)


def test_top_class_rejection_point_bearish_and_bullish_mirror():
    """Verify shared detector & tracker catch swept extreme Rejection Drops & Bounces with structural SL."""
    base_ts = 1796500000.0
    candles = []
    # Rising bars into swing high ~3810
    for i in range(10):
        op = 3798.0 + i * 1.1
        cl = op + 0.9
        candles.append({
            "timestamp": base_ts + i * 60.0,
            "open": op,
            "high": cl + 0.3,
            "low": op - 0.2,
            "close": cl,
            "volume": 100.0,
        })
    # Live bar sweeps 3810 -> spikes to 3816 (Ask wall @ 3815.5) with massive absorption volume 290, closes 3808.2
    candles.append({
        "timestamp": base_ts + 600.0,
        "open": 3809.5,
        "high": 3816.0,
        "low": 3807.5,
        "close": 3808.2,
        "volume": 290.0,
    })

    bubbles, rejs = detect_candle_absorption_and_rejection(
        candles,
        atr=2.2,
        sell_levels=[3815.5],
        live_l2_bias=-0.26,
        live_delta_ratio=0.41,
        live_kyle_ratio=0.32,
        live_iceberg_refills=3,
    )
    assert bubbles and bubbles[0]["side"] == "SELL"
    assert rejs and rejs[0]["side"] == "SELL"
    assert rejs[0]["score"] >= 0.74
    assert rejs[0]["extreme_price"] == pytest.approx(3816.0, abs=1e-6)
    assert rejs[0]["structural_sl"] > 3816.0

    # Vertical mirror around pivot=3800 -> Top-Class BUY Rejection Point
    mirrored = _mirror_candles(candles, pivot=3800.0)
    mirror_buy_lvl = 2.0 * 3800.0 - 3815.5
    b_mir, r_mir = detect_candle_absorption_and_rejection(
        mirrored,
        atr=2.2,
        buy_levels=[mirror_buy_lvl],
        live_l2_bias=0.26,
        live_delta_ratio=0.59,
        live_kyle_ratio=0.32,
        live_iceberg_refills=3,
    )
    assert b_mir and b_mir[0]["side"] == "BUY"
    assert r_mir and r_mir[0]["side"] == "BUY"
    assert r_mir[0]["score"] == pytest.approx(rejs[0]["score"], abs=1e-3)
    assert r_mir[0]["structural_sl"] < r_mir[0]["extreme_price"]


def test_v3_neutral_c1_evaluates_bearish_c3_absorption():
    """Ensure V3OrderFlowMathEngine doesn't overlook Bearish C3 exhaustion drops when C1 is NEUTRAL."""
    eng = V3OrderFlowMathEngine()
    # Balanced book so C1 returns NEUTRAL
    book = OrderBook("PAXGUSDT")
    book.set_snapshot(
        bids=[(3800.0 - i * 0.5, 5.0) for i in range(15)],
        asks=[(3801.0 + i * 0.5, 5.0) for i in range(15)],
    )
    # Positive ask delta trapped at top
    eng.record_trade(volume=40.0, is_buyer_maker=False, bar_timestamp=100.0)
    candles = [
        {"open": 3798.0, "high": 3802.0, "low": 3797.5, "close": 3801.5, "volume": 12.0},
        {"open": 3801.5, "high": 3808.0, "low": 3800.5, "close": 3801.8, "volume": 55.0},
    ]
    res = eng.evaluate_3_confirmations(book=book, candles=candles, atr=2.0)
    assert res.c1_direction == "NEUTRAL"
    assert res.c3_pass is True
    assert res.c3_direction == "SELL"
    assert res.c3_absorption_extreme == pytest.approx(3808.0, abs=1e-6)


def test_trading_brain_hyper_math_emits_rejection_and_pinbar_sl_gate():
    """Verify TradingBrain emits Top-Class Rejection Point and permits extreme pin-bar reversals."""
    settings = AppSettings()
    brain = TradingBrain(settings)

    base_ts = 1796510000.0
    candles = [
        {
            "timestamp": base_ts + i * 60.0,
            "open": 3795.0 + i * 1.2,
            "high": 3796.5 + i * 1.2,
            "low": 3794.5 + i * 1.2,
            "close": 3796.0 + i * 1.2,
            "volume": 85.0,
        }
        for i in range(12)
    ]
    # Extreme upper-wick rejection pin-bar (wick ~ 75%, close slightly above open 3809.4 -> 3810.0, high 3818.0)
    candles.append({
        "timestamp": base_ts + 720.0,
        "open": 3809.4,
        "high": 3818.0,
        "low": 3809.0,
        "close": 3810.6,
        "volume": 280.0,
    })

    # Feed snaps where heavy buyers hit ask wall @ 3817.5 while asks reload at stalled high -> BEARISH_ABSORPTION
    hm = {}
    for step in range(5):
        hm = brain.compute_hyper_math_and_absorption(
            symbol="PAXGUSDT",
            mid=3810.6 + (step % 2) * 0.02,
            atr=2.5,
            top_imbalance={
                "top5_norm": -0.22,
                "top10_norm": -0.18,
                "near_norm": -0.15,
                "composite_score": -0.20,
                "micro_bias_usd": -0.25,
                "top5_bid_usd": 90000.0,
                "top5_ask_usd": 150000.0 + step * 5000.0,
            },
            macro_imbalance={"normalized_imbalance": -0.16},
            delta_ratio=0.58 if step < 4 else 0.43,
            candles=candles,
            interval_volume=280.0,
            best_bid=3810.4,
            best_ask=3810.8,
            sell_levels=[3817.5],
        )

    rej = hm.get("rejection_point")
    assert rej is not None
    assert rej["action"] == "SELL"
    assert rej["score"] >= 0.72
    assert rej["absorption_zone_price"] == pytest.approx(3818.0, abs=1e-4)
    assert rej["structural_sl"] > 3818.0

    # Extreme pin-bar SELL bypasses naive green-candle block even when c_close slightly > c_open
    ok_pin, _ = TradingBrain.verify_sl_safety_filter("SELL", mid=3810.6, atr=2.5, candles=candles)
    assert ok_pin is True


def test_core_engine_routes_top_class_rejection_and_chart_renders():
    """Verify CoreTradingEngine emits hyper_math + rejection_point and ChartTab renders overlays cleanly."""
    settings = AppSettings()
    settings.apply_preset("gold")
    q = Queue()
    engine = CoreTradingEngine(settings=settings, ui_event_queue=q)
    engine.loop = asyncio.new_event_loop()
    engine.is_running = True

    tf_s = max(60, int(engine.strategy.atr_calc.tf_seconds))
    now_bar = float(int(time.time() // tf_s) * tf_s)
    base_ts = now_bar - 14 * tf_s
    candles = [
        {
            "timestamp": base_ts + i * tf_s,
            "open": 3790.0 + i * 1.0,
            "high": 3791.2 + i * 1.0,
            "low": 3789.5 + i * 1.0,
            "close": 3790.8 + i * 1.0,
            "volume": 90.0,
        }
        for i in range(14)
    ]
    candles.append({
        "timestamp": now_bar,
        "open": 3804.0,
        "high": 3812.0,
        "low": 3802.0,
        "close": 3802.8,
        "volume": 310.0,
    })
    # Seed strategy candle history directly (last candle as live bar)
    from algorithms.atr_calculator import Candle
    engine.strategy.atr_calc.candles.clear()
    for c in candles[:-1]:
        engine.strategy.atr_calc.candles.append(
            Candle(
                timestamp=c["timestamp"],
                open_price=c["open"],
                high=c["high"],
                low=c["low"],
                close=c["close"],
                volume=c["volume"],
                closed=True,
            )
        )
    lc = candles[-1]
    engine.strategy.atr_calc.current_candle = Candle(
        timestamp=lc["timestamp"],
        open_price=lc["open"],
        high=lc["high"],
        low=lc["low"],
        close=lc["close"],
        volume=lc["volume"],
        closed=False,
    )
    engine.strategy.atr_calc.current_atr = 2.4

    book = OrderBook("PAXGUSDT")
    book.set_snapshot(
        bids=[(3802.6 - i * 0.25, 4.0) for i in range(20)],
        asks=[(3803.0 + i * 0.25, 9.0 if i < 6 else 4.0) for i in range(20)],
    )
    engine.execution.bridge.use_mock = True
    engine._mt5_trend_dir = "DOWN"  # aligned for SELL drop without hitting live MT5
    # Feed sell trades so delta aligns bearish
    for _ in range(5):
        engine.strategy.tape_tracker.add_trade({"price": 3802.8, "volume": 12.0, "side": "SELL", "timestamp": time.time()})

    for _ in range(5):
        engine._on_order_book_update(book)

    engine.loop.run_until_complete(asyncio.sleep(0.02))
    engine.loop.close()
    events = []
    while not q.empty():
        ev = q.get_nowait()
        events.append((ev["type"], ev["data"]))
    md_events = [d for t, d in events if t == "MARKET_DATA"]
    assert md_events
    latest_md = md_events[-1]
    assert "hyper_math" in latest_md
    assert "rejection_point" in latest_md
    assert latest_md["rejection_point"] is not None
    sig_events = [d for t, d in events if t == "SIGNAL_GENERATED"]
    assert sig_events and any(s.get("signal_type") == "SELL" for s in sig_events)

    # Verify ChartTab cross-venue translation & canvas rendering (Bubbles + ★ REJECT)
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError:
        pytest.skip("No Tk display available in environment")

    try:
        chart = ChartTab(root, settings=settings, engine=engine)
        chart.candles = [
            {
                "timestamp": float(c["timestamp"]),
                "open": float(c["open"]) + 45.0,
                "high": float(c["high"]) + 45.0,
                "low": float(c["low"]) + 45.0,
                "close": float(c["close"]) + 45.0,
                "volume": float(c["volume"]),
            }
            for c in candles
        ]
        chart.live_bid = 3847.6  # +45.0 cross-venue basis over PAXGUSDT 3802.6
        chart.live_ask = 3848.1
        chart.update_market_data({
            "mid_price": 3802.8,
            "v3_status": {
                "c1_pass": False, "c1_direction": "NEUTRAL", "c1_stack_count": 1,
                "c2_pass": False, "c2_z_score": 1.2, "c2_big_order_usd": 0.0,
                "c3_pass": True, "c3_direction": "SELL", "c3_absorption_pct": 96.0, "c3_absorption_extreme": 3812.0,
                "cvd": -18.0, "bar_delta": -6.0, "all_confirmed": False,
            },
            "hyper_math": {
                "absorption": "BEARISH_ABSORPTION",
                "absorption_strength": 0.78,
                "absorption_price": 3811.8,
                "kyle_lambda_ratio": 0.31,
                "iceberg_refills": 3,
            },
            "rejection_point": {
                "action": "SELL",
                "trigger_price": 3802.8,
                "absorption_zone_price": 3812.0,
                "structural_sl": 3812.9,
                "score": 0.86,
                "wick_ratio": 0.80,
                "vol_mult": 2.9,
                "kyle_lambda_ratio": 0.31,
                "iceberg_refills": 3,
                "bar_timestamp": now_bar,
            },
        })
        # PAXG 3812.0 + 44.8 basis (~3856.8) -> within 1.0 of Exness bar high 3857.0
        assert chart.rejection_events
        assert abs(chart.rejection_events[-1]["extreme_price"] - 3857.0) <= 1.0

        chart._render_exness_chart(force=True)
        texts = [chart.canvas.itemcget(item, "text") for item in chart.canvas.find_all() if chart.canvas.type(item) == "text"]
        assert any("★ REJECT SELL" in t for t in texts)
        assert any("ABS SELL" in t or "BIG ABS SELL" in t for t in texts)
    finally:
        root.destroy()
