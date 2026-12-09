"""
Unit tests for TradingBrain forensic trade diagnosis, MT5 deal auditing,
and automatic countermeasure activation.
"""

from config.settings import AppSettings
from algorithms.trading_brain import TradingBrain
from data.order_book import OrderBook


def test_brain_diagnoses_instant_churn_and_applies_countermeasures():
    settings = AppSettings()
    settings.risk.min_trade_hold_seconds = 20.0
    settings.risk.flip_cooldown_seconds = 60.0
    brain = TradingBrain(settings)

    # Simulate 2 instant-churn losses (< 30s)
    brain.record_entry(101, "XAUUSD", "BUY", 3610.0, 3607.0, 3616.0, atr=2.0, model="TOP_IMBALANCE")
    r1 = brain.diagnose_closed_trade(101, exit_price=3609.4, net_profit=-0.60, hold_seconds=12.0)
    assert r1.failure_cause == "INSTANT_CHURN"

    brain.record_entry(102, "XAUUSD", "SELL", 3609.0, 3612.0, 3603.0, atr=2.0, model="TOP_IMBALANCE")
    r2 = brain.diagnose_closed_trade(102, exit_price=3609.5, net_profit=-0.50, hold_seconds=8.0)
    assert r2.failure_cause == "INSTANT_CHURN"

    # Countermeasure should automatically raise min_trade_hold_seconds and flip_cooldown_seconds
    assert settings.risk.min_trade_hold_seconds >= 75.0
    assert settings.risk.flip_cooldown_seconds >= 180.0
    assert len(brain.active_countermeasures) >= 2


def test_brain_suppresses_failing_model_and_activates_cooloff():
    settings = AppSettings()
    brain = TradingBrain(settings)

    for i in range(4):
        t_id = 200 + i
        brain.record_entry(t_id, "XAUUSD", "BUY", 3610.0, 3607.0, 3616.0, atr=2.0, model="WEAK_MODEL")
        brain.diagnose_closed_trade(t_id, exit_price=3607.1, net_profit=-2.90, hold_seconds=90.0)

    # Should trigger cooloff (>= 3 consecutive losses) AND suppress WEAK_MODEL (0/4 wins)
    allowed, reason = brain.can_execute_signal("WEAK_MODEL")
    assert allowed is False
    assert "Cooling-Off" in reason or "suppressed" in reason


def test_brain_mt5_deal_history_audit():
    settings = AppSettings()
    settings.risk.min_trade_hold_seconds = 30.0
    brain = TradingBrain(settings)

    deals = [
        # Trade 1: Instant churn loss (10s)
        {"position_id": 1, "entry": 0, "type": 0, "time": 1000.0, "price": 3610.0, "profit": 0.0, "swap": 0.0, "commission": 0.0},
        {"position_id": 1, "entry": 1, "type": 1, "time": 1010.0, "price": 3609.5, "profit": -0.50, "swap": 0.0, "commission": 0.0},
        # Trade 2: Instant churn loss (15s)
        {"position_id": 2, "entry": 0, "type": 1, "time": 1020.0, "price": 3609.0, "profit": 0.0, "swap": 0.0, "commission": 0.0},
        {"position_id": 2, "entry": 1, "type": 0, "time": 1035.0, "price": 3609.6, "profit": -0.60, "swap": 0.0, "commission": 0.0},
        # Trade 3: Instant churn loss (5s)
        {"position_id": 3, "entry": 0, "type": 0, "time": 1040.0, "price": 3610.0, "profit": 0.0, "swap": 0.0, "commission": 0.0},
        {"position_id": 3, "entry": 1, "type": 1, "time": 1045.0, "price": 3609.4, "profit": -0.60, "swap": 0.0, "commission": 0.0},
        # Trade 4: Winning trade
        {"position_id": 4, "entry": 0, "type": 0, "time": 2000.0, "price": 3610.0, "profit": 0.0, "swap": 0.0, "commission": 0.0},
        {"position_id": 4, "entry": 1, "type": 1, "time": 2300.0, "price": 3615.0, "profit": 5.00, "swap": 0.0, "commission": 0.0},
    ]

    audit = brain.audit_mt5_deals(deals)
    assert audit["analyzed_trades"] == 4
    assert audit["wins"] == 1
    assert audit["losses"] == 3
    assert audit["failure_breakdown"]["INSTANT_CHURN"] == 3
    assert settings.risk.min_trade_hold_seconds >= 75.0


def test_brain_coinbase_playbook_stores_largest_orders_and_deploys_plan():
    settings = AppSettings()
    brain = TradingBrain(settings)

    cb_book = OrderBook("BTCUSDT")
    # Largest Bid on Coinbase at 64900 ($649,000), Largest Ask at 65400 ($130,800)
    cb_book.set_snapshot(
        bids=[(65000.0, 1.0), (64900.0, 10.0)],
        asks=[(65010.0, 0.5), (65400.0, 2.0)],
    )

    # 3 consecutive updates pointing consistently BUY
    for _ in range(3):
        plan = brain.update_market_playbook(
            symbol="BTCUSDT",
            mt5_symbol="BTCUSD",
            mid=65005.0,
            atr=100.0,
            coinbase_book=cb_book,
            composite_score=0.30,
        )

    assert plan.direction == "BUY"
    assert plan.consistency_streak == 3
    assert plan.coinbase_largest_bid[0] == 64900.0
    assert plan.coinbase_largest_ask[0] == 65400.0
    assert plan.ready_to_deploy is True
    assert plan.planned_sl < 65005.0
    assert plan.planned_tp > 65005.0

    # Ready to deploy immediately when activated
    deployed = brain.should_deploy_plan("BTCUSDT", cooldown_seconds=90.0)
    assert deployed is not None
    assert deployed.direction == "BUY"
    # Second immediate call respects cooldown
    assert brain.should_deploy_plan("BTCUSDT", cooldown_seconds=90.0) is None


def test_brain_hyper_math_and_bullish_absorption():
    settings = AppSettings()
    brain = TradingBrain(settings)

    # Simulate 5 snapshots: heavy selling tape (delta=0.36), price refuses to drop (3650.0 -> 3650.1),
    # while top-5 bid liquidity grows from $100k to $160k -> BULLISH_ABSORPTION!
    for i in range(5):
        res = brain.compute_hyper_math_and_absorption(
            symbol="PAXGUSDT",
            mid=3650.0 + (i * 0.02),
            atr=2.0,
            top_imbalance={
                "top5_norm": 0.25,
                "top10_norm": 0.20,
                "near_norm": 0.15,
                "composite_score": 0.22,
                "micro_bias_usd": 0.20,
                "top5_bid_usd": 100000.0 + (i * 15000.0),
                "top5_ask_usd": 80000.0,
            },
            macro_imbalance={"normalized_imbalance": 0.15},
            delta_ratio=0.36,
        )

    assert res["absorption"] == "BULLISH_ABSORPTION"
    assert res["absorption_strength"] > 0.0
    assert res["hyper_score"] > 0.0


def test_brain_zero_contradiction_alignment_gate():
    settings = AppSettings()
    brain = TradingBrain(settings)

    # Case 1: Contradiction — Top-book is bullish, but Macro depth is bearish (-0.20) -> BLOCKED!
    ok, reason = brain.verify_imbalance_alignment(
        action="BUY",
        top_imbalance={"top5_norm": 0.25, "top10_norm": 0.15, "composite_score": 0.20},
        macro_imbalance={"normalized_imbalance": -0.20},
        flow_map={"imbalances": [{"depth_pct": 0.25, "ratio": 1.3}, {"depth_pct": 1.00, "ratio": 1.2}]},
        delta_ratio=0.55,
        trend_direction="UP",
        hyper_math={"hyper_score": 0.30, "absorption": "NONE"},
    )
    assert ok is False
    assert "Macro depth is bearish" in reason

    # Case 2: All layers align cleanly in BUY direction -> ALLOWED!
    ok2, reason2 = brain.verify_imbalance_alignment(
        action="BUY",
        top_imbalance={"top5_norm": 0.25, "top10_norm": 0.18, "composite_score": 0.24},
        macro_imbalance={"normalized_imbalance": 0.15},
        flow_map={"imbalances": [{"depth_pct": 0.25, "ratio": 1.4}, {"depth_pct": 1.00, "ratio": 1.25}]},
        delta_ratio=0.58,
        trend_direction="UP",
        hyper_math={"hyper_score": 0.35, "absorption": "NONE"},
    )
    assert ok2 is True
    assert reason2 == "ALL_CONDITIONS_ALIGNED"


def test_brain_anti_chasing_entry_quality_filter():
    # Recent 6 candles rallied from 3640 -> 3648 (ATR = 2.0)
    candles = [
        {"open": 3640.0, "high": 3641.5, "low": 3640.0, "close": 3641.0},
        {"open": 3641.0, "high": 3642.5, "low": 3641.0, "close": 3642.0},
        {"open": 3642.0, "high": 3644.0, "low": 3642.0, "close": 3643.5},
        {"open": 3643.5, "high": 3645.5, "low": 3643.5, "close": 3645.0},
        {"open": 3645.0, "high": 3647.0, "low": 3645.0, "close": 3646.5},
        {"open": 3646.5, "high": 3648.5, "low": 3646.5, "close": 3648.0},
    ]

    # Chasing BUY at 3649.0 (4.5x ATR above low 3640.0) -> BLOCKED!
    ok_top, reason_top = TradingBrain.check_entry_quality("BUY", mid=3649.0, atr=2.0, candles=candles)
    assert ok_top is False
    assert "Chasing BUY top blocked" in reason_top

    # Healthy pullback BUY near 3645.5 -> ALLOWED!
    candles_pb = candles + [{"open": 3648.0, "high": 3648.2, "low": 3644.8, "close": 3645.2}]
    ok_pb, _ = TradingBrain.check_entry_quality("BUY", mid=3645.5, atr=2.0, candles=candles_pb)
    assert ok_pb is True


def test_mt5_broker_trend_blocks_counter_trend_signal():
    from core_engine import CoreTradingEngine
    from algorithms.whale_strategy import TradeSignal

    settings = AppSettings()
    settings.mt5.simulation_mode = True
    engine = CoreTradingEngine(settings=settings)
    engine._mt5_trend_dir = "DOWN"

    pushed = []
    engine.push_ui_event = lambda t, d: pushed.append((t, d))

    buy_sig = TradeSignal(
        signal_type="BUY",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=3643.0,
        atr=2.0,
        wall_price=3641.0,
        wall_volume=10.0,
        wall_notional=36410.0,
        wall_type="BID",
        imbalance_ratio=1.8,
        normalized_imbalance=0.25,
    )
    engine._on_strategy_signal(buy_sig)
    assert any(t == "ORDER_EVENT" and d.get("type") == "ORDER_BLOCKED_MT5_TREND" for t, d in pushed)


def test_brain_sniper_zone_arms_coinbase_and_triggers_on_imbalance_level_3():
    settings = AppSettings()
    brain = TradingBrain(settings)

    cb_book = OrderBook("BTCUSDT")
    # Build 10 levels where 64900 is a huge outlier Bid Wall (Z >= 1.8)
    bids = [(64990 - i * 10, 0.2) for i in range(6)] + [(64900.0, 15.0)]
    asks = [(65010 + i * 10, 0.2) for i in range(6)]
    cb_book.set_snapshot(bids=bids, asks=asks)

    zones = brain.arm_coinbase_sniper_zones(
        symbol="BTCUSDT",
        mid=64920.0,
        atr=100.0,
        coinbase_book=cb_book,
    )
    assert any(z.side == "BUY_ZONE" and z.price == 64900.0 for z in zones)

    # Seed hyper-math with aligned bullish state
    brain.latest_hyper_math["BTCUSDT"] = {"hyper_score": 0.45, "absorption": "BULLISH_ABSORPTION"}

    # Price arrives at 64915 (within 0.5*100 ATR of 64900) with Imbalance Level 3 (top5_ratio = 3.5)
    triggered = brain.evaluate_sniper_zone_trigger(
        symbol="BTCUSDT",
        mid=64915.0,
        atr=100.0,
        top_imbalance={"top5_ratio": 3.5, "top5_norm": 0.55, "top10_norm": 0.45, "composite_score": 0.50},
        macro_imbalance={"imbalance_ratio": 3.2, "normalized_imbalance": 0.40},
        flow_map={"imbalances": [{"depth_pct": 0.25, "ratio": 3.1}, {"depth_pct": 1.00, "ratio": 2.8}]},
        delta_ratio=0.60,
        candles=[{"low": 64890.0, "high": 65050.0, "open": 64900.0, "close": 64915.0}],
        imbalance_level=3.0,
    )
    assert triggered is not None
    assert triggered.side == "BUY_ZONE"
    assert triggered.price == 64900.0


def test_brain_sl_safety_filter_blocks_counter_color_and_weak_ema():
    candles = [{"open": 3640.0, "high": 3642.0, "low": 3639.0, "close": 3641.5} for _ in range(15)]
    # Counter-color RED candle for BUY -> BLOCKED!
    candles_red = candles + [{"open": 3642.0, "high": 3642.5, "low": 3640.0, "close": 3640.2}]
    ok_red, reason_red = TradingBrain.verify_sl_safety_filter("BUY", mid=3640.2, atr=2.0, candles=candles_red, ema_fast=3642.0, ema_slow=3640.0)
    assert ok_red is False
    assert "RED candle" in reason_red

    # Weak EMA separation (< 0.30x ATR) -> BLOCKED!
    candles_green = candles + [{"open": 3640.0, "high": 3642.5, "low": 3639.8, "close": 3642.0}]
    ok_weak, reason_weak = TradingBrain.verify_sl_safety_filter("BUY", mid=3642.0, atr=2.0, candles=candles_green, ema_fast=3640.2, ema_slow=3640.0)
    assert ok_weak is False
    assert "Weak EMA separation" in reason_weak

    # Aligned GREEN candle + strong EMA separation -> PASSED!
    ok_good, _ = TradingBrain.verify_sl_safety_filter("BUY", mid=3642.0, atr=2.0, candles=candles_green, ema_fast=3642.0, ema_slow=3640.0)
    assert ok_good is True
