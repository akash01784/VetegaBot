"""
Full Connector -> Calculator -> Brain -> RiskManager -> MT5Bridge Pipeline Tests
& Latency / Auto-Failover Verification across Coinbase, Bybit, Binance, and MT5.
"""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from config.settings import AppSettings
from core_engine import CoreTradingEngine
from data.order_book import OrderBook
from data.feed_manager import FeedManager
from data.websocket_binance import BinanceWebSocketFeed
from data.websocket_bybit import BybitWebSocketFeed
from data.websocket_coinbase import CoinbaseWebSocketFeed
from algorithms.day_trader_data import MultiSourceCandleProvider
from algorithms.whale_strategy import TradeSignal
import execution.mt5_bridge as mt5_bridge_mod
from execution.mt5_bridge import MT5ExecutionBridge


def test_all_three_ws_trade_feeds_normalize_side_and_buyer_maker_to_brain():
    """
    Verify Binance, Bybit, and Coinbase trade connectors all populate BOTH 'side'
    and 'is_buyer_maker' consistently so AggressiveTradeTracker AND Brain V3 CVD agree 100%.
    """
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    engine = CoreTradingEngine(settings=settings)

    bin_ws = BinanceWebSocketFeed("PAXGUSDT", on_trade=engine._on_trade)
    byb_ws = BybitWebSocketFeed("PAXGUSDT", is_linear=False, on_trade=engine._on_trade)
    cb_ws = CoinbaseWebSocketFeed("PAXGUSDT", on_trade=engine._on_trade)

    now_ms = int(time.time() * 1000)

    # 1. Feed one SELL from Binance (m=True) -> both tape_tracker SELL and v3_math negative CVD
    bin_ws._handle_message({"e": "aggTrade", "p": "3000.0", "q": "4.0", "m": True, "T": now_ms - 2000})
    assert engine.strategy.tape_tracker.rolling_sell_volume == pytest.approx(4.0)
    assert engine.brain.v3_math.cvd == pytest.approx(-4.0)

    # 2. Feed one SELL from Bybit (S='Sell') -> both tape_tracker SELL and v3_math negative CVD
    byb_ws._handle_message({
        "topic": "publicTrade.PAXGUSDT",
        "data": [{"p": "3000.0", "v": "3.0", "S": "Sell", "T": now_ms - 1000}],
    })
    assert engine.strategy.tape_tracker.rolling_sell_volume == pytest.approx(7.0)
    assert engine.brain.v3_math.cvd == pytest.approx(-7.0)

    # 3. Feed one SELL from Coinbase (side='SELL') -> both tape_tracker SELL and v3_math negative CVD
    cb_ws.process_message({
        "channel": "market_trades",
        "events": [{"trades": [{"price": "3000.0", "size": "2.0", "side": "SELL"}]}],
    })
    assert engine.strategy.tape_tracker.rolling_sell_volume == pytest.approx(9.0)
    assert engine.brain.v3_math.cvd == pytest.approx(-9.0)

    # 4. Feed one BUY from Coinbase -> reduces net sell delta consistently
    cb_ws.process_message({
        "channel": "market_trades",
        "events": [{"trades": [{"price": "3000.0", "size": "5.0", "side": "BUY"}]}],
    })
    assert engine.strategy.tape_tracker.rolling_buy_volume == pytest.approx(5.0)
    assert engine.brain.v3_math.cvd == pytest.approx(-4.0)


def test_coinbase_latency_staleness_triggers_auto_failover_in_feed_manager():
    """
    When Coinbase stalls/lags (> stale_seconds), FeedManager excludes the stale quote
    from global aggregation AND fails get_source_book('coinbase') over to the freshest live exchange.
    """
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.exchange.exchange = "all"

    emitted = []
    fm = FeedManager(settings=settings, on_order_book_update=emitted.append)
    fm.stale_seconds = 3.0

    bin_book = OrderBook("PAXGUSDT")
    byb_book = OrderBook("PAXGUSDT")
    cb_book = OrderBook("PAXGUSDT")
    fm._source_books = {"binance": bin_book, "bybit": byb_book, "coinbase": cb_book}
    fm._source_status = {"binance": "CONNECTED", "bybit": "CONNECTED", "coinbase": "CONNECTED"}

    now = time.time()
    bin_book.set_snapshot(bids=[(3700.0, 5.0)], asks=[(3701.0, 4.0)])
    byb_book.set_snapshot(bids=[(3700.2, 3.0)], asks=[(3701.2, 3.0)])
    cb_book.set_snapshot(bids=[(3650.0, 20.0)], asks=[(3651.0, 20.0)])  # stale old price
    cb_book.last_update_time = now - 10.0  # 10s stale > 3s limit

    fm._last_agg_emit_time = 0.0
    fm._on_source_book_update("binance", bin_book)

    assert len(emitted) == 1
    # Stale 3650 Coinbase quote was ignored -> global mid stays near ~3700.6 (not corrupted to 3650)
    assert fm.order_book.mid_price > 3695.0

    # Asking for 'coinbase' book automatically fails over to a healthy live venue
    active_for_brain = fm.get_source_book("coinbase")
    assert active_for_brain is not None
    assert active_for_brain.mid_price > 3695.0

    summary = fm.get_multi_source_summary()
    assert summary["coinbase"]["stale"] is True
    assert summary["coinbase"]["status"] == "STALE"
    assert summary["binance"]["stale"] is False


def test_mt5_symbol_resolution_skips_disabled_and_maps_paxg_plus_15m_timeframe(monkeypatch):
    """
    Verify:
    1. MT5ExecutionBridge.resolve_symbol maps PAXGUSDT/GOLD -> tradable XAUUSDm (skipping disabled XAUUSD)
    2. _sync_get_rates honors '15m' using TIMEFRAME_M15 instead of silently falling back to 1m
    """
    recorded_tfs = []

    class FakeMT5:
        TIMEFRAME_M1 = 1
        TIMEFRAME_M5 = 5
        TIMEFRAME_M15 = 15
        TIMEFRAME_M30 = 30
        TIMEFRAME_H1 = 16385
        TIMEFRAME_H4 = 16388
        TIMEFRAME_D1 = 16408

        @staticmethod
        def symbol_info(sym):
            if sym == "XAUUSD":
                return SimpleNamespace(name="XAUUSD", trade_mode=0)  # Disabled/view-only
            if sym == "XAUUSDm":
                return SimpleNamespace(name="XAUUSDm", trade_mode=4)  # Active Exness suffix
            if sym == "BTCUSDm":
                return SimpleNamespace(name="BTCUSDm", trade_mode=4)
            return None

        @staticmethod
        def symbols_get():
            return [
                SimpleNamespace(name="XAUUSD", trade_mode=0),
                SimpleNamespace(name="XAUUSDm", trade_mode=4),
                SimpleNamespace(name="BTCUSDm", trade_mode=4),
            ]

        @staticmethod
        def symbol_select(sym, enable):
            return True

        @staticmethod
        def copy_rates_from_pos(sym, tf, start, count):
            recorded_tfs.append((sym, tf))
            return [(1700000000.0 + i * 900, 3700.0, 3702.0, 3699.0, 3701.0, 50.0, 10.0) for i in range(count)]

    monkeypatch.setattr(mt5_bridge_mod, "MT5_AVAILABLE", True)
    monkeypatch.setattr(mt5_bridge_mod, "mt5", FakeMT5)

    settings = AppSettings()
    settings.mt5.simulation_mode = False
    bridge = MT5ExecutionBridge(settings.mt5)
    bridge.use_mock = False
    bridge.is_connected = True

    # Must map Gold/PAXG variants cleanly to tradable 'XAUUSDm' (not disabled 'XAUUSD' or invalid 'PAXGUSDT')
    assert bridge.resolve_symbol("PAXGUSDT") == "XAUUSDm"
    assert bridge.resolve_symbol("GOLD") == "XAUUSDm"
    assert bridge.resolve_symbol("XAUUSD") == "XAUUSDm"
    assert bridge.resolve_symbol("BTCUSDT") == "BTCUSDm"

    rates = bridge._sync_get_rates("PAXGUSDT", timeframe="15m", count=20)
    assert len(rates) == 20
    assert recorded_tfs[-1] == ("XAUUSDm", FakeMT5.TIMEFRAME_M15)


def test_full_gold_sell_connector_to_brain_to_mt5_execution_flow():
    """
    End-to-End verification of a GOLD SELL flow:
    OrderBook -> Strategy/Brain Hyper-Math & Alignment -> RiskManager (100oz)
    -> ExecutionManager resolves 'PAXGUSDT'/'XAUUSD' -> MT5 Bridge opens valid tradable Gold SELL.
    """
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    settings.risk.fixed_lot_size = 0.02
    settings.risk.enable_trading_brain = True

    engine = CoreTradingEngine(settings=settings)

    async def _run():
        await engine.execution.start()
        engine.loop = asyncio.get_running_loop()
        engine.is_running = True

        # Build aligned bearish Gold L2 OrderBook
        book = OrderBook("PAXGUSDT")
        bids = [(3750.0 - i * 0.2, 2.0) for i in range(15)]
        asks = [(3750.2 + i * 0.2, 8.0) for i in range(15)]
        book.set_snapshot(bids=bids, asks=asks)

        # Feed bearish aggressive sells so delta_ratio < 0.45 and Brain agrees
        for k in range(5):
            engine._on_trade({
                "symbol": "PAXGUSDT", "price": 3750.1, "volume": 5.0,
                "side": "SELL", "timestamp": time.time() + k * 0.01,
            })

        # Feed OrderBook snapshot so Brain computes HyperMath, FlowMap, CKS OFI
        engine._on_order_book_update(book)

        sig = TradeSignal(
            signal_type="SELL",
            symbol="PAXGUSDT",
            mt5_symbol="PAXGUSDT",  # Intentionally test raw sensor symbol normalization
            price=book.mid_price,
            atr=2.0,
            wall_price=3754.0,
            wall_volume=10.0,
            wall_notional=37540.0,
            wall_type="ASK",
            imbalance_ratio=0.25,
            normalized_imbalance=-0.60,
            model="GOLD_WALL_REJECTION",
            confidence=0.88,
        )

        # Evaluate directly via _on_strategy_signal -> async execution
        accepted = engine._on_strategy_signal(sig)
        assert accepted is True
        await asyncio.sleep(0.10)

        assert len(engine.risk_manager.active_trades) == 1
        t_id, trade = next(iter(engine.risk_manager.active_trades.items()))
        # Symbol normalized cleanly to executable MT5 Gold symbol (not PAXGUSDT)
        assert trade.symbol == "XAUUSD"
        assert trade.action == "SELL"
        assert trade.initial_sl > trade.entry_price
        assert trade.initial_tp < trade.entry_price
        assert t_id in engine.brain.open_records

        await engine.execution.stop()

    asyncio.run(_run())


def test_multisource_provider_latency_cooldown_and_auto_conversion():
    """
    When Bybit & Coinbase are blocked/failing, MultiSourceCandleProvider skips them
    during cooldown (0ms waste) and automatically fails over to Binance/other live feed.
    """
    now_s = int(time.time())
    binance_rows = [
        [int((now_s - (25 - i) * 900) * 1000), "3700", "3702", "3699", "3701", "10"]
        for i in range(25)
    ]

    called_urls = []

    def fake_http(url: str, timeout: float):
        called_urls.append(url)
        if "bybit.com" in url or "coinbase.com" in url:
            return 503, "Blocked"
        if "binance.com" in url:
            return 200, json.dumps(binance_rows)
        return 404, ""

    prov = MultiSourceCandleProvider(http_get=fake_http, cache_ttl_seconds=0.0)
    prov.source_cooldown_seconds = 60.0

    # First call probes Bybit (503) -> Coinbase (503) -> converts automatically to BINANCE
    r1 = prov.fetch_candles("XAUUSD", timeframe="15m", count=20)
    assert r1.ok and r1.source == "BINANCE"
    assert len([u for u in called_urls if "bybit.com" in u]) == 1

    health = prov.get_source_health()
    assert health["BYBIT"]["status"] == "COOLDOWN"
    assert health["COINBASE"]["status"] == "COOLDOWN"
    assert health["BINANCE"]["status"] == "HEALTHY"

    # Second immediate call skips cooled-down Bybit/Coinbase in 0ms and hits BINANCE directly!
    called_urls.clear()
    r2 = prov.fetch_candles("XAUUSD", timeframe="15m", count=20, force_refresh=True)
    assert r2.ok and r2.source == "BINANCE"
    assert all("binance.com" in u for u in called_urls)
