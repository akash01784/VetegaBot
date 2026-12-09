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


def test_disable_break_even_skips_be_but_keeps_trailing():
    settings = AppSettings()
    settings.risk.enable_break_even = False
    settings.risk.be_shift_atr_mult = 1.0
    settings.risk.trail_start_atr_mult = 2.0
    settings.risk.trail_distance_atr_mult = 1.0

    risk_mgr = RiskManager(settings)
    trade = risk_mgr.register_trade(
        ticket=3001,
        symbol="XAUUSD",
        action="BUY",
        entry_price=3700.0,
        volume=0.01,
        atr=5.0,
        sl=3689.0,
        tp=3727.5,
    )

    # At +1.2x ATR (3706.0): Break-Even must NOT trigger
    mods = risk_mgr.evaluate_price_tick(3706.0)
    assert len(mods) == 0
    assert trade.break_even_activated is False
    assert trade.current_sl == 3689.0

    # At +2.5x ATR (3712.5): Trailing Stop still activates
    mods2 = risk_mgr.evaluate_price_tick(3712.5)
    assert len(mods2) == 1
    assert trade.trailing_activated is True
    assert mods2[0]["new_sl"] == 3707.5


def test_no_sl_no_tp_no_be_mode_and_ema_reversal_exit():
    import time
    from core_engine import CoreTradingEngine

    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    settings.risk.enable_break_even = False
    settings.risk.no_sl_no_tp_mode = True

    risk_mgr = RiskManager(settings)
    signal = TradeSignal(
        signal_type="BUY",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=3700.0,
        atr=3.0,
        wall_price=3695.0,
        wall_volume=10.0,
        wall_notional=37000.0,
        wall_type="BID",
        imbalance_ratio=3.2,
        normalized_imbalance=0.5,
    )

    params = risk_mgr.calculate_trade_parameters(signal, account_balance=500.0)
    assert params["sl"] == 0.0
    assert params["tp"] == 0.0
    assert params["lot_size"] == 0.01

    trade = risk_mgr.register_trade(
        ticket=4001,
        symbol="XAUUSD",
        action="BUY",
        entry_price=3700.0,
        volume=0.01,
        atr=3.0,
        sl=0.0,
        tp=0.0,
    )
    # Even at +3x ATR profit, no SL/TP/BE/Trailing modification is emitted
    assert risk_mgr.evaluate_price_tick(3709.0) == []
    assert trade.break_even_activated is False
    assert trade.trailing_activated is False

    # Test CoreTradingEngine EMA9/21 trend-cross exit
    engine = CoreTradingEngine(settings=settings)
    now = time.time()
    # Uptrend candles then bearish reversal below EMA21
    up_bars = [
        {"timestamp": now - (30 - i) * 900, "open": 3690 + i * 0.6, "high": 3692 + i * 0.6, "low": 3689 + i * 0.6, "close": 3691 + i * 0.6}
        for i in range(25)
    ]
    assert engine.evaluate_no_sl_trend_exit(trade, current_price=3708.0, candles=up_bars) is None

    bear_bars = up_bars[:-6] + [
        {"timestamp": now - (6 - j) * 900, "open": 3705 - j * 2.5, "high": 3706 - j * 2.5, "low": 3700 - j * 2.5, "close": 3701 - j * 2.5}
        for j in range(6)
    ]
    reason = engine.evaluate_no_sl_trend_exit(trade, current_price=3685.0, candles=bear_bars)
    assert reason is not None
    assert "EMA9/21" in reason or "Trend reversal" in reason


def test_tiered_profit_lock_cap_orphan_recovery_and_rollback():
    import asyncio
    from execution.execution_manager import ExecutionManager

    settings = AppSettings()
    settings.apply_preset("gold")
    settings.risk.enable_break_even = True
    settings.risk.be_shift_atr_mult = 0.8
    settings.risk.be_profit_lock_atr = 0.22
    settings.risk.trail_start_atr_mult = 1.6
    settings.risk.trail_distance_atr_mult = 0.55

    rm = RiskManager(settings)
    # 1. Gold TP runaway cap even if tp_atr_mult is extreme (e.g. 5.5 * 2.4 * $5 = $66 -> capped <= 6x ATR = $30)
    settings.risk.tp_atr_mult = 5.5
    big_sig = TradeSignal(
        signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3750.0, atr=5.0, wall_price=0.0, wall_volume=0.0, wall_notional=0.0,
        wall_type="BID", imbalance_ratio=1.5, normalized_imbalance=0.3, move_scale=2.4,
    )
    settings.risk.tp_atr_mult = 3.0
    p_capped = rm.calculate_trade_parameters(TradeSignal(
        signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3750.0, atr=5.0, wall_price=0.0, wall_volume=0.0, wall_notional=0.0,
        wall_type="BID", imbalance_ratio=1.5, normalized_imbalance=0.3, move_scale=2.4,
    ), 1000.0)
    assert (p_capped["tp"] - 3750.0) <= 30.01

    # 2. Tiered intermediate profit lock (+0.45 ATR) + pullback profit close before trailing
    t = rm.register_trade(5001, "XAUUSD", "BUY", 3750.0, 0.01, atr=4.0, sl=3744.0, tp=3762.0)
    m1 = rm.evaluate_price_tick(3753.3)  # +0.825 ATR -> BE lock (+0.22 ATR)
    assert len(m1) == 1 and m1[0]["new_sl"] == pytest.approx(3750.88, abs=0.02)
    m2 = rm.evaluate_price_tick(3756.0)  # +1.50 ATR -> tiered intermediate lock (+0.45 ATR = 3751.80)
    assert len(m2) == 1 and m2[0]["new_sl"] == pytest.approx(3751.80, abs=0.02)
    m3 = rm.evaluate_price_tick(3752.4)  # Pulled back to +0.60 ATR <= 48% of 1.50 peak -> CLOSE_PROFIT
    assert len(m3) == 1 and m3[0]["action"] == "CLOSE_PROFIT"

    # 3. ExecutionManager orphan trade adoption, modify rollback on failure, and post-close cooldown
    async def _run_exec():
        em = ExecutionManager(settings=settings, risk_manager=RiskManager(settings))
        em.bridge.use_mock = False

        async def _ok():
            return True

        async def _acc():
            return {"balance": 1000.0, "equity": 1000.0}

        async def _rates(_sym, timeframe="5m", count=24):
            return [{"timestamp": 1796600000 + i * 300, "open": 3750.0, "high": 3753.0, "low": 3749.0, "close": 3751.0, "volume": 10.0} for i in range(20)]

        pos_state = [{"ticket": 8881, "symbol": "XAUUSD", "type": 0, "volume": 0.01, "price_open": 3750.0, "sl": 0.0, "tp": 0.0, "price_current": 3751.0, "profit": 1.0, "magic": em.bridge.MAGIC_NUMBER}]
        mod_calls = []

        async def _open_pos_list(symbol=None):
            return pos_state

        async def _mod_pos(ticket, sl, tp):
            mod_calls.append((ticket, sl, tp))
            if len(mod_calls) == 2:
                return {"retcode": 10016, "comment": "Invalid stops"}
            return {"retcode": 10009, "sl": sl, "tp": tp}

        async def _quote(_sym):
            return (3753.5, 3753.7)  # +0.875 ATR profit on entry 3750

        em.bridge.connect = _ok
        em.bridge.disconnect = _ok
        em.bridge.get_account_info = _acc
        em.bridge.get_rates = _rates
        em.bridge.get_open_positions = _open_pos_list
        em.bridge.modify_position = _mod_pos
        em.bridge.get_symbol_price = _quote
        em.bridge.get_recent_deals = lambda days=1: asyncio.sleep(0, result=[])
        em.post_close_cooldown_seconds = 45.0

        await em.start()
        assert 8881 in em.risk_manager.active_trades
        adopted = em.risk_manager.active_trades[8881]
        assert adopted.initial_sl < 3750.0 and adopted.initial_tp > 3750.0

        # Call #2 fails (retcode=10016) -> BE state must roll back; Call #3 succeeds -> BE activates!
        await em.on_market_tick(3753.5, symbol="XAUUSD")
        assert adopted.break_even_activated is False
        await em.on_market_tick(3753.5, symbol="XAUUSD")
        assert adopted.break_even_activated is True

        # Post-close cooldown blocks rapid re-entry right after trade close
        em.record_trade_closed("XAUUSD")
        pos_state.clear()
        em.risk_manager.remove_trade(8881)
        res_blk = await em.process_signal(TradeSignal(
            signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
            price=3753.5, atr=4.0, wall_price=3748.0, wall_volume=10.0, wall_notional=37480.0,
            wall_type="BID", imbalance_ratio=2.0, normalized_imbalance=0.3,
        ))
        assert res_blk is None
        await em.stop()

    asyncio.run(_run_exec())
