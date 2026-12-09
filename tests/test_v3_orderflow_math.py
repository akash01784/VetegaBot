"""
Unit tests for the V3 3-Confirmation Mathematical Engine:
Footprint Delta/CVD, Diagonal Imbalance Stack (C1), Big Order Z-Score (C2),
95th-Percentile Absorption & Wick Close (C3), CONSUMED Zone Lock,
Absorption Wick SL, and Self-Adaptive Brain Learning.
"""

from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.v3_orderflow_math import V3OrderFlowMathEngine
from algorithms.trading_brain import TradingBrain
from algorithms.whale_strategy import TradeSignal
from risk.risk_manager import RiskManager


def test_footprint_bar_delta_and_cvd():
    eng = V3OrderFlowMathEngine(window_size=50)
    eng.record_trade(volume=5.0, is_buyer_maker=False, bar_timestamp=100.0)  # Ask +5
    eng.record_trade(volume=2.0, is_buyer_maker=True, bar_timestamp=100.0)   # Bid +2
    assert eng.current_bar_delta == 3.0
    assert eng.cvd == 3.0

    # New bar resets bar_delta, keeps CVD cumulative
    eng.record_trade(volume=4.0, is_buyer_maker=True, bar_timestamp=200.0)
    assert eng.current_bar_delta == -4.0
    assert eng.cvd == -1.0


def test_3_confirmations_and_consumed_zone_lock():
    settings = AppSettings()
    brain = TradingBrain(settings)

    # Seed Footprint negative bar delta (aggressive selling absorbed)
    for ts in (10.0, 20.0, 30.0, 40.0):
        brain.v3_math.record_trade(volume=1.0, is_buyer_maker=False, bar_timestamp=ts)
    brain.v3_math.record_trade(volume=20.0, is_buyer_maker=True, bar_timestamp=50.0)

    # Build OrderBook with 4-level Bullish Diagonal Imbalance Stack (Ask >= 3x Bid) + Big Order Z >= 2.5
    book = OrderBook("BTCUSDT")
    bids = [(64990.0 - i * 5.0, 0.5) for i in range(15)]
    asks = [(65000.0 + i * 5.0, 0.5) for i in range(15)]
    # Make first 4 ask levels >= 3.0x bid (e.g. 2.0 vs 0.5) and level 0 a massive Z-score outlier (25.0 BTC)
    asks[0] = (65000.0, 25.0)
    asks[1] = (65005.0, 2.0)
    asks[2] = (65010.0, 2.0)
    asks[3] = (65015.0, 2.0)
    book.set_snapshot(bids=bids, asks=asks)

    # Exhaustion Bullish Absorption candle: lower low (64980 <= 64985), closes in upper 35% (65008)
    candles = [
        {"open": 65000.0, "high": 65015.0, "low": 64985.0, "close": 64995.0, "volume": 10.0},
        {"open": 64995.0, "high": 65010.0, "low": 64980.0, "close": 65008.0, "volume": 25.0},
    ]

    res = brain.evaluate_v3_entry("BTCUSDT", book, candles, atr=50.0, min_whale_usd=10000.0)
    assert res.c1_pass is True
    assert res.c1_direction == "BUY"
    assert res.c1_stack_count >= 3
    assert res.c2_pass is True
    assert res.c2_z_score >= 2.5
    assert res.c3_pass is True
    assert res.c3_wick_ratio >= 0.65
    assert res.all_confirmed is True
    assert res.action == "BUY"

    # Mark zone as CONSUMED -> re-evaluating at the same price must be blocked!
    brain.mark_zone_consumed("BTCUSDT", book.mid_price, atr=50.0)
    res2 = brain.evaluate_v3_entry("BTCUSDT", book, candles, atr=50.0, min_whale_usd=10000.0)
    assert res2.all_confirmed is False
    assert res2.action == "NONE"


def test_absorption_wick_sl_and_brain_self_learning():
    settings = AppSettings()
    settings.risk.sl_atr_mult = 1.5
    settings.risk.anchor_sl_to_wall = False
    risk_mgr = RiskManager(settings)

    # BUY at 3650, ATR = 2.0, Absorption low wick at 3646.0 -> SL = 3646.0 - 0.5*2.0 = 3645.0
    sig = TradeSignal(
        signal_type="BUY",
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        price=3650.0,
        atr=2.0,
        wall_price=0.0,
        wall_volume=0.0,
        wall_notional=0.0,
        wall_type="BID",
        imbalance_ratio=3.5,
        normalized_imbalance=0.55,
        absorption_extreme_price=3646.0,
    )
    params = risk_mgr.calculate_trade_parameters(sig, 1000.0)
    assert params["sl"] == 3645.0

    # Test Brain Self-Learning tightens thresholds after a loss
    brain = TradingBrain(settings)
    init_z = brain.adaptive_z_threshold
    init_imb = brain.adaptive_imbalance_ratio
    brain.record_entry(999, "XAUUSD", "BUY", 3650.0, 3645.0, 3660.0, atr=2.0, model="V3_3CONF_ABSORPTION")
    brain.diagnose_closed_trade(999, exit_price=3645.0, net_profit=-5.0, hold_seconds=120.0)
    assert brain.adaptive_z_threshold > init_z
    assert brain.adaptive_imbalance_ratio > init_imb
