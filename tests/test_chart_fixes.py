"""
Unit & regression tests covering ChartTab & CoreEngine chart pipeline fixes:
1. Cross-venue TimeTabula rebasing onto Exness MT5 mid & single active roadmap source.
2. Cross-venue scaling for Whale Walls, Liquidation zones, and Signal arrows + asset filtering.
3. Safe symbol switching while bot is running (no hardcoded 'm' / no mid-trade settings overwrite).
4. Timeframe switching resets stale markers & ignores off-viewport bar timestamps.
5. Historical view_offset preservation on new candle append + right-axis tag anti-overlap.
"""

from __future__ import annotations

import time
import tkinter as tk
from queue import Queue

import pytest

from algorithms.time_tabula import rebase_roadmap_payload
from config.settings import AppSettings
from core_engine import CoreTradingEngine
from data.order_book import OrderBook
from gui.tabs.chart_tab import ChartTab


def _make_candles(start_ts: float, count: int, base_price: float, step_s: float = 60.0):
    return [
        {
            "timestamp": start_ts + i * step_s,
            "open": base_price + (i % 4) * 0.5,
            "high": base_price + 3.0 + (i % 4) * 0.5,
            "low": base_price - 2.0 + (i % 4) * 0.5,
            "close": base_price + 0.8 + (i % 4) * 0.5,
            "volume": 120.0,
        }
        for i in range(count)
    ]


@pytest.fixture(scope="module")
def tk_root():
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    yield root
    try:
        root.update_idletasks()
        root.destroy()
    except tk.TclError:
        pass


def test_rebase_roadmap_payload_translates_sensor_to_mt5():
    rm = {
        "asset": "GOLD",
        "mid_price": 3755.0,
        "vwap": 3754.0,
        "buy_zones": [
            {"target_price": 3748.0, "zone_low": 3746.0, "zone_high": 3750.0, "planned_sl": 3740.0, "planned_tp": 3768.0}
        ],
        "sell_zones": [
            {"target_price": 3763.0, "zone_low": 3761.0, "zone_high": 3765.0, "planned_sl": 3771.0, "planned_tp": 3745.0}
        ],
        "post_entry": {"ticket": 123, "current_price": 3756.0, "suggested_sl": 3752.0},
    }
    shifted = rebase_roadmap_payload(rm, target_mid=3782.5)
    assert shifted["mid_price"] == 3782.5
    assert shifted["vwap"] == 3781.5
    assert shifted["buy_zones"][0]["target_price"] == 3775.5
    assert shifted["buy_zones"][0]["planned_sl"] == 3767.5
    assert shifted["sell_zones"][0]["target_price"] == 3790.5
    assert shifted["post_entry"]["current_price"] == 3783.5
    assert shifted["post_entry"]["suggested_sl"] == 3779.5


def test_core_engine_pushes_mt5_rebased_tabula_update():
    settings = AppSettings()
    settings.apply_preset("gold")
    q = Queue()
    engine = CoreTradingEngine(settings=settings, ui_event_queue=q)
    engine.execution.bridge.use_mock = False
    engine.execution.bridge._sync_get_symbol_price = lambda _sym: (3782.4, 3782.6)
    engine._last_mt5_trend_poll = time.time()

    now_bar = float(int(time.time() // 60) * 60)
    from algorithms.atr_calculator import Candle
    engine.strategy.atr_calc.candles.clear()
    for c in _make_candles(now_bar - 18 * 60.0, 18, 3754.0)[:-1]:
        engine.strategy.atr_calc.candles.append(
            Candle(c["timestamp"], c["open"], c["high"], c["low"], c["close"], c["volume"], closed=True)
        )
    engine.strategy.atr_calc.current_candle = Candle(now_bar, 3755.0, 3757.0, 3753.0, 3755.2, 110.0, closed=False)
    engine.strategy.atr_calc.current_atr = 3.2

    book = OrderBook("PAXGUSDT")
    book.set_snapshot(
        bids=[(3755.0 - i * 0.25, 6.0 if i == 4 else 2.0) for i in range(20)],
        asks=[(3755.4 + i * 0.25, 6.0 if i == 5 else 2.0) for i in range(20)],
    )
    engine._on_order_book_update(book)

    tab_events = []
    while not q.empty():
        ev = q.get_nowait()
        if ev["type"] == "TABULA_UPDATE":
            tab_events.append(ev["data"])

    assert tab_events
    rm = tab_events[-1]
    assert abs(rm["mid_price"] - 3782.5) < 0.3
    if rm.get("buy_zones"):
        assert rm["buy_zones"][0]["target_price"] > 3765.0


def test_chart_tab_translates_walls_liq_signals_and_filters_asset(monkeypatch, tk_root):
    monkeypatch.setattr(ChartTab, "fetch_exness_candles", lambda self: None)
    monkeypatch.setattr(ChartTab, "_poll_exness_live", lambda self: None)
    monkeypatch.setattr(ChartTab, "_maybe_scan_tabula_roadmap", lambda self, force=False: None)
    settings = AppSettings()
    settings.apply_preset("gold")
    engine = CoreTradingEngine(settings=settings)
    chart = ChartTab(tk_root, settings=settings, engine=engine)
    try:
        base_ts = 1796500000.0
        chart.candles = _make_candles(base_ts, 40, 3780.0)
        chart.live_bid = 3782.5  # +27.5 above PAXGUSDT mid 3755.0
        chart.live_ask = 3782.6

        # Unrelated BTC event must be ignored while chart displays GOLD
        chart.update_market_data({
            "symbol": "BTCUSDT",
            "mid_price": 46800.0,
            "bid_walls": [{"price": 46500.0, "notional": 500000.0}],
            "ask_walls": [{"price": 47100.0, "notional": 500000.0}],
        })
        assert chart.bid_walls == [] and chart.ask_walls == []

        # Gold sensor walls, liquidation pools, and PAXG-scaled roadmap should all shift +27.5
        chart.update_market_data({
            "symbol": "PAXGUSDT",
            "mid_price": 3755.0,
            "bid_walls": [{"price": 3750.0, "notional": 250000.0}],
            "ask_walls": [{"price": 3761.0, "notional": 240000.0}],
            "order_flow_map": {
                "liquidation_zones": [{"center_price": 3748.0, "leverage_tier": "100x", "zone_type": "LONG_SQUEEZE"}]
            },
            "time_tabula": {
                "asset": "GOLD",
                "mid_price": 3755.0,
                "atr": 4.0,
                "vwap": 3754.0,
                "buy_zones": [{"target_price": 3750.0, "zone_low": 3748.5, "zone_high": 3751.5, "planned_sl": 3742.0, "planned_tp": 3768.0, "planned_rr": 2.2, "combined_confidence": 0.72, "sources": ["CB"]}],
                "sell_zones": [{"target_price": 3762.0, "zone_low": 3760.5, "zone_high": 3763.5, "planned_sl": 3770.0, "planned_tp": 3744.0, "planned_rr": 2.2, "combined_confidence": 0.70, "sources": ["CB"]}],
                "updated_at": 100.0,
            },
        })
        assert abs(chart.bid_walls[0]["price"] - 3777.5) <= 0.05
        assert abs(chart.ask_walls[0]["price"] - 3788.5) <= 0.05
        assert abs(chart.liq_zones[0]["center_price"] - 3775.5) <= 0.05
        assert abs(chart.tabula_roadmap["mid_price"] - 3782.5) <= 0.05
        assert abs(chart.tabula_roadmap["buy_zones"][0]["target_price"] - 3777.5) <= 0.05

        # Signal arrows from PAXGUSDT should also land on Exness scale; BTC signal skipped
        chart.add_signal({"symbol": "BTCUSDT", "mt5_symbol": "BTCUSD", "signal_type": "SELL", "price": 46800.0})
        assert len(chart.signals) == 0
        chart.add_signal({"symbol": "PAXGUSDT", "mt5_symbol": "XAUUSD", "signal_type": "BUY", "price": 3755.0, "model": "TOP_CLASS_ABSORPTION_REJECTION"})
        assert len(chart.signals) == 1
        assert abs(chart.signals[-1]["price"] - 3782.5) <= 0.05
    finally:
        chart.destroy()


def test_chart_tab_symbol_switch_safety_timeframe_reset_and_pan(monkeypatch, tk_root):
    monkeypatch.setattr(ChartTab, "fetch_exness_candles", lambda self: None)
    monkeypatch.setattr(ChartTab, "_poll_exness_live", lambda self: None)
    monkeypatch.setattr(ChartTab, "_maybe_scan_tabula_roadmap", lambda self, force=False: None)
    settings = AppSettings()
    settings.apply_preset("gold")
    engine = CoreTradingEngine(settings=settings)
    engine.is_running = True
    reload_calls = []
    engine.reload_strategy = lambda *_a, **_kw: reload_calls.append(True)
    chart = ChartTab(tk_root, settings=settings, engine=engine)
    try:
        base_ts = 1796500000.0
        chart.candles = _make_candles(base_ts, 35, 3780.0)
        chart.absorption_events = [{"timestamp": base_ts + 34 * 60.0, "price": 3780.0, "side": "BUY", "pct": 95.0}]
        chart.rejection_events = [{"timestamp": base_ts + 34 * 60.0, "extreme_price": 3785.0, "price": 3782.0, "side": "SELL", "score": 0.9}]

        # Off-screen older absorption event must NOT snap onto the left edge candle
        chart.absorption_events.append({"timestamp": base_ts - 900.0, "price": 3781.0, "side": "SELL", "pct": 99.0})
        chart._render_exness_chart(force=True)
        assert not any(abs(b.get("timestamp", 0.0) - (base_ts - 900.0)) < 1.0 for b in chart._rendered_bubbles)

        # Preserve historical scroll offset when new candle bars arrive
        chart.view_offset = 6
        chart._append_forming_candle({"timestamp": base_ts + 35 * 60.0, "open": 3781.0, "high": 3783.0, "low": 3780.0, "close": 3782.0, "volume": 50.0})
        assert chart.view_offset == 7

        # Timeframe switch resets cached absorption & rejection events cleanly
        chart.set_timeframe("5m")
        assert chart.absorption_events == [] and chart.rejection_events == []

        # Switching chart symbol while engine is running must NOT hijack bot settings
        chart.set_symbol("BTCUSD")
        assert chart.symbol == "BTCUSD"
        assert settings.exchange.mt5_symbol == "XAUUSD"
        assert reload_calls == []

        # Right-axis tag anti-overlap keeps adjacent badges separated vertically
        chart.candles = _make_candles(base_ts, 30, 3780.0)
        chart._render_exness_chart(force=True)
        used = []
        y1 = chart._draw_right_axis_tag(200.0, "3782.00", "#00B074", "#000000", used_ys=used, y_min=30.0, y_max=400.0)
        y2 = chart._draw_right_axis_tag(201.0, "SL 3781.90", "#F59E0B", "#000000", used_ys=used, y_min=30.0, y_max=400.0)
        assert abs(y2 - y1) >= 15.0
        assert hasattr(chart, "show_signals_var")
    finally:
        chart.destroy()


def test_absorption_nms_and_upsert_merge_prevent_duplicates():
    from algorithms.absorption_rejection import detect_candle_absorption_and_rejection

    base_ts = 1796520000.0
    candles = _make_candles(base_ts, 30, 3780.0)
    # Create two adjacent high-volume lower-wick BUY absorption bars in the exact same zone
    for idx, vol in ((20, 420.0), (21, 310.0), (25, 290.0)):
        candles[idx] = {
            "timestamp": base_ts + idx * 60.0,
            "open": 3781.2,
            "high": 3782.0,
            "low": 3777.0,
            "close": 3781.5,
            "volume": vol,
        }
    bubbles, _ = detect_candle_absorption_and_rejection(candles, atr=3.5)
    buy_bars = [int(b["bar_idx"]) for b in bubbles if b["side"] == "BUY"]
    # Bar 20 and Bar 21 are adjacent in the same zone -> NMS suppresses Bar 21
    assert 20 in buy_bars
    assert 21 not in buy_bars
    # Bar 25 is separated by 5 bars and same zone? Let's verify bar gaps > 2 for kept adjacent bars
    assert all(abs(a - b) > 2 for i, a in enumerate(buy_bars) for b in buy_bars[i + 1:])

    # _upsert_bar_event merges V3 C3 + HyperMath on same bar without duplicating or zeroing usd
    bucket = []
    ChartTab._upsert_bar_event(bucket, {"timestamp": base_ts + 60.0, "side": "BUY", "pct": 95.0, "usd": 140000.0})
    ChartTab._upsert_bar_event(bucket, {"timestamp": base_ts + 60.0, "side": "SELL", "pct": 62.0, "usd": 0.0})
    ChartTab._upsert_bar_event(bucket, {"timestamp": base_ts + 60.0, "side": "BUY", "pct": 88.0, "usd": 0.0, "kyle_ratio": 0.28})
    assert len(bucket) == 1
    assert bucket[0]["side"] == "BUY"
    assert bucket[0]["usd"] == 140000.0
    assert bucket[0]["kyle_ratio"] == 0.28


def test_chart_zoom_preserves_detected_markers_and_avoids_label_collision(monkeypatch, tk_root):
    monkeypatch.setattr(ChartTab, "fetch_exness_candles", lambda self: None)
    monkeypatch.setattr(ChartTab, "_poll_exness_live", lambda self: None)
    monkeypatch.setattr(ChartTab, "_maybe_scan_tabula_roadmap", lambda self, force=False: None)
    settings = AppSettings()
    settings.apply_preset("gold")
    engine = CoreTradingEngine(settings=settings)
    chart = ChartTab(tk_root, settings=settings, engine=engine)
    try:
        base_ts = 1796530000.0
        candles = _make_candles(base_ts, 80, 3780.0)
        candles[72] = {
            "timestamp": base_ts + 72 * 60.0,
            "open": 3781.5,
            "high": 3782.0,
            "low": 3774.0,
            "close": 3781.8,
            "volume": 480.0,
        }
        chart.candles = candles
        chart.visible_bars = 60
        chart._render_exness_chart(force=True)
        ts_wide = {round(float(b["timestamp"]), 1) for b in chart._rendered_bubbles if b["timestamp"] >= base_ts + 60 * 60.0}

        chart.visible_bars = 20
        chart._render_exness_chart(force=True)
        ts_zoom = {round(float(b["timestamp"]), 1) for b in chart._rendered_bubbles if b["timestamp"] >= base_ts + 60 * 60.0}
        assert round(base_ts + 72 * 60.0, 1) in ts_wide
        assert ts_wide == ts_zoom

        placed = []
        y_a = chart._pick_clear_marker_y(400.0, 200.0, placed, 30.0, 420.0)
        y_b = chart._pick_clear_marker_y(402.0, 203.0, placed, 30.0, 420.0)
        assert abs(y_b - y_a) >= 16.0
    finally:
        chart.destroy()


def test_chart_right_whitespace_and_free_left_center_pan(monkeypatch, tk_root):
    monkeypatch.setattr(ChartTab, "fetch_exness_candles", lambda self: None)
    monkeypatch.setattr(ChartTab, "_poll_exness_live", lambda self: None)
    monkeypatch.setattr(ChartTab, "_maybe_scan_tabula_roadmap", lambda self, force=False: None)
    settings = AppSettings()
    settings.apply_preset("gold")
    engine = CoreTradingEngine(settings=settings)
    chart = ChartTab(tk_root, settings=settings, engine=engine)
    try:
        chart.candles = _make_candles(1796540000.0, 90, 3760.0)
        chart.canvas_w = 960.0
        chart.canvas_h = 560.0
        chart._render_exness_chart(force=True)

        chart_right = chart.canvas_w - chart.margin_right
        # Default 24% open right margin prevents market from sticking against the right axis
        assert chart.right_pad_ratio == pytest.approx(0.24, abs=1e-3)
        assert (chart_right - chart._render_x_latest) > 150.0
        default_x = chart._render_x_latest

        # Dragging LEFT (negative dx) slides live market smoothly toward center/left side
        class _Evt:
            def __init__(self, x, y):
                self.x = x
                self.y = y

        chart._on_drag_start(_Evt(500.0, 250.0))
        chart._on_drag_motion(_Evt(260.0, 250.0))
        chart._on_drag_end(_Evt(260.0, 250.0))
        assert chart.view_offset == 0
        assert chart.right_pad_ratio > 0.35
        assert chart._render_x_latest < default_x - 100.0

        # Dragging RIGHT past live edge transitions seamlessly into historical scroll (view_offset > 0)
        chart._on_drag_start(_Evt(200.0, 250.0))
        chart._on_drag_motion(_Evt(720.0, 250.0))
        chart._on_drag_end(_Evt(720.0, 250.0))
        assert chart.view_offset > 0 and chart.right_pad_ratio == 0.0

        # 1-click Mid toggle & Reset Fit
        chart.toggle_center_market()
        assert chart.view_offset == 0 and chart.right_pad_ratio == pytest.approx(0.48, abs=1e-3)
        chart.reset_zoom()
        assert chart.view_offset == 0 and chart.right_pad_ratio == pytest.approx(0.24, abs=1e-3)
    finally:
        chart.destroy()
