"""
Tests for Coinbase WebSocket feed and Tri-Exchange (Binance + Bybit + Coinbase)
multi-source data collection & order book aggregation for Gold and Bitcoin.
"""

from config.settings import AppSettings
from data.order_book import OrderBook
from data.feed_manager import FeedManager
from data.websocket_coinbase import CoinbaseWebSocketFeed, map_to_coinbase_product


def test_coinbase_symbol_mapping():
    assert map_to_coinbase_product("BTCUSDT") == "BTC-USD"
    assert map_to_coinbase_product("BTCUSDm") == "BTC-USD"
    assert map_to_coinbase_product("PAXGUSDT") == "PAXG-USD"
    assert map_to_coinbase_product("XAUUSD") == "PAXG-USD"


def test_coinbase_l2_and_trade_parsing():
    trades = []
    books = []
    cb = CoinbaseWebSocketFeed(
        symbol="PAXGUSDT",
        on_order_book_update=books.append,
        on_trade=trades.append,
    )

    cb.process_message({
        "channel": "l2_data",
        "events": [{
            "type": "snapshot",
            "product_id": "PAXG-USD",
            "updates": [
                {"side": "bid", "price_level": "3650.00", "new_quantity": "10.0"},
                {"side": "offer", "price_level": "3651.00", "new_quantity": "8.0"},
            ],
        }],
    })
    assert len(books) == 1
    assert cb.order_book.best_bid[0] == 3650.0
    assert cb.order_book.best_ask[0] == 3651.0

    cb.process_message({
        "channel": "market_trades",
        "events": [{
            "trades": [{"price": "3650.50", "size": "2.5", "side": "BUY"}],
        }],
    })
    assert len(trades) == 1
    assert trades[0]["source"] == "coinbase"
    assert trades[0]["price"] == 3650.50
    assert trades[0]["is_buyer_maker"] is False


def test_tri_exchange_order_book_aggregation():
    settings = AppSettings()
    settings.exchange.exchange = "all"
    settings.exchange.crypto_symbol = "BTCUSDT"

    emitted = []
    fm = FeedManager(settings=settings, on_order_book_update=emitted.append)

    bin_book = OrderBook("BTCUSDT")
    byb_book = OrderBook("BTCUSDT")
    cb_book = OrderBook("BTCUSDT")
    fm._source_books = {"binance": bin_book, "bybit": byb_book, "coinbase": cb_book}

    bin_book.set_snapshot(bids=[(65000.0, 2.0)], asks=[(65010.0, 1.5)])
    byb_book.set_snapshot(bids=[(65000.0, 3.0)], asks=[(65010.0, 2.5)])
    cb_book.set_snapshot(bids=[(65000.0, 1.0)], asks=[(65012.0, 4.0)])

    fm._last_agg_emit_time = 0.0
    fm._on_source_book_update("coinbase", cb_book)

    assert len(emitted) == 1
    top_bids = dict(fm.order_book.get_top_bids(5))
    top_asks = dict(fm.order_book.get_top_asks(5))
    # Combined liquidity from all 3 exchanges at 65000.0 = 2.0 + 3.0 + 1.0 = 6.0 BTC
    assert top_bids[65000.0] == 6.0
    # Combined liquidity at 65010.0 = 1.5 + 2.5 = 4.0 BTC
    assert top_asks[65010.0] == 4.0

    summary = fm.get_multi_source_summary()
    assert set(summary.keys()) == {"binance", "bybit", "coinbase"}
