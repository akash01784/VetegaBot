"""
Tests for Autonomous Institutional Master Order Flow Engine V3:
1. Long Liquidation Flush Absorption (Buy Signal)
2. Short Squeeze Exhaustion Reversal (Sell Signal)
3. Multi-Tier Micro-Imbalance Momentum Sweep
"""

import pytest
import time
from config.settings import AppSettings
from algorithms.whale_strategy import WhaleOrderFlowStrategy, TradeSignal
from data.order_book import OrderBook


def test_liquidation_flush_absorption_buy_signal():
    settings = AppSettings()
    signals = []
    strategy = WhaleOrderFlowStrategy(
        settings=settings,
        on_signal=lambda s: signals.append(s),
        warmup_seconds=0.0,
        min_wall_persistence_s=0.0,
        min_book_updates=1,
    )

    # 1. Simulate a heavy Long Liquidation Flush ($60k forced selling)
    strategy.on_liquidation_event({
        "symbol": "BTCUSDT",
        "side": "SELL",  # Forced SELL = Long liquidation
        "price": 82000.0,
        "notional_usd": 65000.0,
        "timestamp": time.time(),
    })

    liq_state = strategy.get_liquidation_cascade_state()
    assert liq_state["is_long_flush"] is True
    assert liq_state["long_liq_usd"] >= 60000.0

    # 2. Feed Order Book where buyers absorb at 82,000
    book = OrderBook("BTCUSDT")
    bids = [(82000.0 - (i * 5), 2.0) for i in range(1, 15)]
    # Strong Bid queue
    bids.append((82000.0, 15.0))
    asks = [(82005.0 + (i * 5), 0.8) for i in range(1, 15)]
    book.set_snapshot(bids, asks)

    # 3. Process order book tick
    sig = strategy.on_order_book_update(book)

    assert sig is not None or len(signals) >= 1
    active_sig = sig or signals[0]
    assert active_sig.signal_type == "BUY"
    assert active_sig.model == "LIQUIDATION_FLUSH_ABSORPTION"
    assert "Liquidation Flush" in active_sig.reason


def test_short_squeeze_exhaustion_sell_signal():
    settings = AppSettings()
    signals = []
    strategy = WhaleOrderFlowStrategy(
        settings=settings,
        on_signal=lambda s: signals.append(s),
        warmup_seconds=0.0,
        min_wall_persistence_s=0.0,
        min_book_updates=1,
    )

    # 1. Simulate a heavy Short Squeeze Flush ($70k forced buying)
    strategy.on_liquidation_event({
        "symbol": "BTCUSDT",
        "side": "BUY",  # Forced BUY = Short liquidation
        "price": 83000.0,
        "notional_usd": 70000.0,
        "timestamp": time.time(),
    })

    liq_state = strategy.get_liquidation_cascade_state()
    assert liq_state["is_short_squeeze"] is True
    assert liq_state["short_liq_usd"] >= 70000.0

    # 2. Feed Order Book where sellers defend at 83,000
    book = OrderBook("BTCUSDT")
    bids = [(82995.0 - (i * 5), 0.8) for i in range(1, 15)]
    asks = [(83000.0 + (i * 5), 2.0) for i in range(1, 15)]
    # Heavy Ask queue
    asks.append((83000.0, 18.0))
    book.set_snapshot(bids, asks)

    # 3. Process order book tick
    sig = strategy.on_order_book_update(book)

    assert sig is not None or len(signals) >= 1
    active_sig = sig or signals[0]
    assert active_sig.signal_type == "SELL"
    assert active_sig.model == "SHORT_SQUEEZE_EXHAUSTION"
    assert "Short Squeeze" in active_sig.reason


def test_multi_tier_imbalance_momentum_sweep():
    settings = AppSettings()
    signals = []
    strategy = WhaleOrderFlowStrategy(
        settings=settings,
        on_signal=lambda s: signals.append(s),
        warmup_seconds=0.0,
        min_wall_persistence_s=0.0,
        min_book_updates=1,
    )

    # Feed tape trade with aggressive buyer volume
    strategy.on_trade({
        "price": 82500.0,
        "volume": 3.0,
        "side": "BUY",
        "timestamp": time.time(),
    })

    # Order book with extreme Top-5 buyer queue skew
    book = OrderBook("BTCUSDT")
    bids = [(82500.0 - (i * 2), 5.0) for i in range(1, 10)]
    asks = [(82502.0 + (i * 2), 1.0) for i in range(1, 10)]
    book.set_snapshot(bids, asks)

    sig = strategy.on_order_book_update(book)

    assert sig is not None or len(signals) >= 1
    active_sig = sig or signals[0]
    assert active_sig.signal_type == "BUY"
    assert active_sig.model == "IMBALANCE_TAPE_SWEEP"


def test_direct_big_order_scalp_signal():
    settings = AppSettings()
    signals = []
    strategy = WhaleOrderFlowStrategy(
        settings=settings,
        on_signal=lambda s: signals.append(s),
        warmup_seconds=0.0,
        min_wall_persistence_s=0.0,
        min_book_updates=1,
    )

    # Order book with a massive Bid Wall ($400k at 82,000)
    book = OrderBook("BTCUSDT")
    bids = [(82000.0 - (i * 2), 1.0) for i in range(1, 15)]
    # Big Bid Order at 82,000
    bids.append((82000.0, 5.0))  # 5 * 82000 = $410,000
    asks = [(82002.0 + (i * 2), 0.8) for i in range(1, 15)]
    book.set_snapshot(bids, asks)

    sig = strategy.on_order_book_update(book)
    assert sig is not None or len(signals) >= 1
    active_sig = sig or signals[0]
    assert active_sig.signal_type == "BUY"
    assert active_sig.model in ["BIG_ORDER_WALL_SCALP", "IMBALANCE_TAPE_SWEEP"]

