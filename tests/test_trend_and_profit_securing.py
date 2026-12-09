"""
Tests for TrendAnalyzer, Dynamic Move-Scale SL/TP, and Profit-Securing Trade Close.
"""

import pytest
from config.settings import AppSettings
from algorithms.trend_analyzer import TrendAnalyzer
from algorithms.order_flow_mapper import OrderFlowMapper
from algorithms.whale_strategy import TradeSignal
from risk.risk_manager import RiskManager
from execution.execution_manager import ExecutionManager


def test_trend_analyzer_detects_major_downtrend():
    # Simulate a strong Gold downtrend from 3665 down to 3640 (ATR ~ 2.0)
    candles = []
    price = 3665.0
    for _ in range(15):
        o = price
        c = price - 1.6
        candles.append({"open": o, "high": o + 0.3, "low": c - 0.3, "close": c, "volume": 100.0})
        price = c

    state = TrendAnalyzer.analyze(candles, current_price=price - 1.0, atr=2.0)
    assert state.direction == "DOWN"
    assert state.is_major_trend is True
    assert state.move_scale >= 1.4


def test_dynamic_sl_tp_scaling_by_move_scale_and_gold_floor():
    settings = AppSettings()
    settings.risk.sl_atr_mult = 1.5
    settings.risk.tp_atr_mult = 3.0
    settings.risk.anchor_sl_to_wall = False
    risk_mgr = RiskManager(settings)

    # Normal move_scale = 1.0 on Gold
    sig_normal = TradeSignal(
        signal_type="SELL",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=3650.0,
        atr=2.0,
        wall_price=0.0,
        wall_volume=0.0,
        wall_notional=0.0,
        wall_type="ASK",
        imbalance_ratio=0.6,
        normalized_imbalance=-0.25,
        move_scale=1.0,
    )
    p_norm = risk_mgr.calculate_trade_parameters(sig_normal, 1000.0)
    assert p_norm["sl"] == 3653.0  # +3.0
    assert p_norm["tp"] == 3644.0  # -6.0

    # Major trend move_scale = 2.0 on Gold -> wider SL breathing room & 2x TP
    sig_major = TradeSignal(
        signal_type="SELL",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=3650.0,
        atr=2.0,
        wall_price=0.0,
        wall_volume=0.0,
        wall_notional=0.0,
        wall_type="ASK",
        imbalance_ratio=0.5,
        normalized_imbalance=-0.35,
        move_scale=2.0,
    )
    p_major = risk_mgr.calculate_trade_parameters(sig_major, 1000.0)
    assert p_major["sl"] > p_norm["sl"]
    assert p_major["tp"] == 3638.0  # -12.0 (2x move scale)


@pytest.mark.asyncio
async def test_profit_securing_close_on_pullback():
    settings = AppSettings()
    settings.mt5.simulation_mode = True
    settings.risk.be_shift_atr_mult = 1.0
    settings.risk.trail_start_atr_mult = 1.8
    settings.risk.trail_distance_atr_mult = 1.0

    risk_mgr = RiskManager(settings)
    events = []
    exec_mgr = ExecutionManager(settings=settings, risk_manager=risk_mgr, on_order_event=events.append)
    await exec_mgr.start()

    sig = TradeSignal(
        signal_type="SELL",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=3650.0,
        atr=2.0,
        wall_price=0.0,
        wall_volume=0.0,
        wall_notional=0.0,
        wall_type="ASK",
        imbalance_ratio=0.5,
        normalized_imbalance=-0.35,
        move_scale=2.0,
    )
    res = await exec_mgr.process_signal(sig)
    ticket = res["ticket"]
    risk_mgr.active_trades[ticket].entry_price = 3650.0

    # Price drops to 3644.0 (+3.0x ATR profit)
    await exec_mgr.on_market_tick(3644.0)
    assert ticket in risk_mgr.active_trades
    assert risk_mgr.active_trades[ticket].peak_profit_atr >= 3.0

    # Price pulls back to 3646.5 (+1.75x ATR, which is <= 62% of 3.0x peak) -> secures profit & closes!
    await exec_mgr.on_market_tick(3646.5)
    assert ticket not in risk_mgr.active_trades
    assert any(e["type"] == "ORDER_CLOSED_PROFIT" for e in events)

    await exec_mgr.stop()


def test_optimal_market_reach_and_tp_optimization():
    # Opposing Bid Wall at 3638.0 on a SELL from 3650.0 (ATR = 2.0) -> Reach should target 3638.30
    reach_p, scale, reason = OrderFlowMapper.estimate_optimal_reach(
        action="SELL",
        entry_price=3650.0,
        atr=2.0,
        big_bids=[{"price": 3638.0, "notional_usd": 150000.0}],
        big_asks=[],
        liq_zones=[],
        base_move_scale=1.0,
    )
    assert reach_p == 3638.3
    assert scale >= 1.9
    assert "Bid Wall Magnet" in reason

    settings = AppSettings()
    settings.risk.anchor_sl_to_wall = False
    risk_mgr = RiskManager(settings)
    sig = TradeSignal(
        signal_type="SELL",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=3650.0,
        atr=2.0,
        wall_price=0.0,
        wall_volume=0.0,
        wall_notional=0.0,
        wall_type="ASK",
        imbalance_ratio=0.5,
        normalized_imbalance=-0.35,
        move_scale=scale,
        target_reach_price=reach_p,
        reach_reason=reason,
    )
    params = risk_mgr.calculate_trade_parameters(sig, 1000.0)
    assert params["tp"] == 3638.3
    assert params["rr_ratio"] >= 1.8
