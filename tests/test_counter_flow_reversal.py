"""
Tests for Smart Counter-Flow Reversal (Close & Reverse on Large Opposing Orders).
"""

import pytest
from config.settings import AppSettings
from algorithms.whale_strategy import TradeSignal
from algorithms.liquidity_walls import LiquidityWall
from execution.execution_manager import ExecutionManager
from risk.risk_manager import RiskManager
from core_engine import CoreTradingEngine


def _make_signal(action: str, price: float, atr: float = 100.0, model: str = "COUNTER_FLOW_REVERSAL", confidence: float = 0.85) -> TradeSignal:
    return TradeSignal(
        signal_type=action,
        symbol="BTCUSDT",
        mt5_symbol="BTCUSD",
        price=price,
        atr=atr,
        wall_price=price - atr if action == "BUY" else price + atr,
        wall_volume=10.0,
        wall_notional=500000.0,
        wall_type="BID" if action == "BUY" else "ASK",
        imbalance_ratio=2.0 if action == "BUY" else 0.4,
        normalized_imbalance=0.35 if action == "BUY" else -0.35,
        reason="Test signal",
        confidence=confidence,
        model=model,
    )


@pytest.mark.asyncio
async def test_close_adverse_buy_and_immediately_open_sell():
    settings = AppSettings()
    settings.mt5.simulation_mode = True
    settings.risk.auto_flip_on_counter_flow = True
    settings.risk.flip_adverse_atr_mult = 0.75
    settings.risk.min_trade_hold_seconds = 0.0
    settings.risk.flip_cooldown_seconds = 30.0
    settings.risk.min_trade_hold_seconds = 0.0

    risk_mgr = RiskManager(settings)
    events = []
    exec_mgr = ExecutionManager(
        settings=settings,
        risk_manager=risk_mgr,
        on_order_event=events.append,
    )
    await exec_mgr.start()

    # 1. Open initial BUY at 65000
    buy_sig = _make_signal("BUY", price=65000.0, atr=100.0, model="INSTITUTIONAL_CORE")
    res1 = await exec_mgr.process_signal(buy_sig)
    assert res1 is not None and res1.get("ticket") is not None
    first_ticket = res1["ticket"]

    # Force mock open price to 65000 and update mock market price to 64900
    exec_mgr.bridge._mock_engine.positions[first_ticket].price_open = 65000.0
    exec_mgr.bridge._mock_engine.update_market_price("BTCUSD", 64900.0, 64900.0)
    risk_mgr.active_trades[first_ticket].entry_price = 65000.0

    # 2. Price drops 100 (>= 0.75 * 100 ATR) and large SELL counter-flow arrives
    sell_sig = _make_signal("SELL", price=64900.0, atr=100.0, model="COUNTER_FLOW_REVERSAL")
    res2 = await exec_mgr.process_signal(sell_sig)
    assert res2 is not None and res2.get("ticket") is not None
    assert res2["ticket"] != first_ticket

    # Verify old BUY was closed via reversal and new SELL is now the only open position
    positions = await exec_mgr.bridge.get_open_positions()
    assert len(positions) == 1
    assert positions[0]["ticket"] == res2["ticket"]
    assert positions[0]["type"] == 1  # SELL

    event_types = [e["type"] for e in events]
    assert "ORDER_CLOSED_REVERSAL" in event_types
    assert event_types.count("ORDER_OPENED") == 2

    # 3. Immediate whipsaw BUY signal within cooldown should be blocked
    whipsaw_sig = _make_signal("BUY", price=65050.0, atr=100.0)
    res3 = await exec_mgr.process_signal(whipsaw_sig)
    assert res3 is None
    assert events[-1]["type"] == "ORDER_BLOCKED_EXISTING_TRADE"

    await exec_mgr.stop()


@pytest.mark.asyncio
async def test_auto_flip_disabled_blocks_opposing_signal():
    settings = AppSettings()
    settings.mt5.simulation_mode = True
    settings.risk.auto_flip_on_counter_flow = False

    risk_mgr = RiskManager(settings)
    events = []
    exec_mgr = ExecutionManager(
        settings=settings,
        risk_manager=risk_mgr,
        on_order_event=events.append,
    )
    await exec_mgr.start()

    res1 = await exec_mgr.process_signal(_make_signal("BUY", price=65000.0, atr=100.0))
    assert res1 is not None

    res2 = await exec_mgr.process_signal(_make_signal("SELL", price=64800.0, atr=100.0))
    assert res2 is None
    assert events[-1]["type"] == "ORDER_BLOCKED_EXISTING_TRADE"

    await exec_mgr.stop()


def test_core_engine_detects_adverse_counter_flow():
    settings = AppSettings()
    settings.mt5.simulation_mode = True
    settings.risk.auto_flip_on_counter_flow = True
    settings.risk.flip_adverse_atr_mult = 0.75
    settings.risk.min_trade_hold_seconds = 0.0

    engine = CoreTradingEngine(settings=settings)
    emitted = []
    engine._on_strategy_signal = emitted.append

    # Register an open BUY at 65000
    engine.risk_manager.register_trade(
        ticket=101,
        symbol="BTCUSD",
        action="BUY",
        entry_price=65000.0,
        volume=0.01,
        atr=100.0,
        sl=64800.0,
        tp=65400.0,
    )

    # Simulate large opposing ASK wall + bearish composite score & delta when price drops to 64900
    engine.strategy.active_ask_walls = [
        LiquidityWall(
            price=64920.0,
            volume=10.0,
            notional=649200.0,
            wall_type="ASK",
            z_score=3.0,
            distance_pct=0.0003,
            detected_time=0.0,
            last_seen_time=0.0,
        )
    ]
    engine._check_adverse_counter_flow(
        mid=64900.0,
        current_atr=100.0,
        imbalance={"imbalance_ratio": 0.45, "normalized_imbalance": -0.35},
        top_imbalance={"top5_ratio": 0.50, "composite_score": -0.40},
        min_notional=200000.0,
    )

    assert len(emitted) == 1
    assert emitted[0].signal_type == "SELL"
    assert emitted[0].model == "COUNTER_FLOW_REVERSAL"
