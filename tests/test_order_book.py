"""
Unit tests for Level 2 Order Book and 1% Imbalance calculation.
"""

import pytest
from data.order_book import OrderBook


def test_order_book_snapshot_and_best_quotes():
    book = OrderBook(symbol="BTCUSDT")

    bids = [(65000.0, 1.5), (64990.0, 3.0), (64980.0, 5.0)]
    asks = [(65010.0, 2.0), (65020.0, 4.0), (65030.0, 6.0)]

    book.set_snapshot(bids, asks, update_id=100)

    assert book.best_bid == (65000.0, 1.5)
    assert book.best_ask == (65010.0, 2.0)
    assert book.mid_price == 65005.0
    assert book.spread == 10.0


def test_order_book_deltas():
    book = OrderBook(symbol="BTCUSDT")
    book.set_snapshot([(65000.0, 1.0)], [(65010.0, 1.0)])

    # Update level with new volume
    book.apply_deltas(bids=[(65005.0, 2.5)], asks=[])
    assert book.best_bid == (65005.0, 2.5)

    # Delete level when volume <= 0
    book.apply_deltas(bids=[(65005.0, 0.0)], asks=[])
    assert book.best_bid == (65000.0, 1.0)


def test_imbalance_calculation():
    book = OrderBook(symbol="BTCUSDT")
    # Mid is 50,000. 1% is 500 dollars (range 49,500 to 50,500)
    bids = [
        (49950.0, 10.0),  # inside 1%
        (49800.0, 20.0),  # inside 1%
        (48000.0, 100.0), # OUTSIDE 1%
    ]
    asks = [
        (50050.0, 5.0),   # inside 1%
        (50200.0, 5.0),   # inside 1%
        (52000.0, 200.0), # OUTSIDE 1%
    ]
    book.set_snapshot(bids, asks)

    imb = book.calculate_imbalance(depth_pct=0.01)

    assert imb["mid_price"] == 50000.0
    assert imb["bid_volume"] == 30.0  # 10 + 20
    assert imb["ask_volume"] == 10.0  # 5 + 5
    assert imb["imbalance_ratio"] == 3.0  # 30 / 10
    # Normalized: (30 - 10) / (30 + 10) = 20 / 40 = 0.5
    assert pytest.approx(imb["normalized_imbalance"], 0.01) == 0.5
