"""
Unit tests for Whale Liquidity Wall detection and Aggressive tape tracking.
"""

import pytest
import numpy as np
from algorithms.liquidity_walls import LiquidityWallDetector
from algorithms.aggressive_trades import AggressiveTradeTracker


def test_liquidity_wall_detection_and_pull():
    detector = LiquidityWallDetector(
        std_multiplier=3.0,
        min_notional_usd=100000.0,
        scan_depth_pct=0.05,
    )

    mid = 60000.0
    # Create 20 baseline bids of small volume (0.5 BTC)
    bids = {60000.0 - (i * 10): 0.5 for i in range(1, 21)}
    # Add an abnormally large whale bid order (50 BTC = $3,000,000)
    whale_bid_price = 59500.0
    bids[whale_bid_price] = 50.0

    asks = {60000.0 + (i * 10): 0.5 for i in range(1, 21)}

    # Scan 1: Whale wall detected
    bid_walls, ask_walls, pulled = detector.scan(bids, asks, mid)

    assert len(bid_walls) == 1
    assert bid_walls[0].price == whale_bid_price
    assert bid_walls[0].volume == 50.0
    assert bid_walls[0].z_score > 3.0
    assert len(pulled) == 0

    # Scan 2: Whale pulls the order (volume removed)
    del bids[whale_bid_price]
    bid_walls2, ask_walls2, pulled2 = detector.scan(bids, asks, mid)

    assert len(bid_walls2) == 0
    assert len(pulled2) == 1
    assert pulled2[0].price == whale_bid_price


def test_aggressive_trade_tracker():
    tracker = AggressiveTradeTracker(
        whale_notional_threshold=50000.0,
        window_seconds=60,
    )

    # Small retail trade
    w1 = tracker.add_trade({
        "symbol": "BTCUSDT",
        "price": 60000.0,
        "volume": 0.1,  # $6,000
        "side": "BUY",
        "timestamp": 1000.0,
    })
    assert w1 is None
    assert tracker.rolling_buy_volume == 0.1
    assert tracker.rolling_volume_delta == 0.1

    # Large whale sell trade
    w2 = tracker.add_trade({
        "symbol": "BTCUSDT",
        "price": 60000.0,
        "volume": 2.0,  # $120,000
        "side": "SELL",
        "timestamp": 1002.0,
    })
    assert w2 is not None
    assert w2.side == "SELL"
    assert w2.notional == 120000.0
    assert len(tracker.whale_trades) == 1
    assert tracker.rolling_sell_volume == 2.0
    assert tracker.rolling_volume_delta == (0.1 - 2.0)
