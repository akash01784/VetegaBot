"""
Unit tests for Dynamic Risk Management:
ATR SL/TP, BE shift, Trailing Stop, Circuit Breaker, and Anchored Wall Exit.
"""

import pytest
from config.settings import AppSettings
from algorithms.whale_strategy import TradeSignal
from algorithms.liquidity_walls import LiquidityWall
from risk.risk_manager import RiskManager


def test_atr_sl_tp_and_lot_sizing():
    settings = AppSettings()
    settings.risk.risk_per_trade_pct = 1.0
    settings.risk.sl_atr_mult = 1.5
    settings.risk.tp_atr_mult = 3.0
    settings.risk.anchor_sl_to_wall = False

    risk_mgr = RiskManager(settings)

    signal = TradeSignal(
        signal_type="BUY",
        symbol="BTCUSDT",
        mt5_symbol="BTCUSD",
        price=60000.0,
        atr=200.0,
        wall_price=0.0,
        wall_volume=0.0,
        wall_notional=0.0,
        wall_type="BID",
        imbalance_ratio=1.5,
        normalized_imbalance=0.2,
    )

    account_balance = 10000.0
    params = risk_mgr.calculate_trade_parameters(signal, account_balance)

    # SL = 60000 - 1.5 * 200 = 60000 - 300 = 59700
    assert params["sl"] == 59700.0
    # TP = 60000 + 3.0 * 200 = 60000 + 600 = 60600 (1:2 R:R)
    assert params["tp"] == 60600.0
    # Risk = 1% of 10000 = $100. SL distance = $300. Lot size = 100 / 300 = 0.33 lots
    assert params["lot_size"] == 0.33


def test_break_even_and_trailing_stop_lifecycle():
    settings = AppSettings()
    settings.risk.be_shift_atr_mult = 1.0
    settings.risk.trail_start_atr_mult = 2.0
    settings.risk.trail_distance_atr_mult = 1.0

    risk_mgr = RiskManager(settings)

    # Register BUY at 50,000 with ATR = 100
    # Initial SL = 49,850 (1.5x ATR), TP = 50,300 (3.0x ATR)
    trade = risk_mgr.register_trade(
        ticket=1001,
        symbol="BTCUSD",
        action="BUY",
        entry_price=50000.0,
        volume=0.1,
        atr=100.0,
        sl=49850.0,
        tp=50300.0,
    )

    # Price moves to +0.5x ATR (50,050): No modification
    mods = risk_mgr.evaluate_price_tick(50050.0)
    assert len(mods) == 0

    # Price moves to +1.0x ATR (50,100): Break-Even shift triggered
    mods = risk_mgr.evaluate_price_tick(50100.0)
    assert len(mods) == 1
    assert mods[0]["new_sl"] == 50000.0  # SL moved to entry
    assert trade.break_even_activated is True

    # Price moves to +2.5x ATR (50,250): Trailing stop triggered
    # Highest = 50,250. Trail distance = 1.0x ATR = 100. New SL = 50,250 - 100 = 50,150
    mods2 = risk_mgr.evaluate_price_tick(50250.0)
    assert len(mods2) == 1
    assert mods2[0]["new_sl"] == 50150.0
    assert trade.trailing_activated is True


def test_circuit_breaker_and_wall_pull():
    settings = AppSettings()
    settings.risk.max_drawdown_pct = 5.0
    settings.whale.exit_on_wall_pull = True

    risk_mgr = RiskManager(settings)
    risk_mgr.update_account_state(balance=10000.0, equity=10000.0)

    # Drawdown of 6% ($9,400 equity against $10,000 peak)
    allowed = risk_mgr.update_account_state(balance=10000.0, equity=9400.0)
    assert allowed is False
    assert risk_mgr.is_circuit_breaker_tripped is True

    # Test wall cancellation emergency exit
    risk_mgr.register_trade(
        ticket=2001,
        symbol="BTCUSD",
        action="BUY",
        entry_price=60000.0,
        volume=0.1,
        atr=150.0,
        sl=59700.0,
        tp=60500.0,
        anchored_wall_price=59800.0,
        anchored_wall_id="BID_59800.0",
    )

    pulled_wall = LiquidityWall(
        wall_type="BID",
        price=59800.0,
        volume=50.0,
        notional=2990000.0,
        z_score=3.5,
        distance_pct=0.003,
        detected_time=100.0,
        last_seen_time=120.0,
        is_active=False,
    )

    tickets_to_exit = risk_mgr.check_wall_cancellation(pulled_wall)
    assert tickets_to_exit == [2001]
