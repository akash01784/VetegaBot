import asyncio
import math
import time
from pathlib import Path

import pytest

from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.time_tabula import TimeTabulaEngine
from algorithms.trading_brain import TradingBrain
from algorithms.whale_strategy import TradeSignal
from core_engine import CoreTradingEngine


def _make_chart_with_level_reactions(atr: float = 4.0):
    """
    Synthetic 40-bar Gold chart where:
    - $3780.0 acted as strong BUY support (2 bounces with lower rejection wicks & volume)
    - $3820.0 failed as SELL resistance once (full-body breakout) and held once near $3815
    - Current bar sits right in the middle around $3796.0
    """
    bars = []
    t0 = 1796400000.0
    # Path visits $3780 twice with strong rebounds
    closes = [
        3795, 3788, 3781, 3786, 3792, 3798, 3803, 3808,
        3814, 3819, 3824, 3827, 3822, 3812, 3802, 3793,
        3784, 3780.5, 3787, 3794, 3800, 3806, 3813, 3814.5,
        3809, 3802, 3796, 3792, 3794, 3796, 3795, 3796.0,
    ]
    for i, c in enumerate(closes):
        prev_c = closes[i - 1] if i > 0 else c - 0.5
        o = prev_c
        h = max(o, c) + 1.2
        l = min(o, c) - 1.2
        vol = 120.0
        # Inject strong lower rejection wick + volume at $3780 visits (idx 2, 17)
        if i in (2, 17):
            l = 3779.6
            o = 3783.0
            h = 3785.0
            vol = 260.0
        # Full-body breakout through $3820 at idx 10
        if i == 10:
            o = 3819.0
            h = 3825.5
            l = 3818.5
            vol = 240.0
        bars.append({
            "timestamp": t0 + i * 900.0,
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": vol,
        })
    return bars


def test_tabula_roadmap_preplans_buy_below_and_sell_above_with_rules(tmp_path):
    tt = TimeTabulaEngine(storage_path=tmp_path / "tabula.json")
    candles = _make_chart_with_level_reactions()
    mid = 3796.0
    atr = 4.5

    cb = OrderBook("PAXGUSDT")
    cb.set_snapshot(
        bids=[[3792.0, 4.0], [3788.0, 5.0], [3780.0, 95.0], [3775.0, 8.0], [3770.0, 7.0]],
        asks=[[3800.0, 4.0], [3805.0, 5.0], [3815.0, 110.0], [3820.0, 8.0], [3825.0, 6.0]],
    )
    flow_map = {
        "liquidation_zones": [
            {"zone_type": "LONG_LIQUIDATION_ZONE", "leverage_tier": "100x", "center_price": 3768.0},
            {"zone_type": "SHORT_LIQUIDATION_ZONE", "leverage_tier": "100x", "center_price": 3828.0},
        ]
    }

    rm = tt.build_roadmap(
        symbol="PAXGUSDT",
        mt5_symbol="XAUUSD",
        mid=mid,
        atr=atr,
        coinbase_book=cb,
        candles=candles,
        flow_map=flow_map,
        trend_direction="NEUTRAL",
    )

    assert rm.asset == "GOLD"
    assert len(rm.buy_zones) >= 2
    assert len(rm.sell_zones) >= 2

    # Nearest BUY should sit strictly below mid with valid bracket & rules
    b0 = rm.buy_zones[0]
    assert b0.side == "BUY"
    assert b0.target_price < mid
    assert b0.planned_sl < b0.target_price < b0.planned_tp
    assert b0.planned_rr >= 1.8
    assert b0.status == "WAITING"  # market hasn't arrived yet!
    assert len(b0.in_favor_rules) >= 4
    assert len(b0.against_us_rules) >= 4

    # Institutional Coinbase Big Bid ($3780) + Chart historical support zone must be present in roadmap
    cb_buy = next((z for z in rm.buy_zones if any("CB_BIG_BID" in s for s in z.sources)), None)
    assert cb_buy is not None
    assert abs(cb_buy.target_price - 3780.0) <= 1.0
    assert cb_buy.chart_touches >= 1

    # Institutional Coinbase Big Ask ($3815) above mid must be present in SELL roadmap
    cb_sell = next((z for z in rm.sell_zones if any("CB_BIG_ASK" in s for s in z.sources)), None)
    assert cb_sell is not None
    assert cb_sell.side == "SELL"
    assert cb_sell.target_price > mid
    assert cb_sell.planned_sl > cb_sell.target_price > cb_sell.planned_tp
    assert cb_sell.planned_rr >= 1.8


def test_tabula_historical_chart_analysis_distinguishes_bounce_from_breakout():
    candles = _make_chart_with_level_reactions()
    touches_3780, rate_3780, win_3780, _ = TimeTabulaEngine.analyze_chart_level_behavior(candles, 3780.0, "BUY", 4.0)
    assert touches_3780 >= 2
    assert rate_3780 >= 0.65
    assert "REJECTION_WICK" in win_3780 or "VOLUME_ABSORPTION" in win_3780


def test_tabula_arrival_executes_when_in_favor_and_aborts_on_adverse_trap(tmp_path):
    mem_file = tmp_path / "tabula.json"
    tt = TimeTabulaEngine(storage_path=mem_file)
    mid = 3815.0
    atr = 4.5

    cb = OrderBook("PAXGUSDT")
    cb.set_snapshot(
        bids=[[3812.0, 5.0], [3810.0, 6.0], [3790.0, 20.0], [3785.0, 10.0]],
        asks=[[3815.0, 120.0], [3818.0, 12.0], [3820.0, 10.0], [3825.0, 8.0]],
    )
    candles = _make_chart_with_level_reactions()
    # Set last bar bearish rejection candle right at 3815
    candles.append({
        "timestamp": 1796500000.0,
        "open": 3816.2,
        "high": 3818.5,
        "low": 3814.0,
        "close": 3814.8,
        "volume": 200.0,
    })
    rm = tt.build_roadmap("PAXGUSDT", "XAUUSD", mid=mid, atr=atr, coinbase_book=cb, candles=candles)

    # Case 1: In-favor SELL flow when price arrives at $3815
    chosen = tt.evaluate_arrival_and_behavior(
        roadmap=rm,
        top_imbalance={"top5_norm": -0.45, "composite_score": -0.35, "micro_bias_usd": -0.30, "cks_ofi_norm": -0.38, "cancel_churn_ratio": 0.05},
        macro_imbalance={"normalized_imbalance": -0.32},
        delta_ratio=0.32,
        hyper_math={"absorption": "BEARISH_ABSORPTION", "vpin": 0.45},
        vpin=0.45,
        candles=candles,
        coinbase_book=cb,
    )
    assert chosen is not None
    assert chosen.side == "SELL"
    assert chosen.arrival_verdict == "EXECUTE"
    assert chosen.status == "TRIGGERED"

    # Case 2: Adverse Trap -> Coinbase Ask wall pulled & buyers surge through resistance
    tt._zone_cooldowns.clear()
    cb_pulled = OrderBook("PAXGUSDT")
    cb_pulled.set_snapshot(
        bids=[[3814.5, 90.0], [3813.0, 60.0], [3811.0, 40.0], [3809.0, 25.0]],
        asks=[[3815.0, 2.0], [3825.0, 15.0], [3830.0, 10.0], [3835.0, 8.0]],
    )
    candles_break = list(candles[:-1]) + [{
        "timestamp": 1796500900.0,
        "open": 3813.0,
        "high": 3818.0,
        "low": 3812.8,
        "close": 3817.5,
        "volume": 280.0,
    }]
    rm2 = tt.build_roadmap("PAXGUSDT", "XAUUSD", mid=mid, atr=atr, coinbase_book=cb, candles=candles_break)
    aborted = tt.evaluate_arrival_and_behavior(
        roadmap=rm2,
        top_imbalance={"top5_norm": +0.42, "composite_score": +0.35, "micro_bias_usd": +0.30, "cks_ofi_norm": +0.45, "cancel_churn_ratio": 0.65},
        macro_imbalance={"normalized_imbalance": +0.30},
        delta_ratio=0.72,
        hyper_math={"absorption": "BULLISH_ABSORPTION", "vpin": 0.88},
        vpin=0.88,
        candles=candles_break,
        coinbase_book=cb_pulled,  # Wall pulled right on arrival!
    )
    assert aborted is None
    aborted_zones = [z for z in rm2.sell_zones if z.arrival_verdict == "ABORT_ADVERSE"]
    assert len(aborted_zones) >= 1
    assert aborted_zones[0].status == "ABORTED_ADVERSE"

    # Verify failure warning persisted to disk and survives reload
    tt_reloaded = TimeTabulaEngine(storage_path=mem_file)
    assert len(tt_reloaded.zone_memory) >= 1
    any_rec = next(iter(tt_reloaded.zone_memory.values()))
    assert any_rec.sell_losses >= 1
    assert "WALL_PULLED" in any_rec.failing_behaviors


def test_post_entry_behavior_watchdog_hold_lock_and_early_exit(tmp_path):
    settings = AppSettings()
    settings.mt5.simulation_mode = True
    settings.risk.min_trade_hold_seconds = 0.0  # allow unit verification without real sleep
    settings.risk.no_sl_no_tp_mode = False
    engine = CoreTradingEngine(settings=settings, brain_memory_path=tmp_path / "brain_mem.json")

    async def _run():
        await engine.execution.start()
        engine.execution.bridge._mock_engine.update_market_price("XAUUSD", 3800.0, 3800.0)
        sig = TradeSignal(
            signal_type="SELL",
            symbol="PAXGUSDT",
            mt5_symbol="XAUUSD",
            price=3800.0,
            atr=4.0,
            wall_price=3804.0,
            wall_volume=50.0,
            wall_notional=190000.0,
            wall_type="ASK",
            imbalance_ratio=0.4,
            normalized_imbalance=-0.4,
            reason="UNIT_TEST_TABULA_SELL",
        )
        res = await engine.execution.process_signal(sig)
        ticket = int(res["ticket"])
        trade = engine.risk_manager.active_trades[ticket]
        initial_sl = trade.current_sl

        # 1. Price moving in favor (down to 3797.5 = +0.625 ATR) with favorable flow -> HOLD_FAVORABLE
        book_fav = OrderBook("PAXGUSDT")
        book_fav.set_snapshot([[3797.0, 10.0]], [[3797.8, 40.0], [3804.0, 50.0]])
        st1 = engine.brain.time_tabula.evaluate_post_entry_behavior(
            ticket=ticket, symbol=trade.symbol, action="SELL",
            entry_price=3800.0, current_price=3797.5, current_sl=trade.current_sl, atr=4.0,
            open_time=trade.open_time - 60.0, min_hold_seconds=45.0, anchored_wall_price=3804.0,
            top_imbalance={"top5_norm": -0.35, "composite_score": -0.30, "micro_bias_usd": -0.25, "cks_ofi_norm": -0.30},
            delta_ratio=0.35, order_book=book_fav,
        )
        assert st1.recommended_action == "HOLD_FAVORABLE"

        # 1b. Early warning while near flat/small drawdown (3800.4 = -0.10 ATR) -> SHIFT_SL_WAIT (tightens SL & stays open!)
        engine.execution.bridge._mock_engine.update_market_price("XAUUSD", 3800.4, 3800.4)
        st_shift = engine.brain.time_tabula.evaluate_post_entry_behavior(
            ticket=ticket, symbol=trade.symbol, action="SELL",
            entry_price=3800.0, current_price=3800.4, current_sl=trade.current_sl, atr=4.0,
            open_time=trade.open_time - 60.0, min_hold_seconds=45.0, anchored_wall_price=3804.0,
            top_imbalance={"top5_norm": +0.25, "composite_score": +0.20, "micro_bias_usd": +0.70, "cks_ofi_norm": +0.25},
            delta_ratio=0.66, order_book=book_fav,
        )
        assert st_shift.recommended_action == "SHIFT_SL_WAIT"
        assert st_shift.suggested_sl is not None and st_shift.suggested_sl < initial_sl
        await engine.execution.apply_tabula_defense(st_shift)
        assert ticket in engine.risk_manager.active_trades  # Keeps waiting behind shifted SL!
        assert engine.risk_manager.active_trades[ticket].current_sl == pytest.approx(st_shift.suggested_sl, abs=1e-4)
        engine.execution._last_tabula_defense_time.pop(ticket, None)  # allow immediate next-step test check

        # 2. Now in profit (+0.75 ATR @ 3797.0) BUT mounting opposition -> LOCK_TIGHT_DEFENSE (shifts SL into BE/profit)
        engine.execution.bridge._mock_engine.update_market_price("XAUUSD", 3797.0, 3797.0)
        st2 = engine.brain.time_tabula.evaluate_post_entry_behavior(
            ticket=ticket, symbol=trade.symbol, action="SELL",
            entry_price=3800.0, current_price=3797.0, current_sl=trade.current_sl, atr=4.0,
            open_time=trade.open_time - 60.0, min_hold_seconds=45.0, anchored_wall_price=3804.0,
            top_imbalance={"top5_norm": +0.30, "composite_score": +0.25, "micro_bias_usd": +0.80, "cks_ofi_norm": +0.28},
            delta_ratio=0.70, hyper_math={"absorption": "BULLISH_ABSORPTION"}, order_book=book_fav,
        )
        assert st2.recommended_action == "LOCK_TIGHT_DEFENSE"
        assert st2.suggested_sl is not None and st2.suggested_sl < initial_sl

        await engine.execution.apply_tabula_defense(st2)
        assert engine.risk_manager.active_trades[ticket].current_sl == pytest.approx(st2.suggested_sl, abs=1e-4)

        # 3. Price moves adversely above entry (3802.8 = -0.70 ATR) and Ask wall gone for 3 consecutive checks -> EARLY_DEFENSIVE_EXIT
        book_broken = OrderBook("PAXGUSDT")
        book_broken.set_snapshot([[3802.7, 90.0]], [[3803.0, 5.0], [3810.0, 5.0]])  # 3804 wall gone!
        engine.execution.bridge._mock_engine.update_market_price("XAUUSD", 3802.8, 3802.8)
        st3 = None
        for _ in range(3):
            st3 = engine.brain.time_tabula.evaluate_post_entry_behavior(
                ticket=ticket, symbol=trade.symbol, action="SELL",
                entry_price=3800.0, current_price=3802.8, current_sl=trade.current_sl, atr=4.0,
                open_time=trade.open_time - 90.0, min_hold_seconds=45.0, anchored_wall_price=3804.0,
                top_imbalance={"top5_norm": +0.45, "composite_score": +0.35, "micro_bias_usd": +0.90, "cks_ofi_norm": +0.40},
                delta_ratio=0.75, hyper_math={"absorption": "BULLISH_ABSORPTION", "vpin": 0.88}, vpin=0.88, order_book=book_broken,
            )
        assert st3.recommended_action == "EARLY_DEFENSIVE_EXIT"
        await engine.execution.apply_tabula_defense(st3)
        assert ticket not in engine.risk_manager.active_trades
        await engine.execution.stop()

    asyncio.run(_run())


def test_tabula_mirror_symmetry_and_gui_tab_loads():
    tt = TimeTabulaEngine()
    mid = 1000.0
    atr = 10.0
    cb_a = OrderBook("BTCUSDT")
    cb_a.set_snapshot([[990.0, 10.0], [980.0, 50.0]], [[1010.0, 10.0], [1020.0, 50.0]])
    rm = tt.build_roadmap("BTCUSDT", "BTCUSD", mid=mid, atr=atr, coinbase_book=cb_a)
    assert len(rm.buy_zones) >= 1 and len(rm.sell_zones) >= 1
    assert math.isclose(mid - rm.buy_zones[0].target_price, rm.sell_zones[0].target_price - mid, rel_tol=1e-3)

    # Ensure GUI tabula tab and ChartTab roadmap overlays instantiate cleanly
    import tkinter as tk
    from gui.tabs.tabula_tab import TimeTabulaTab
    from gui.tabs.chart_tab import ChartTab

    settings = AppSettings()
    engine = CoreTradingEngine(settings=settings)
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("No GUI display available in this environment")
    root.withdraw()
    tab = TimeTabulaTab(root, settings=settings, engine=engine)
    tab.update_tabula(rm.to_dict())
    assert "BTCUSD" in tab.lbl_meta.cget("text")

    chart = ChartTab(root, settings=settings, engine=engine)
    chart.candles = [
        {"timestamp": 1796400000.0 + i * 60.0, "open": 1000.0, "high": 1005.0, "low": 995.0, "close": 1001.0, "volume": 10.0}
        for i in range(25)
    ]
    chart.update_tabula(rm.to_dict())
    texts = [chart.canvas.itemcget(item, "text") for item in chart.canvas.find_all() if chart.canvas.type(item) == "text"]
    assert any("PLAN BUY ENTRY" in t or "PLAN SELL ENTRY" in t for t in texts)

    # Verify interactive zoom in / zoom out / drag pan & explicit BUY ZONE, SELL ZONE, SL, TP, Wall labels on Gold chart
    from types import SimpleNamespace
    gold_settings = AppSettings()
    gold_settings.apply_preset("gold")
    gold_engine = CoreTradingEngine(settings=gold_settings)
    gold_candles = _make_chart_with_level_reactions()
    gold_rm = tt.build_roadmap("PAXGUSDT", "XAUUSD", mid=float(gold_candles[-1]["close"]), atr=4.5, candles=gold_candles)
    assert gold_rm.buy_zones[0].target_price < gold_rm.sell_zones[0].target_price
    gold_chart = ChartTab(root, settings=gold_settings, engine=gold_engine)
    gold_chart.candles = [
        {
            "timestamp": 1796400000.0 + i * 60.0,
            "open": 3792.0 if i == 132 else 3785.0 + (i % 6),
            "high": 3816.0,
            "low": 3774.0,
            "close": 3794.0 + (i % 6),
            "volume": 380.0 if i == 132 else 120.0,
        }
        for i in range(140)
    ]
    gold_chart.live_bid = 3795.0
    gold_chart.bid_walls = [{"price": 3788.0, "notional": 180000.0}]
    gold_chart.ask_walls = [{"price": 3806.0, "notional": 195000.0}]
    # Cross-venue absorption coordinate (PAXGUSDT @ 3750 -> translated +45 onto XAUUSD @ 3795 -> ~3788)
    gold_chart.update_market_data({
        "mid_price": 3750.0,
        "v3_status": {
            "c1_pass": True, "c1_direction": "BUY", "c1_stack_count": 3,
            "c2_pass": True, "c2_z_score": 2.9, "c2_big_order_usd": 140000.0,
            "c3_pass": True, "c3_absorption_pct": 97.0, "c3_absorption_extreme": 3743.0,
            "cvd": 42.0, "bar_delta": 12.0, "all_confirmed": True,
        },
    })
    assert abs(gold_chart.absorption_events[-1]["price"] - 3788.0) <= 1.0
    gold_chart.update_tabula(gold_rm.to_dict())

    assert not hasattr(gold_chart, "vol_h")
    # Price lock keeps min_p/max_p steady across normal live ticks
    locked_bounds = (gold_chart.min_p, gold_chart.max_p)
    gold_chart.candles[-1]["close"] += 0.25
    gold_chart._render_exness_chart(force=False)
    assert (gold_chart.min_p, gold_chart.max_p) == locked_bounds
    start_vis = gold_chart.visible_bars
    gold_chart.zoom_in()
    assert gold_chart.visible_bars < start_vis
    gold_chart.zoom_out()
    assert gold_chart.visible_bars >= start_vis

    # TradingView Right Price Axis drag: drag UP stretches y_zoom, drag DOWN compresses y_zoom
    price_axis_x = gold_chart.canvas_w - gold_chart.margin_right + 15.0
    gold_chart._on_drag_start(SimpleNamespace(x=price_axis_x, y=200.0))
    gold_chart._on_drag_motion(SimpleNamespace(x=price_axis_x, y=120.0))
    assert gold_chart.y_zoom > 1.0
    gold_chart._on_drag_motion(SimpleNamespace(x=price_axis_x, y=320.0))
    assert gold_chart.y_zoom < 1.0
    gold_chart._on_drag_end(SimpleNamespace(x=price_axis_x, y=320.0))

    # TradingView Bottom Time Axis drag: drag RIGHT zooms in (fewer bars), drag LEFT zooms out
    gold_chart.reset_zoom()
    time_axis_y = gold_chart.margin_top + gold_chart.chart_h + 10.0
    gold_chart._on_drag_start(SimpleNamespace(x=400.0, y=time_axis_y))
    gold_chart._on_drag_motion(SimpleNamespace(x=500.0, y=time_axis_y))
    assert gold_chart.visible_bars < 60
    gold_chart._on_drag_end(SimpleNamespace(x=500.0, y=time_axis_y))

    # Main chart horizontal + vertical pan (small right shift moves live candles toward right margin; larger drag scrolls history)
    gold_chart.reset_zoom()
    prev_x_latest = gold_chart._render_x_latest
    gold_chart._on_drag_start(SimpleNamespace(x=200.0, y=200.0))
    gold_chart._on_drag_motion(SimpleNamespace(x=260.0, y=250.0))
    assert gold_chart._render_x_latest > prev_x_latest
    assert gold_chart.y_pan_price != 0.0
    gold_chart._on_drag_motion(SimpleNamespace(x=520.0, y=250.0))
    gold_chart._on_drag_end(SimpleNamespace(x=520.0, y=250.0))
    assert gold_chart.view_offset > 0
    gold_chart.reset_zoom()
    assert gold_chart.visible_bars == 60 and gold_chart.view_offset == 0 and gold_chart.y_zoom == 1.0 and gold_chart.y_pan_price == 0.0

    oval_items = [i for i in gold_chart.canvas.find_all() if gold_chart.canvas.type(i) == "oval"]
    assert len(oval_items) >= 3
    g_texts = [gold_chart.canvas.itemcget(item, "text") for item in gold_chart.canvas.find_all() if gold_chart.canvas.type(item) == "text"]
    assert any("ABS" in t for t in g_texts)
    assert any("BUY ZONE" in t for t in g_texts)
    assert any("SELL ZONE" in t for t in g_texts)
    assert any(t.startswith("SL ") or "SL (" in t for t in g_texts)
    assert any(t.startswith("TP ") or "TP (" in t for t in g_texts)
    assert any("BID WALL" in t or "ASK WALL" in t for t in g_texts)
    root.destroy()


def test_tabula_translates_cross_venue_paxg_basis_onto_mt5_xauusd():
    """
    When Coinbase PAXG-USD trades at a basis offset (e.g. $3749) vs Exness XAUUSD ($3795),
    Time Tabula must translate both Big Bids and Big Asks cleanly onto XAUUSD chart coordinates.
    """
    tt = TimeTabulaEngine()
    cb = OrderBook("PAXGUSDT")
    cb.set_snapshot(
        bids=[[3748.0, 5.0], [3745.0, 6.0], [3735.0, 90.0]],
        asks=[[3750.0, 5.0], [3755.0, 6.0], [3765.0, 110.0]],
    )
    # cb_mid = 3749.0, mt5 mid = 3795.0 (+46.0 offset) -> PAXG Ask @ 3765 translates to XAUUSD ~3811!
    rm = tt.build_roadmap("PAXGUSDT", "XAUUSD", mid=3795.0, atr=5.0, coinbase_book=cb)
    assert any(abs(z.target_price - 3781.0) <= 1.5 for z in rm.buy_zones)
    assert any(abs(z.target_price - 3811.0) <= 1.5 for z in rm.sell_zones)

    # Arrival verification near translated XAUUSD SELL level ($3811) as PAXG rallies $16 to test its $3765 Ask Wall!
    cb_arr = OrderBook("PAXGUSDT")
    cb_arr.set_snapshot(
        bids=[[3764.5, 8.0], [3762.0, 6.0], [3735.0, 90.0]],
        asks=[[3765.0, 110.0], [3768.0, 12.0], [3772.0, 8.0]],
    )
    rm_arr = tt.build_roadmap("PAXGUSDT", "XAUUSD", mid=3810.8, atr=5.0, coinbase_book=cb_arr)
    chosen = tt.evaluate_arrival_and_behavior(
        roadmap=rm_arr,
        top_imbalance={"top5_norm": -0.45, "composite_score": -0.35, "micro_bias_usd": -0.30, "cks_ofi_norm": -0.35},
        macro_imbalance={"normalized_imbalance": -0.30},
        delta_ratio=0.32,
        hyper_math={"absorption": "BEARISH_ABSORPTION"},
        coinbase_book=cb_arr,
    )
    assert chosen is not None
    assert chosen.side == "SELL"
    assert abs(chosen.target_price - 3811.0) <= 1.5


def test_math_vwap_expected_r_and_tabula_ev_gate():
    tt = TimeTabulaEngine()
    candles = _make_chart_with_level_reactions()
    mid = float(candles[-1]["close"])
    atr = 4.5
    rm = tt.build_roadmap("PAXGUSDT", "XAUUSD", mid=mid, atr=atr, candles=candles)

    assert rm.vwap > 0
    assert len(rm.buy_zones) >= 1 and len(rm.sell_zones) >= 1
    b0 = rm.buy_zones[0]
    expected_ev = (b0.combined_confidence * b0.planned_rr) - (1.0 - b0.combined_confidence)
    assert math.isclose(b0.expected_r, expected_ev, abs_tol=0.02)

    # Low-expectancy zone (EV < 0.15R) must not execute even on ARRIVED status
    tt_ev = TimeTabulaEngine()
    cb_low = OrderBook("PAXGUSDT")
    cb_low.set_snapshot([[3795.0, 50.0], [3790.0, 5.0]], [[3798.0, 5.0], [3810.0, 5.0]])
    rm_low = tt_ev.build_roadmap("PAXGUSDT", "XAUUSD", mid=3795.1, atr=4.0, coinbase_book=cb_low, candles=candles)
    for bz in rm_low.buy_zones:
        bz.expected_r = -0.10
    chosen_low = tt_ev.evaluate_arrival_and_behavior(
        roadmap=rm_low,
        top_imbalance={"top5_norm": +0.45, "composite_score": +0.35, "micro_bias_usd": +0.30, "cks_ofi_norm": +0.35},
        macro_imbalance={"normalized_imbalance": +0.30},
        delta_ratio=0.68,
        hyper_math={"absorption": "BULLISH_ABSORPTION"},
        coinbase_book=cb_low,
    )
    assert chosen_low is None
