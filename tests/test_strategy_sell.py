"""
Tests for Ask Wall Rejection (Sell Signal) and WebSocket frame parsing.
"""

import pytest
import json
from config.settings import AppSettings
from algorithms.whale_strategy import WhaleOrderFlowStrategy
from data.order_book import OrderBook
from data.websocket_binance import BinanceWebSocketFeed
from data.websocket_bybit import BybitWebSocketFeed


def test_ask_wall_rejection_signal():
    settings = AppSettings()
    settings.whale.wall_std_multiplier = 2.5
    settings.whale.min_wall_notional_usd = 50000.0

    signals = []
    strategy = WhaleOrderFlowStrategy(settings=settings, on_signal=lambda s: signals.append(s))

    book = OrderBook("BTCUSDT")

    # Bids
    bids = [(59900.0 - (i * 10), 0.5) for i in range(1, 25)]
    # Asks with massive whale resistance wall at 60,100
    asks = [(60100.0 + (i * 10), 0.5) for i in range(1, 25)]
    asks.append((60100.0, 30.0))  # Whale Ask Wall: 30 BTC @ $60,100 = $1,803,000

    # Step 1: Price touches/tests resistance wall
    # Mid = (59890 + 60100) / 2 = 59995 -> (60100 - 59995) / 59995 = 0.0017
    # Let's place mid right near 60,100:
    bids_test = [(60090.0 - (i * 10), 0.5) for i in range(1, 25)]
    asks_test = [(60100.0 + (i * 10), 0.5) for i in range(1, 25)]
    asks_test.append((60100.0, 30.0))
    book.set_snapshot(bids_test, asks_test)
    # Mid = (60080 + 60100) / 2 = 60090. Dist to 60100 = 10 / 60090 = 0.00016 <= 0.0010
    strategy.on_order_book_update(book)

    # Step 2: Price rejects downward away from 60,100
    bids_reject = [(59990.0 - (i * 10), 0.5) for i in range(1, 25)]
    asks_reject = [(60010.0 + (i * 10), 0.5) for i in range(1, 25)]
    asks_reject.append((60100.0, 30.0))
    book.set_snapshot(bids_reject, asks_reject)
    # Mid = 60000. Dist to 60100 = 100 / 60000 = 0.00167 (between 0.0010 and 0.0045)

    sig = strategy.on_order_book_update(book)

    assert sig is not None or len(signals) >= 1
    active_sig = sig or signals[0]
    assert active_sig.signal_type == "SELL"
    assert active_sig.wall_type == "ASK"
    assert active_sig.wall_price == 60100.0


def test_binance_websocket_message_handling():
    book = OrderBook("BTCUSDT")
    feed = BinanceWebSocketFeed(symbol="BTCUSDT", is_futures=True, order_book=book)

    trade_events = []
    feed.on_trade = lambda t: trade_events.append(t)

    # Simulated Binance depthUpdate
    depth_msg = {
        "e": "depthUpdate",
        "E": 123456789,
        "s": "BTCUSDT",
        "u": 1001,
        "b": [["65000.0", "1.5"], ["64990.0", "3.0"]],
        "a": [["65010.0", "2.0"], ["65020.0", "4.0"]],
    }
    feed._handle_message(depth_msg)

    assert book.best_bid == (65000.0, 1.5)
    assert book.best_ask == (65010.0, 2.0)

    # Simulated Binance aggTrade
    agg_msg = {
        "e": "aggTrade",
        "s": "BTCUSDT",
        "p": "65005.0",
        "q": "2.5",
        "m": False,  # Buyer is taker -> BUY
        "T": 1600000000000,
    }
    feed._handle_message(agg_msg)

    assert len(trade_events) == 1
    t = trade_events[0]
    assert t["price"] == 65005.0
    assert t["volume"] == 2.5
    assert t["side"] == "BUY"


def test_bybit_websocket_message_handling():
    book = OrderBook("BTCUSDT")
    feed = BybitWebSocketFeed(symbol="BTCUSDT", is_linear=True, order_book=book)

    trade_events = []
    feed.on_trade = lambda t: trade_events.append(t)

    # Simulated Bybit snapshot
    bybit_book_msg = {
        "topic": "orderbook.50.BTCUSDT",
        "type": "snapshot",
        "data": {
            "s": "BTCUSDT",
            "b": [["64000.0", "5.0"]],
            "a": [["64010.0", "7.0"]],
            "u": 501,
        },
    }
    feed._handle_message(bybit_book_msg)

    assert book.best_bid == (64000.0, 5.0)
    assert book.best_ask == (64010.0, 7.0)

    # Simulated Bybit trade
    bybit_trade_msg = {
        "topic": "publicTrade.BTCUSDT",
        "type": "snapshot",
        "data": [
            {
                "p": "64005.0",
                "v": "3.0",
                "S": "Sell",
                "T": 1600000000000,
            }
        ],
    }
    feed._handle_message(bybit_trade_msg)

    assert len(trade_events) == 1
    t = trade_events[0]
    assert t["price"] == 64005.0
    assert t["volume"] == 3.0
    assert t["side"] == "SELL"
