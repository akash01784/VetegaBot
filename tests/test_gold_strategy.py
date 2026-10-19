"""
Comprehensive Unit Tests for Gold Institutional Order Flow Strategy,
Top-Class Order Book Imbalance, Wall Detection, and Risk Sizing (XAUUSD / PAXGUSDT).
"""

import pytest
import time
from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.gold_strategy import GoldOrderFlowStrategy
from risk.risk_manager import RiskManager
from algorithms.whale_strategy import TradeSignal


def test_gold_top_class_imbalance_calculation():
    """Verify Top-5, Top-10, micro-price, and composite imbalance on Gold order book."""
    book = OrderBook("PAXGUSDT")

    # Construct Gold book around $2,650.00
    bids = [(2650.0 - (i * 0.20), 4.0) for i in range(1, 20)]  # 4 oz per level
    asks = [(2650.20 + (i * 0.20), 2.0) for i in range(1, 20)]  # 2 oz per level

    book.set_snapshot(bids, asks)

    top_imb = book.calculate_top_class_imbalance(top_levels=10, depth_pct=0.0025)

    assert top_imb["mid_price"] > 2649.0 and top_imb["mid_price"] < 2651.0
    # Top 5 bids vol = 5 * 4 = 20, top 5 asks vol = 5 * 2 = 10 -> ratio = 2.0
    assert top_imb["top5_ratio"] == 2.0
    assert top_imb["top5_norm"] > 0.0  # Buyers dominate top book
    assert top_imb["composite_score"] > 0.0
    assert top_imb["micro_price"] > top_imb["mid_price"]  # Micro-price pulled upward by bid volume


def test_gold_strategy_bid_wall_bounce_buy():
    """Verify BUY signal generation when Gold tests a Bid Wall and bounces upward."""
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.gold.min_wall_notional_usd = 10000.0  # ~4 oz @ $2650
    settings.gold.wall_std_multiplier = 1.8
    settings.gold.bounce_min_usd = 0.40

    signals = []
    strategy = GoldOrderFlowStrategy(settings=settings, on_signal=lambda s: signals.append(s))

    book = OrderBook("PAXGUSDT")

    # Step 1: Set up book with a Gold Bid Wall at $2,650.00 (e.g. 15 oz = $39,750)
    # Background volume: 1.0 oz per level
    bids_test = [(2650.0 - (i * 0.20), 1.0) for i in range(1, 15)]
    bids_test.append((2650.0, 15.0))  # Bid Support Wall
    asks_test = [(2650.40 + (i * 0.20), 1.0) for i in range(1, 15)]
    book.set_snapshot(bids_test, asks_test)

    # Price tests wall (mid = ~2650.15)
    strategy.on_order_book_update(book)
    assert len(strategy.active_bid_walls) >= 1
    assert strategy.active_bid_walls[0].price == 2650.0

    # Step 2: Price bounces upward to $2651.00 (+0.85 USD from test) with buyer imbalance
    bids_bounce = [(2651.0 - (i * 0.20), 2.5) for i in range(1, 15)]
    bids_bounce.append((2650.0, 15.0))
    asks_bounce = [(2651.20 + (i * 0.20), 1.0) for i in range(1, 15)]
    book.set_snapshot(bids_bounce, asks_bounce)

    sig = strategy.on_order_book_update(book)

    assert sig is not None or len(signals) >= 1
    active_sig = sig or signals[0]
    assert active_sig.signal_type == "BUY"
    assert active_sig.wall_type == "BID"
    assert active_sig.wall_price == 2650.0
    assert "BOUNCE" in active_sig.reason or "GOLD" in active_sig.reason


def test_gold_strategy_ask_wall_rejection_sell():
    """Verify SELL signal generation when Gold tests an Ask Wall and rejects downward."""
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.gold.min_wall_notional_usd = 10000.0
    settings.gold.wall_std_multiplier = 1.8
    settings.gold.bounce_min_usd = 0.40

    signals = []
    strategy = GoldOrderFlowStrategy(settings=settings, on_signal=lambda s: signals.append(s))

    book = OrderBook("PAXGUSDT")

    # Step 1: Set up Ask Wall at $2,660.00 (15 oz = $39,900)
    bids_test = [(2659.60 - (i * 0.20), 1.0) for i in range(1, 15)]
    asks_test = [(2660.0 + (i * 0.20), 1.0) for i in range(1, 15)]
    asks_test.append((2660.0, 15.0))  # Ask Resistance Wall
    book.set_snapshot(bids_test, asks_test)

    # Price tests wall
    strategy.on_order_book_update(book)
    assert len(strategy.active_ask_walls) >= 1

    # Step 2: Price rejects down to $2658.80 (-1.00 USD drop from test) with seller flow
    bids_reject = [(2658.60 - (i * 0.20), 1.0) for i in range(1, 15)]
    asks_reject = [(2659.0 + (i * 0.20), 2.5) for i in range(1, 15)]
    asks_reject.append((2660.0, 15.0))
    book.set_snapshot(bids_reject, asks_reject)

    sig = strategy.on_order_book_update(book)

    assert sig is not None or len(signals) >= 1
    active_sig = sig or signals[0]
    assert active_sig.signal_type == "SELL"
    assert active_sig.wall_type == "ASK"
    assert active_sig.wall_price == 2660.0
    assert "REJECTION" in active_sig.reason or "GOLD" in active_sig.reason


def test_gold_risk_manager_contract_size_and_sl():
    """Verify that RiskManager applies contract_size=100 for XAUUSD to accurately size lots."""
    settings = AppSettings()
    settings.apply_preset("gold")
    settings.risk.risk_per_trade_pct = 1.0  # 1% risk

    rm = RiskManager(settings=settings)
    account_balance = 10000.0  # $100 risk

    sig = TradeSignal(
        signal_type="BUY",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=2650.00,
        atr=2.00,  # $2.00 ATR
        wall_price=2648.00,
        wall_volume=10.0,
        wall_notional=26480.0,
        wall_type="BID",
        imbalance_ratio=1.5,
        normalized_imbalance=0.2,
    )

    params = rm.calculate_trade_parameters(signal=sig, account_balance=account_balance)

    sl_dist = params["sl_distance"]
    lot_size = params["lot_size"]

    # SL distance should be around 1.3x ATR = ~$2.60
    assert sl_dist >= 1.0 and sl_dist <= 5.0

    # With contract_size = 100 oz per lot:
    # Max loss = lot_size * sl_dist * 100
    expected_risk = lot_size * sl_dist * 100.0
    # Should be close to $100 risk (within rounding of 0.01 lot step)
    assert abs(expected_risk - 100.0) < 30.0
    # Must NOT be 100x oversized (e.g. 5.0 lots risking $1,300)
    assert lot_size < 1.0


def test_gold_preset_and_auto_detection():
    """Verify settings preset switching and auto-detection."""
    settings = AppSettings()
    assert not settings.is_gold_active()  # default BTC

    # Apply Gold preset
    settings.apply_preset("gold")
    assert settings.is_gold_active()
    assert settings.exchange.crypto_symbol == "PAXGUSDT"
    assert "XAUUSD" in settings.exchange.mt5_symbol
    assert settings.active_strategy == "gold"

    # Switch back to BTC
    settings.apply_preset("btc")
    assert not settings.is_gold_active()
    assert settings.exchange.crypto_symbol == "BTCUSDT"
    assert "BTCUSD" in settings.exchange.mt5_symbol
