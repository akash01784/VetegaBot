"""
Unit tests for:
1. Double Entry Prevention (strict single-position locking)
2. Safe Stop Loss sizing (never squeezed / tiny on BUY wall bounces, fixed SL support)
3. Institutional Order Flow & Liquidation Mapper (Big Orders, Multi-tier Imbalance, Liquidation Zones)
"""

import pytest
from config.settings import AppSettings
from algorithms.whale_strategy import TradeSignal
from algorithms.order_flow_mapper import OrderFlowMapper
from data.order_book import OrderBook
from risk.risk_manager import RiskManager
from execution.execution_manager import ExecutionManager


@pytest.mark.asyncio
async def test_double_entry_prevention():
    settings = AppSettings()
    settings.mt5.simulation_mode = True
    settings.risk.max_open_positions = 1
    settings.risk.allow_double_entries = False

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

    sig1 = TradeSignal(
        signal_type="BUY",
        symbol="BTCUSDT",
        mt5_symbol="BTCUSD",
        price=60000.0,
        atr=200.0,
        wall_price=59900.0,
        wall_volume=30.0,
        wall_notional=1797000.0,
        wall_type="BID",
        imbalance_ratio=2.0,
        normalized_imbalance=0.3,
    )

    sig2 = TradeSignal(
        signal_type="BUY",
        symbol="BTCUSDT",
        mt5_symbol="BTCUSD",
        price=60050.0,
        atr=200.0,
        wall_price=59950.0,
        wall_volume=25.0,
        wall_notional=1500000.0,
        wall_type="BID",
        imbalance_ratio=2.2,
        normalized_imbalance=0.35,
    )

    # First entry should succeed
    res1 = await exec_mgr.process_signal(sig1)
    assert res1 is not None
    assert len(executed_orders) == 1

    # Second entry while position is active MUST be blocked
    res2 = await exec_mgr.process_signal(sig2)
    assert res2 is None
    assert len(executed_orders) == 1  # Still exactly 1, no duplicate entry!

    await exec_mgr.stop()


def test_buy_stop_loss_not_squeezed_by_close_wall():
    settings = AppSettings()
    settings.risk.sl_atr_mult = 2.1
    settings.risk.anchor_sl_to_wall = True

    risk_mgr = RiskManager(settings)

    # Wall is super close (e.g. wall at 64,980 on entry 65,000, ATR = 300)
    # Without fix, SL was being set to 64,950 (only 50 pts away!).
    # With fix, SL must give at least sl_atr_mult * ATR (2.1 * 300 = 630 pts) room:
    signal = TradeSignal(
        signal_type="BUY",
        symbol="BTCUSDT",
        mt5_symbol="BTCUSD",
        price=65000.0,
        atr=300.0,
        wall_price=64980.0,
        wall_volume=20.0,
        wall_notional=1300000.0,
        wall_type="BID",
        imbalance_ratio=1.8,
        normalized_imbalance=0.25,
    )

    params = risk_mgr.calculate_trade_parameters(signal, account_balance=10000.0)
    sl = params["sl"]
    sl_distance = 65000.0 - sl

    # SL distance must be at least 630 (2.1x ATR), not squeezed to 50 pts
    assert sl <= 64370.0
    assert sl_distance >= 630.0


def test_fixed_stop_loss_override():
    settings = AppSettings()
    settings.risk.fixed_sl_distance = 500.0  # Exact $500 fixed SL distance
    settings.risk.anchor_sl_to_wall = True

    risk_mgr = RiskManager(settings)

    signal = TradeSignal(
        signal_type="BUY",
        symbol="BTCUSDT",
        mt5_symbol="BTCUSD",
        price=65000.0,
        atr=200.0,
        wall_price=64950.0,
        wall_volume=20.0,
        wall_notional=1300000.0,
        wall_type="BID",
        imbalance_ratio=1.8,
        normalized_imbalance=0.25,
    )

    params = risk_mgr.calculate_trade_parameters(signal, account_balance=10000.0)
    sl = params["sl"]
    # Fixed SL of 500 points applied: 65,000 - 500 = 64,500
    assert sl <= 64500.0
    assert abs(65000.0 - sl) >= 500.0


def test_order_flow_and_liquidation_mapper():
    mapper = OrderFlowMapper()
    book = OrderBook("BTCUSDT")

    # Create depth with big orders
    bids = [(65000.0 - (i * 10), 0.5) for i in range(1, 20)]
    bids.append((64800.0, 15.0))  # Big Whale block: $972k
    asks = [(65010.0 + (i * 10), 0.5) for i in range(1, 20)]
    asks.append((65200.0, 10.0))  # Big Ask block: $652k

    book.set_snapshot(bids, asks)

    # 1. Test Big Orders Pre-Mapping
    big_bids, big_asks = mapper.map_big_orders(book, min_notional_usd=50000.0)
    assert len(big_bids) >= 1
    assert big_bids[0]["price"] == 64800.0
    assert big_bids[0]["tier"] == "WHALE"
    assert len(big_asks) >= 1
    assert big_asks[0]["price"] == 65200.0

    # 2. Test Multi-tier Imbalances
    imbalances = mapper.map_multi_tier_imbalances(book)
    assert len(imbalances) == 5
    depth_values = [imb["depth_pct"] for imb in imbalances]
    assert 0.25 in depth_values
    assert 1.00 in depth_values
    assert 5.00 in depth_values

    # 3. Test Estimated Liquidation Zones
    zones = mapper.map_liquidation_zones(mid_price=65000.0, atr=250.0)
    assert len(zones) == 8  # 4 long liq tiers + 4 short liq tiers
    tiers = [z.leverage_tier for z in zones]
    assert "100x" in tiers
    assert "50x" in tiers

    # 4. Test Live Force Order / Liquidation Stream
    liq_ev = mapper.add_liquidation(
        symbol="BTCUSDT",
        side="SELL",  # Forced SELL = Long position liquidated
        price=64750.0,
        volume=1.2,
    )
    assert liq_ev.side == "LONG_LIQ"
    assert liq_ev.notional_usd == 64750.0 * 1.2
    assert len(mapper.recent_liquidations) == 1
