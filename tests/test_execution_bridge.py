"""
Integration tests for MT5 Bridge and End-to-End Whale Strategy Execution.
"""

import pytest
import asyncio
from config.settings import AppSettings
from algorithms.whale_strategy import WhaleOrderFlowStrategy, TradeSignal
from algorithms.liquidity_walls import LiquidityWall
from execution.mt5_mock import MT5MockEngine
from execution.mt5_bridge import MT5ExecutionBridge
from execution.execution_manager import ExecutionManager
from risk.risk_manager import RiskManager
from data.order_book import OrderBook


@pytest.mark.asyncio
async def test_mt5_bridge_lifecycle():
    settings = AppSettings()
    settings.mt5.simulation_mode = True

    bridge = MT5ExecutionBridge(settings.mt5)
    assert await bridge.connect() is True

    # Check account info
    acc = await bridge.get_account_info()
    assert acc["balance"] == 10000.0
    assert acc["equity"] == 10000.0

    # Open Buy position
    res = await bridge.open_position(
        symbol="BTCUSD",
        action="BUY",
        volume=0.5,
        sl=59000.0,
        tp=62000.0,
        comment="Test Trade",
    )
    assert res["retcode"] == 10009
    ticket = res["ticket"]

    # Verify position is open
    positions = await bridge.get_open_positions()
    assert len(positions) == 1
    assert positions[0]["ticket"] == ticket
    assert positions[0]["volume"] == 0.5

    # Modify position
    mod_res = await bridge.modify_position(ticket=ticket, sl=59500.0, tp=62500.0)
    assert mod_res["retcode"] == 10009

    # Close position
    close_res = await bridge.close_position(ticket=ticket)
    assert close_res["retcode"] == 10009

    # Verify position list is now empty
    positions_after = await bridge.get_open_positions()
    assert len(positions_after) == 0

    await bridge.disconnect()


@pytest.mark.asyncio
async def test_end_to_end_whale_strategy_pipeline():
    settings = AppSettings()
    settings.mt5.simulation_mode = True
    settings.whale.wall_std_multiplier = 2.5
    settings.whale.min_wall_notional_usd = 50000.0

    risk_mgr = RiskManager(settings)
    executed_orders = []

    def on_order_event(ev):
        if ev.get("type") == "ORDER_OPENED":
            executed_orders.append(ev)

    exec_mgr = ExecutionManager(
        settings=settings,
        risk_manager=risk_mgr,
        on_order_event=on_order_event,
    )
    await exec_mgr.start()

    signals_caught = []

    def on_signal(sig):
        signals_caught.append(sig)

    strategy = WhaleOrderFlowStrategy(settings=settings, on_signal=on_signal)

    # 1. Feed order book with massive Bid wall at 59,900
    book = OrderBook("BTCUSDT")
    bids = [(59900.0 - (i * 10), 0.5) for i in range(1, 25)]
    bids.append((59900.0, 30.0))  # Whale wall: 30 BTC @ $59,900 = $1,797,000
    asks = [(60000.0 + (i * 10), 0.5) for i in range(1, 25)]

    book.set_snapshot(bids, asks)

    # Step 1: Price tests near the wall
    # Mid = (59900 + 60010) / 2 = 59955 (dist to 59900 is 55 / 59955 = ~0.09%)
    sig1 = strategy.on_order_book_update(book)

    # Step 2: Price bounces upward
    bids_bounced = [(59920.0 - (i * 10), 0.5) for i in range(1, 25)]
    bids_bounced.append((59900.0, 30.0))
    asks_bounced = [(60020.0 + (i * 10), 0.5) for i in range(1, 25)]
    book.set_snapshot(bids_bounced, asks_bounced)

    sig2 = strategy.on_order_book_update(book)

    active_sig = sig2 or sig1 or (signals_caught[0] if signals_caught else None)
    if active_sig:
        await exec_mgr.process_signal(active_sig)

    assert len(signals_caught) >= 1 or active_sig is not None
    assert len(executed_orders) >= 1

    await exec_mgr.stop()

