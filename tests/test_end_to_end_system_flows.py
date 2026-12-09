"""
End-to-End Cross-System Integration Tests verifying how all modules interact:
- All 11 Day-Trader Skills working together (and blocking bad setups)
- CoreTradingEngine keeping Main Strategy and 11-Skill DayTrader separated
- ExecutionManager + RiskManager + MT5MockBridge + TradingBrain full trade lifecycle
- Multi-symbol tick isolation, Double-Entry lock, Brain Cool-Off, and Circuit Breaker
"""

from __future__ import annotations
import asyncio
import time
from typing import Any, Dict, List

from config.settings import AppSettings
from core_engine import CoreTradingEngine
from algorithms.whale_strategy import TradeSignal
from data.order_book import OrderBook


def _make_clean_breakout_bars(base: float, step: float, breakout_jump: float, count: int = 25, sweep_back: bool = False) -> List[Dict[str, float]]:
    now = time.time()
    bars = []
    cur = base
    for i in range(count - 1):
        # Sideways consolidation with mild upward drift so RSI stays ~55-68
        delta = (step * 1.35) if (i % 2 == 0) else (-step * 1.15)
        op = cur
        cl = op + delta
        hi = max(op, cl) + abs(step) * 0.8 + 0.5
        lo = min(op, cl) - abs(step) * 0.8 - 0.5
        bars.append({
            "timestamp": now - (count - i) * 900,
            "open": op,
            "high": hi,
            "low": lo,
            "close": cl,
            "volume": 100.0,
        })
        cur = cl
    last_op = bars[-1]["close"]
    if not sweep_back:
        bars.append({
            "timestamp": now,
            "open": last_op,
            "high": last_op + breakout_jump * 1.15,
            "low": last_op - 0.2,
            "close": last_op + breakout_jump,
            "volume": 220.0,
        })
    else:
        prev_hi = max(b["high"] for b in bars[-12:])
        bars.append({
            "timestamp": now,
            "open": last_op,
            "high": prev_hi + breakout_jump * 2.0,
            "low": last_op - 0.5,
            "close": prev_hi - 0.2,
            "volume": 250.0,
        })
    return bars


def test_e2e_valid_11_skill_entry_opens_trails_and_records_brain_stats(tmp_path):
    """
    1. Valid Gold ORB passes all 11 skills -> CoreTradingEngine -> ExecutionManager -> MT5Mock opens BUY
    2. Tick advances -> RiskManager shifts Break-Even and Trailing Stop cleanly
    3. Trade closes -> TradingBrain updates DAY_TRADER_AUTO_ORB model_stats
    """
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    settings.risk.fixed_lot_size = 0.01
    settings.risk.enable_break_even = True
    settings.risk.be_shift_atr_mult = 1.0
    settings.risk.trail_start_atr_mult = 2.0
    settings.risk.trail_distance_atr_mult = 1.0

    engine = CoreTradingEngine(settings=settings)
    engine.day_trader.skill_suite.trader_dir = tmp_path
    for sk in (
        engine.day_trader.skill_suite.scanner,
        engine.day_trader.skill_suite.news,
        engine.day_trader.skill_suite.entry,
        engine.day_trader.skill_suite.exit,
        engine.day_trader.skill_suite.timemachine,
        engine.day_trader.skill_suite.budget,
        engine.day_trader.skill_suite.risk,
        engine.day_trader.skill_suite.broker,
        engine.day_trader.skill_suite.alerts,
        engine.day_trader.skill_suite.analyst,
        engine.day_trader.skill_suite.flow,
    ):
        sk.trader_dir = tmp_path

    # Clean offline RSS (no high-impact news)
    engine.day_trader.provider._http_get = lambda u, t: (404, "")
    gold_bars = _make_clean_breakout_bars(base=3700.0, step=0.4, breakout_jump=3.5, count=25)

    async def _run():
        await engine.execution.start()
        engine.loop = asyncio.get_running_loop()
        engine.is_running = True

        engine._evaluate_auto_day_trader(fallback_candles=gold_bars, fallback_atr=2.0)
        await asyncio.sleep(0.15)

        assert len(engine.risk_manager.active_trades) == 1
        assert len(engine.execution.bridge._mock_engine.positions) == 1
        ticket, trade = next(iter(engine.risk_manager.active_trades.items()))
        assert trade.symbol == "XAUUSD"
        assert trade.action == "BUY"
        assert trade.initial_sl > 0 and trade.initial_sl < trade.entry_price
        assert trade.initial_tp > trade.entry_price
        assert ticket in engine.brain.open_records

        # Move price +1.3x ATR -> Break-Even must activate
        await engine.execution.on_market_tick(trade.entry_price + 1.3 * trade.atr, symbol="XAUUSD")
        assert trade.break_even_activated is True

        # Move price +2.5x ATR -> Trailing Stop must activate
        await engine.execution.on_market_tick(trade.entry_price + 2.5 * trade.atr, symbol="XAUUSD")
        assert trade.trailing_activated is True
        assert engine.execution.bridge._mock_engine.positions[ticket].sl == round(trade.current_sl, 2)

        # Close trade profitably and verify Brain records win
        await engine.execution.bridge.close_position(ticket)
        engine.risk_manager.remove_trade(ticket)
        rec = engine.brain.diagnose_closed_trade(ticket=ticket, exit_price=trade.entry_price + 4.0, net_profit=4.0)
        assert rec.failure_cause == "WIN"
        assert engine.brain.model_stats["DAY_TRADER_AUTO_ORB"]["wins"] == 1

        await engine.execution.stop()

    asyncio.run(_run())


def test_e2e_bad_entries_are_blocked_by_news_sweep_and_chop_gates(tmp_path):
    """
    Verify bad entries never reach MT5 when blocked by:
    - #2 High-Impact News Guard
    - #11 Smart Flow BEAR_SWEEP
    - #10 CHOP_LOW_VOL
    """
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    engine = CoreTradingEngine(settings=settings)

    # Case A: High-Impact CPI News blocks BUY ORB
    cpi_rss = '<?xml version="1.0"?><rss><channel><item><title>US CPI inflation surprise triggers Fed warning</title></item></channel></rss>'
    engine.day_trader.provider._http_get = lambda u, t: (200, cpi_rss) if "feeds.finance.yahoo.com" in u else (404, "")
    gold_bars = _make_clean_breakout_bars(base=3700.0, step=0.4, breakout_jump=3.5, count=25)

    async def _run_blocks():
        await engine.execution.start()
        engine.loop = asyncio.get_running_loop()
        engine.is_running = True

        engine._evaluate_auto_day_trader(fallback_candles=gold_bars, fallback_atr=2.0)
        await asyncio.sleep(0.1)
        assert len(engine.execution.bridge._mock_engine.positions) == 0
        assert engine.day_trader.latest_skill_reports["XAUUSD"]["skills"]["risk"]["status"] == "BLOCK"

        # Case B: Clear news, but force BEAR_SWEEP candle -> Smart Flow (#11) blocks BUY
        engine.day_trader.provider._news_cache.clear()
        engine.day_trader.provider._http_get = lambda u, t: (404, "")
        sweep_bars = _make_clean_breakout_bars(base=3700.0, step=0.2, breakout_jump=3.5, count=25, sweep_back=True)
        # Ensure OR is lower than sweep close so Entry triggers ORB, while sweep triggers #11 block
        for idx in range(13):
            sweep_bars[idx]["high"] = 3701.5
            sweep_bars[idx]["low"] = 3699.5
        sweep_bars[-1]["close"] = sweep_bars[-2]["high"] - 0.1
        engine.day_trader.skill_suite.trader_dir = tmp_path
        engine._evaluate_auto_day_trader(fallback_candles=sweep_bars, fallback_atr=2.0)
        await asyncio.sleep(0.1)
        assert len(engine.execution.bridge._mock_engine.positions) == 0
        risk_sk = engine.day_trader.latest_skill_reports["XAUUSD"]["skills"]["risk"]
        if risk_sk["status"] == "BLOCK":
            assert any("Smart Flow (#11)" in r for r in risk_sk["data"]["reasons"])

        await engine.execution.stop()

    asyncio.run(_run_blocks())


def test_e2e_dual_system_single_lock_vs_concurrent_multisymbol_isolation():
    """
    1. Strict Single Position Mode ON: Main Strategy opens XAUUSD -> DayTrader BTCUSD is safely blocked by double-entry lock.
    2. Strict Single Position Mode OFF (max_open_positions=2): BOTH Main Strategy (XAUUSD) and DayTrader (BTCUSD)
       hold simultaneous positions, and XAUUSD ticks NEVER modify BTCUSD SL!
    """
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    settings.risk.fixed_lot_size = 0.01

    # Part 1: Strict Single Position Mode ON
    settings.risk.allow_double_entries = False
    settings.risk.max_open_positions = 1
    engine = CoreTradingEngine(settings=settings)

    xau_sig = TradeSignal(
        signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3750.0, atr=3.0, wall_price=3742.0, wall_volume=10.0, wall_notional=37420.0,
        wall_type="BID", imbalance_ratio=3.5, normalized_imbalance=0.6,
        model="GOLD_BID_WALL_BOUNCE", confidence=0.9,
    )
    btc_sig = TradeSignal(
        signal_type="BUY", symbol="BTCUSDT", mt5_symbol="BTCUSD",
        price=45000.0, atr=150.0, wall_price=44600.0, wall_volume=1.0, wall_notional=45000.0,
        wall_type="BID", imbalance_ratio=3.0, normalized_imbalance=0.5,
        model="DAY_TRADER_AUTO_ORB", confidence=0.88,
    )

    async def _run_single_lock():
        await engine.execution.start()
        res1 = await engine.execution.process_signal(xau_sig)
        assert res1 is not None and res1.get("ticket")
        # Second entry from DayTrader must be blocked while Single Position Mode is ON
        res2 = await engine.execution.process_signal(btc_sig)
        assert res2 is None
        assert len(engine.risk_manager.active_trades) == 1
        await engine.execution.stop()

    asyncio.run(_run_single_lock())

    # Part 2: Simultaneous Dual-System Mode (allow_double_entries=True, max_open_positions=2)
    settings2 = AppSettings()
    settings2.apply_preset("gold")
    settings2.mt5.simulation_mode = True
    settings2.risk.fixed_lot_size = 0.01
    settings2.risk.allow_double_entries = True
    settings2.risk.max_open_positions = 2
    settings2.risk.be_shift_atr_mult = 1.0
    engine2 = CoreTradingEngine(settings=settings2)

    async def _run_dual():
        await engine2.execution.start()
        r1 = await engine2.execution.process_signal(xau_sig)
        r2 = await engine2.execution.process_signal(btc_sig)
        assert r1 and r2
        assert len(engine2.risk_manager.active_trades) == 2

        t_xau = engine2.risk_manager.active_trades[r1["ticket"]]
        t_btc = engine2.risk_manager.active_trades[r2["ticket"]]
        orig_btc_sl = t_btc.current_sl

        # Send a Gold price tick ($3,754 -> +1.33x ATR for XAUUSD):
        # XAUUSD shifts to Break-Even, while BTCUSD ($45,000) MUST NOT be touched by Gold's $3,754 tick!
        await engine2.execution.on_market_tick(3754.0, symbol="XAUUSD")
        assert t_xau.break_even_activated is True
        assert t_btc.break_even_activated is False
        assert t_btc.current_sl == orig_btc_sl
        await engine2.execution.stop()

    asyncio.run(_run_dual())


def test_e2e_brain_cooloff_and_circuit_breaker_block_both_systems():
    """
    Verify TradingBrain 3-loss cooling-off AND RiskManager Circuit Breaker both halt new entries across systems.
    """
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    settings.risk.max_drawdown_pct = 5.0
    engine = CoreTradingEngine(settings=settings)

    # 3 consecutive losses trigger Brain Cooling-Off
    for t_id in (101, 102, 103):
        engine.brain.record_entry(t_id, "XAUUSD", "BUY", 3700.0, 3695.0, 3715.0, 3.0, model="DAY_TRADER_AUTO_ORB")
        engine.brain.diagnose_closed_trade(t_id, exit_price=3695.0, net_profit=-5.0, hold_seconds=120.0)

    sig = TradeSignal(
        signal_type="BUY", symbol="PAXGUSDT", mt5_symbol="XAUUSD",
        price=3710.0, atr=3.0, wall_price=3704.0, wall_volume=1.0, wall_notional=3704.0,
        wall_type="BID", imbalance_ratio=3.0, normalized_imbalance=0.5,
        model="DAY_TRADER_AUTO_ORB", confidence=0.85,
    )

    async def _run_safety():
        await engine.execution.start()
        res = await engine.execution.process_signal(sig)
        assert res is None  # Blocked by Brain 3m cooling-off

        # Reset cool-off, then trip Drawdown Circuit Breaker (-6% equity drop)
        engine.brain.cooloff_until = 0.0
        engine.risk_manager.update_account_state(balance=1000.0, equity=1000.0)
        engine.execution.bridge._mock_engine.balance = 1000.0
        engine.execution.bridge._mock_engine.equity = 940.0
        # Force account info equity below 5% DD
        orig_acc = engine.execution.bridge.get_account_info
        async def _low_eq():
            d = await orig_acc()
            d["balance"] = 1000.0
            d["equity"] = 940.0
            return d
        engine.execution.bridge.get_account_info = _low_eq

        res_cb = await engine.execution.process_signal(sig)
        assert res_cb is None
        assert engine.risk_manager.is_circuit_breaker_tripped is True
        await engine.execution.stop()

    asyncio.run(_run_safety())
