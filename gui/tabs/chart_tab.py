"""
Exness MT5 Real-Time Professional Candlestick Chart Engine.
Directly ingests and visualizes live Exness broker quotes (BTCUSDm / XAUUSDm),
featuring:
1. Direct Exness MT5 candle data integration via copy_rates_from_pos.
2. 3 Selectable Timeframes: 1M (1 Minute), 5M (5 Minutes), 1H (1 Hour).
3. Authentic Exness / MetaTrader 5 Right-Aligned Candlestick Layout:
   - Newest candle anchored on the right with breathing room.
   - Proportional high/low wicks with crisp emerald green (#00B074) and crimson red (#F6465D) bodies.
   - Live dual Bid & Ask price lines with exact Exness broker spread.
4. Institutional Whale Wall Support/Resistance and Liquidation Squeeze Overlays.
5. Interactive TradingView-style crosshair with OHLC HUD readout.
"""

from __future__ import annotations
import dataclasses
import json
import logging
import math
import threading
import time
import tkinter as tk
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Any, Optional, Tuple
import customtkinter as ctk

from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.order_flow_mapper import OrderFlowMapper
from algorithms.trend_analyzer import TrendAnalyzer
from algorithms.time_tabula import (
    TimeTabulaEngine,
    _asset_family,
    compute_cross_venue_offset,
    rebase_roadmap_payload,
)
from algorithms.day_trader_data import MultiSourceCandleProvider
from algorithms.absorption_rejection import detect_candle_absorption_and_rejection
from algorithms.ai_advisor import MultiAIAdvisor, PROVIDER_SPECS, resolve_profile_api_key
from config.settings import AIProviderProfile
import gui.theme as theme

logger = logging.getLogger("VetegaBot.ChartTab")


class ChartTab(ctk.CTkFrame):
    """
    Exness MT5 Professional Live Candlestick Terminal.
    """

    TIMEFRAMES = ["1m", "5m", "1h"]

    def __init__(self, parent, settings: AppSettings, engine=None, on_symbol_changed: Optional[Callable[[AppSettings], None]] = None, on_toggle_expand: Optional[Callable[[Optional[bool]], bool]] = None, on_ai_changed: Optional[Callable[[AppSettings], None]] = None, **kwargs):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.settings = settings
        self.engine = engine
        self.on_symbol_changed = on_symbol_changed
        self.on_toggle_expand = on_toggle_expand
        self.on_ai_changed = on_ai_changed
        self._is_expanded: bool = False

        # Active state
        self.active_timeframe: str = "1m"  # Default 1M as requested by user
        self.symbol: str = self.settings.exchange.mt5_symbol or "BTCUSD"
        self.candles: List[Dict[str, Any]] = []
        self.has_mt5_rates: bool = False
        self._has_mt5_tick: bool = False
        self._is_fetching_fallback: bool = False
        self._last_fallback_sync: float = 0.0

        # Live Exness Ticks & Spread
        self.live_bid: float = 0.0
        self.live_ask: float = 0.0
        self.live_spread: float = 0.0

        # Institutional Overlays
        self.bid_walls: List[Dict[str, Any]] = []
        self.ask_walls: List[Dict[str, Any]] = []
        self.liq_zones: List[Dict[str, Any]] = []
        self.signals: List[Dict[str, Any]] = []
        self.absorption_events: List[Dict[str, Any]] = []
        self.rejection_events: List[Dict[str, Any]] = []
        self._latest_hyper_math: Dict[str, Any] = {}
        self._latest_v3_status: Dict[str, Any] = {}
        self._rendered_bubbles: List[Dict[str, Any]] = []
        self._rendered_rejections: List[Dict[str, Any]] = []
        self.tabula_roadmap: Dict[str, Any] = {}
        self._tabula_by_asset: Dict[str, Dict[str, Any]] = {}
        self._last_tabula_scan: Dict[str, float] = {}
        self._is_scanning_tabula: bool = False
        self._local_tabula: Optional[TimeTabulaEngine] = None
        self.ai_advisor: MultiAIAdvisor = (
            getattr(engine, "ai_advisor", None) if engine and getattr(engine, "ai_advisor", None) is not None
            else MultiAIAdvisor(settings=self.settings)
        )
        self._ai_by_asset: Dict[str, Dict[str, Any]] = {}
        self._is_analyzing_ai: bool = False
        self._ai_started_ts: float = 0.0
        self._last_ai_auto_ts: float = 0.0
        self._pending_ai_result: Optional[Tuple[str, Dict[str, Any]]] = None

        # Viewport Dimensions & Coordinate Scaling
        self.canvas_w: float = 960.0
        self.canvas_h: float = 560.0
        self.margin_right: float = 84.0
        self.margin_left: float = 10.0
        self.margin_top: float = 16.0
        self.chart_h: float = 510.0
        self.min_p: float = 0.0
        self.max_p: float = 1.0
        self.scale_y: float = 1.0
        self._locked_min_p: Optional[float] = None
        self._locked_max_p: Optional[float] = None
        self._locked_base_span: float = 0.0

        # Toggles
        self.show_walls_var = tk.BooleanVar(value=True)
        self.show_abs_var = tk.BooleanVar(value=True)
        self.show_liq_var = tk.BooleanVar(value=True)
        self.show_signals_var = tk.BooleanVar(value=True)
        self.show_tabula_var = tk.BooleanVar(value=True)
        self.show_ai_var = tk.BooleanVar(value=True)

        # UI references
        self.tf_buttons: Dict[str, ctk.CTkButton] = {}
        self.asset_buttons: Dict[str, ctk.CTkButton] = {}
        self._last_rate_poll: float = 0.0

        # Interactive Zoom & Pan Viewport State
        self.MIN_VISIBLE_BARS: int = 14
        self.MAX_VISIBLE_BARS: int = 220
        self.DEFAULT_RIGHT_PAD_RATIO: float = 0.24
        self.visible_bars: int = 60
        self.view_offset: int = 0
        self.right_pad_ratio: float = self.DEFAULT_RIGHT_PAD_RATIO
        self.y_zoom: float = 1.0
        self.y_pan_price: float = 0.0
        self._drag_mode: Optional[str] = None
        self._drag_start_x: Optional[float] = None
        self._drag_start_y: Optional[float] = None
        self._drag_start_offset: int = 0
        self._drag_start_pad_ratio: float = self.DEFAULT_RIGHT_PAD_RATIO
        self._drag_start_y_zoom: float = 1.0
        self._drag_start_y_pan: float = 0.0
        self._drag_start_vis_bars: int = 60
        self._crosshair_xy: Optional[Tuple[float, float]] = None
        self._render_bar_step: float = 13.0
        self._render_x_latest: float = 850.0
        self._render_display_candles: List[Dict[str, Any]] = []
        self._last_render_sig: Any = None
        self._pending_tabula_result: Optional[Tuple[Dict[str, Any], str]] = None
        self._pending_fallback_rates: Optional[List[Dict[str, Any]]] = None

        self._build_ui()

        # Initial fetch directly from Exness MT5
        self.fetch_exness_candles()

        # Recurring background poll for live Exness ticks and auto candle advances
        self._poll_exness_live()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # -------------------------------------------------------------
        # Row 0: Slim Unified Top Controls (Guaranteed No-Overflow)
        # -------------------------------------------------------------
        top_bar = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=6, border_width=1, border_color=theme.BORDER_COLOR)
        top_bar.grid(row=0, column=0, padx=4, pady=(2, 1), sticky="ew")

        # Row 0A: Asset Switch, Symbol, Bid/Ask | Timeframes, Zoom, Refresh, Expand
        row_a = ctk.CTkFrame(top_bar, fg_color="transparent")
        row_a.pack(fill="x", padx=6, pady=(2, 1))

        # Pack right_actions FIRST so Refresh/AI/Mid/Big buttons NEVER disappear on narrow windows (1366x768)
        right_actions = ctk.CTkFrame(row_a, fg_color="transparent")
        right_actions.pack(side="right")

        left_info = ctk.CTkFrame(row_a, fg_color="transparent")
        left_info.pack(side="left", fill="x", expand=True)

        asset_frame = ctk.CTkFrame(left_info, fg_color=theme.BG_INPUT, corner_radius=5)
        asset_frame.pack(side="left", padx=(0, 5))

        is_gold_initial = "XAU" in self.symbol.upper() or "GOLD" in self.symbol.upper()

        self.btn_asset_btc = ctk.CTkButton(
            asset_frame,
            text="₿ BTC",
            width=46,
            height=24,
            corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color=theme.ACCENT_CYAN if not is_gold_initial else "transparent",
            text_color="#000000" if not is_gold_initial else theme.TEXT_SECONDARY,
            hover_color=theme.ACCENT_CYAN_HOVER,
            command=lambda: self.set_symbol("BTCUSD"),
        )
        self.btn_asset_btc.pack(side="left", padx=2, pady=2)
        self.asset_buttons["BTC"] = self.btn_asset_btc

        self.btn_asset_gold = ctk.CTkButton(
            asset_frame,
            text="👑 GOLD",
            width=54,
            height=24,
            corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color="#F59E0B" if is_gold_initial else "transparent",
            text_color="#000000" if is_gold_initial else theme.TEXT_SECONDARY,
            hover_color="#D97706",
            command=lambda: self.set_symbol("XAUUSD"),
        )
        self.btn_asset_gold.pack(side="left", padx=2, pady=2)
        self.asset_buttons["GOLD"] = self.btn_asset_gold

        self.lbl_broker_badge = ctk.CTkLabel(
            left_info,
            text="EXNESS",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color="#F59E0B",
            text_color="#000000",
            corner_radius=4,
            width=50,
            height=20,
        )
        self.lbl_broker_badge.pack(side="left", padx=(0, 5))

        self.lbl_symbol_name = ctk.CTkLabel(
            left_info,
            text=self.symbol,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color="#F59E0B" if is_gold_initial else theme.ACCENT_CYAN,
        )
        self.lbl_symbol_name.pack(side="left", padx=(0, 6))

        self.lbl_bid_ask = ctk.CTkLabel(
            left_info,
            text="BID: ---.-- | ASK: ---.--",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_bid_ask.pack(side="left", padx=(0, 4))

        self.lbl_spread = ctk.CTkLabel(
            left_info,
            text="",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=10),
            text_color=theme.TEXT_MUTED,
        )
        self.lbl_spread.pack(side="left")

        tf_frame = ctk.CTkFrame(right_actions, fg_color=theme.BG_INPUT, corner_radius=5)
        tf_frame.pack(side="left", padx=(0, 5))

        for tf in ["1m", "5m", "1h"]:
            label = tf.upper()
            btn = ctk.CTkButton(
                tf_frame,
                text=label,
                width=34,
                height=24,
                corner_radius=4,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
                fg_color=theme.ACCENT_CYAN if tf == self.active_timeframe else "transparent",
                text_color="#000000" if tf == self.active_timeframe else theme.TEXT_SECONDARY,
                hover_color=theme.ACCENT_CYAN_HOVER,
                command=lambda t=tf: self.set_timeframe(t),
            )
            btn.pack(side="left", padx=1, pady=2)
            self.tf_buttons[tf] = btn

        zoom_frame = ctk.CTkFrame(right_actions, fg_color=theme.BG_INPUT, corner_radius=5)
        zoom_frame.pack(side="left", padx=(0, 5))

        ctk.CTkButton(
            zoom_frame, text="＋", width=24, height=24, corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color="transparent", hover_color=theme.HOVER_COLOR, text_color=theme.ACCENT_CYAN,
            command=self.zoom_in,
        ).pack(side="left", padx=1, pady=2)

        ctk.CTkButton(
            zoom_frame, text="－", width=24, height=24, corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color="transparent", hover_color=theme.HOVER_COLOR, text_color=theme.ACCENT_CYAN,
            command=self.zoom_out,
        ).pack(side="left", padx=1, pady=2)

        ctk.CTkButton(
            zoom_frame, text="Fit", width=28, height=24, corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color="transparent", hover_color=theme.HOVER_COLOR, text_color=theme.TEXT_PRIMARY,
            command=self.reset_zoom,
        ).pack(side="left", padx=1, pady=2)

        self.btn_center_view = ctk.CTkButton(
            zoom_frame, text="◧ Mid", width=44, height=24, corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color="transparent", hover_color=theme.HOVER_COLOR, text_color=theme.ACCENT_AMBER,
            command=self.toggle_center_market,
        )
        self.btn_center_view.pack(side="left", padx=1, pady=2)

        self.lbl_zoom = ctk.CTkLabel(
            zoom_frame, text=f"{self.visible_bars}B", width=40,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=10, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        )
        self.lbl_zoom.pack(side="left", padx=(1, 2))

        ai_names = [p.name for p in self.settings.ai.profiles if p.enabled] or ["Muse AI (muse.ai)"]
        active_ai_name = self.settings.ai.get_active_profile().name
        ai_frame = ctk.CTkFrame(right_actions, fg_color=theme.BG_INPUT, corner_radius=5)
        ai_frame.pack(side="left", padx=(0, 5))

        self.combo_ai_provider = ctk.CTkOptionMenu(
            ai_frame,
            values=ai_names,
            width=112,
            height=24,
            corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color=theme.BG_CARD,
            button_color="#7C3AED",
            button_hover_color="#6D28D9",
            text_color="#E9D5FF",
            command=self._on_ai_profile_selected,
        )
        self.combo_ai_provider.set(active_ai_name if active_ai_name in ai_names else ai_names[0])
        self.combo_ai_provider.pack(side="left", padx=(2, 2), pady=2)

        self.btn_ai_analyze = ctk.CTkButton(
            ai_frame,
            text="🤖 AI",
            width=46,
            height=24,
            corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color="#7C3AED",
            hover_color="#6D28D9",
            text_color="#FFFFFF",
            command=self.trigger_ai_analysis,
        )
        self.btn_ai_analyze.pack(side="left", padx=(0, 2), pady=2)

        self.btn_ai_key = ctk.CTkButton(
            ai_frame,
            text="🔑 Key",
            width=46,
            height=24,
            corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            fg_color=theme.BG_CARD,
            hover_color=theme.HOVER_COLOR,
            border_width=1,
            border_color="#C084FC",
            text_color="#E9D5FF",
            command=self._open_ai_key_dialog,
        )
        self.btn_ai_key.pack(side="left", padx=(0, 2), pady=2)

        self.btn_refresh = ctk.CTkButton(
            right_actions,
            text="⟳ Refresh",
            width=62,
            height=24,
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=theme.BG_CARD,
            hover_color=theme.HOVER_COLOR,
            border_width=1,
            border_color=theme.ACCENT_CYAN,
            text_color=theme.ACCENT_CYAN,
            command=self.manual_refresh,
        )
        self.btn_refresh.pack(side="left", padx=(0, 4))

        self.btn_expand = ctk.CTkButton(
            right_actions,
            text="⛶ Big",
            width=44,
            height=24,
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=theme.BG_CARD,
            hover_color=theme.HOVER_COLOR,
            border_width=1,
            border_color=theme.BORDER_HIGHLIGHT,
            text_color=theme.TEXT_PRIMARY,
            command=self._on_toggle_expand_clicked,
        )
        self.btn_expand.pack(side="left")

        # Row 0B: Compact Overlay Checkboxes + Live Math Roadmap Strip + OHLC
        row_b = ctk.CTkFrame(top_bar, fg_color="transparent")
        row_b.pack(fill="x", padx=6, pady=(0, 2))

        ov_frame = ctk.CTkFrame(row_b, fg_color="transparent")
        ov_frame.pack(side="left")

        for lbl_txt, var_obj, fg_c in (
            ("Walls", self.show_walls_var, theme.ACCENT_CYAN),
            ("Abs", self.show_abs_var, theme.ACCENT_GREEN),
            ("Liq", self.show_liq_var, theme.ACCENT_AMBER),
            ("Tabula", self.show_tabula_var, theme.ACCENT_PURPLE),
            ("Signals", self.show_signals_var, "#34D399"),
            ("AI", self.show_ai_var, "#C084FC"),
        ):
            ctk.CTkCheckBox(
                ov_frame,
                text=lbl_txt,
                variable=var_obj,
                font=ctk.CTkFont(size=10, weight="bold"),
                text_color=theme.TEXT_PRIMARY,
                fg_color=fg_c,
                checkbox_width=16,
                checkbox_height=16,
                command=self._render_exness_chart,
                height=18,
            ).pack(side="left", padx=(0, 8))

        self.lbl_v3_hud = ctk.CTkLabel(
            row_b,
            text="[C1:0/3] [C2:0.0] [C3:0%] [CVD:+0]",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=10, weight="bold"),
            text_color=theme.TEXT_MUTED,
        )
        self.lbl_v3_hud.pack(side="right", padx=(6, 0))

        self.lbl_math_strip = ctk.CTkLabel(
            row_b,
            text="Math Roadmap: Scanning BUY ZONE, SELL ZONE & SL...",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=10, weight="bold"),
            text_color=theme.ACCENT_CYAN,
            anchor="w",
        )
        self.lbl_math_strip.pack(side="left", fill="x", expand=True, padx=(8, 4))

        # -------------------------------------------------------------
        # Row 1: Full-Space Real-Time Candlestick Canvas
        # -------------------------------------------------------------
        chart_container = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=6, border_width=1, border_color=theme.BORDER_COLOR)
        chart_container.grid(row=1, column=0, padx=4, pady=(0, 2), sticky="nsew")

        # Compact single-line OHLC Hover Readout inside canvas header (16px)
        sub_hdr = ctk.CTkFrame(chart_container, fg_color="transparent", height=16)
        sub_hdr.pack(fill="x", padx=6, pady=(1, 0))
        sub_hdr.pack_propagate(False)
        # Pack lbl_ai_status FIRST so long hover OHLC never hides live AI status
        self.lbl_ai_status = ctk.CTkLabel(
            sub_hdr,
            text="🤖 AI Ready (Gemini)",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=10, weight="bold"),
            text_color="#C084FC",
        )
        self.lbl_ai_status.pack(side="right", padx=(8, 0))

        self.lbl_snap_ohlc = ctk.CTkLabel(
            sub_hdr,
            text="Drag: Slide (Mid/History) | Wheel: Zoom | DblClick: Fit",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=10),
            text_color=theme.TEXT_SECONDARY,
        )
        self.lbl_snap_ohlc.pack(side="left")

        # Native C-Speed Canvas (maximum space)
        self.canvas = tk.Canvas(
            chart_container,
            bg=theme.BG_DARK,
            highlightthickness=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill="both", expand=True, padx=2, pady=2)

        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<Motion>", self._on_mouse_move)
        self.canvas.bind("<Leave>", self._on_mouse_leave)
        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self.canvas.bind("<Shift-MouseWheel>", self._on_shift_mouse_wheel)
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.canvas.bind("<Double-Button-1>", lambda _e: self.reset_zoom())

    def _clear_timeframe_markers(self, clear_all_overlays: bool = False) -> None:
        """Reset cached per-bar event overlays across timeframe switches or symbol changes."""
        self.absorption_events = []
        self.rejection_events = []
        self._rendered_bubbles = []
        self._rendered_rejections = []
        if clear_all_overlays:
            self.bid_walls = []
            self.ask_walls = []
            self.liq_zones = []
            self.signals = []
            self._latest_hyper_math = {}

    def set_symbol(self, sym: str) -> None:
        """Switch active charting asset between BTCUSD and XAUUSD cleanly."""
        is_gold = "XAU" in sym.upper() or "GOLD" in sym.upper() or "PAXG" in sym.upper()
        base_sym = "XAUUSD" if is_gold else "BTCUSD"
        resolved_sym = base_sym
        if self.engine and hasattr(self.engine, "execution") and getattr(self.engine.execution, "bridge", None):
            try:
                resolved_sym = self.engine.execution.bridge.resolve_symbol(base_sym)
            except Exception:
                resolved_sym = base_sym

        self.symbol = resolved_sym

        if is_gold:
            self.lbl_symbol_name.configure(text=self.symbol, text_color="#F59E0B")
            if "BTC" in self.asset_buttons:
                self.asset_buttons["BTC"].configure(fg_color="transparent", text_color=theme.TEXT_SECONDARY)
            if "GOLD" in self.asset_buttons:
                self.asset_buttons["GOLD"].configure(fg_color="#F59E0B", text_color="#000000")
        else:
            self.lbl_symbol_name.configure(text=self.symbol, text_color=theme.ACCENT_CYAN)
            if "BTC" in self.asset_buttons:
                self.asset_buttons["BTC"].configure(fg_color=theme.ACCENT_CYAN, text_color="#000000")
            if "GOLD" in self.asset_buttons:
                self.asset_buttons["GOLD"].configure(fg_color="transparent", text_color=theme.TEXT_SECONDARY)

        # Only mutate active trading settings when engine is stopped so inspecting a chart never disturbs live trades
        if not (self.engine and getattr(self.engine, "is_running", False)):
            self.settings.apply_preset("gold" if is_gold else "btc")
            self.settings.exchange.mt5_symbol = resolved_sym
            self.settings.save_to_file()
            if self.engine:
                self.engine.reload_strategy(self.settings)
            if self.on_symbol_changed:
                self.on_symbol_changed(self.settings)

        # Clear candles and overlays, then immediately fetch new asset candles & roadmap
        self.candles = []
        self.has_mt5_rates = False
        self._has_mt5_tick = False
        self._clear_timeframe_markers(clear_all_overlays=True)
        self.view_offset = 0
        self.right_pad_ratio = self.DEFAULT_RIGHT_PAD_RATIO
        self._last_ai_auto_ts = 0.0
        self.y_pan_price = 0.0
        self._reset_price_lock()
        self._last_render_sig = None
        self.live_bid = 0.0
        self.live_ask = 0.0
        self.live_spread = 0.0
        self._last_rate_poll = 0.0
        self._last_fallback_sync = 0.0
        self.lbl_bid_ask.configure(text="BID: ---.--  |  ASK: ---.--")
        self.lbl_spread.configure(text="")
        self.fetch_exness_candles()
        self._maybe_scan_tabula_roadmap(force=True)

    def _on_toggle_expand_clicked(self) -> None:
        if self.on_toggle_expand:
            self._is_expanded = bool(self.on_toggle_expand(None))
            if hasattr(self, "btn_expand"):
                self.btn_expand.configure(
                    text="⛶ Exit Big" if self._is_expanded else "⛶ Big",
                    border_color=theme.ACCENT_CYAN if self._is_expanded else theme.BORDER_HIGHLIGHT,
                    text_color=theme.ACCENT_CYAN if self._is_expanded else theme.TEXT_PRIMARY,
                )
            self._reset_price_lock()

    def _reset_price_lock(self) -> None:
        self._locked_min_p = None
        self._locked_max_p = None
        self._locked_base_span = 0.0

    def set_timeframe(self, tf: str) -> None:
        """Switch active timeframe between 1m, 5m, 1h and immediately load fresh candles."""
        if tf not in self.TIMEFRAMES:
            return
        self.active_timeframe = tf
        self.view_offset = 0
        self.right_pad_ratio = self.DEFAULT_RIGHT_PAD_RATIO
        self._last_ai_auto_ts = 0.0
        self.y_pan_price = 0.0
        self._reset_price_lock()
        self._last_render_sig = None

        # Update button visual states
        for key, btn in self.tf_buttons.items():
            if key == tf:
                btn.configure(fg_color=theme.ACCENT_CYAN, text_color="#000000")
            else:
                btn.configure(fg_color="transparent", text_color=theme.TEXT_SECONDARY)

        self.candles = []
        self.has_mt5_rates = False
        self._clear_timeframe_markers(clear_all_overlays=False)
        self._last_fallback_sync = 0.0
        self._last_rate_poll = 0.0
        self.fetch_exness_candles()
        self._maybe_scan_tabula_roadmap(force=True)

    # -------------------------------------------------------------
    # Interactive Zoom & Pan Controls
    # -------------------------------------------------------------
    def zoom_in(self) -> None:
        step = max(3, int(self.visible_bars * 0.18))
        self.visible_bars = max(self.MIN_VISIBLE_BARS, self.visible_bars - step)
        self._reset_price_lock()
        self._render_exness_chart(force=True)

    def zoom_out(self) -> None:
        step = max(3, int(self.visible_bars * 0.20))
        max_b = max(60, min(self.MAX_VISIBLE_BARS, len(self.candles) or self.MAX_VISIBLE_BARS))
        self.visible_bars = min(max_b, self.visible_bars + step)
        self._clamp_view_offset()
        self._reset_price_lock()
        self._render_exness_chart(force=True)

    def reset_zoom(self) -> None:
        self.visible_bars = 60
        self.view_offset = 0
        self.right_pad_ratio = self.DEFAULT_RIGHT_PAD_RATIO
        self.y_zoom = 1.0
        self.y_pan_price = 0.0
        self._reset_price_lock()
        self._render_exness_chart(force=True)

    def toggle_center_market(self) -> None:
        """Toggle live market position between balanced right-margin (24%) and centered/left-shifted (48%)."""
        self.view_offset = 0
        self.right_pad_ratio = 0.48 if self.right_pad_ratio < 0.38 else self.DEFAULT_RIGHT_PAD_RATIO
        self.y_pan_price = 0.0
        self._reset_price_lock()
        self._render_exness_chart(force=True)

    def _clamp_view_offset(self) -> None:
        max_off = max(0, len(self.candles) - 10)
        self.view_offset = max(0, min(self.view_offset, max_off))
        self.right_pad_ratio = max(0.0, min(0.72, float(self.right_pad_ratio)))
        if self.view_offset > 0:
            self.right_pad_ratio = 0.0

    def _on_mouse_wheel(self, event) -> None:
        if not self.candles:
            return
        delta = getattr(event, "delta", 0)
        if delta > 0:
            self.zoom_in()
        elif delta < 0:
            self.zoom_out()

    def _on_shift_mouse_wheel(self, event) -> None:
        if not self.candles:
            return
        delta = getattr(event, "delta", 0)
        if delta > 0:
            self.y_zoom = min(4.5, self.y_zoom * 1.12)
        elif delta < 0:
            self.y_zoom = max(0.35, self.y_zoom / 1.12)
        self._reset_price_lock()
        self._render_exness_chart(force=True)

    def _on_drag_start(self, event) -> None:
        x = float(event.x)
        y = float(event.y)
        self._drag_start_x = x
        self._drag_start_y = y
        self._drag_start_offset = self.view_offset
        self._drag_start_pad_ratio = self.right_pad_ratio
        self._drag_start_y_zoom = self.y_zoom
        self._drag_start_y_pan = self.y_pan_price
        self._drag_start_vis_bars = self.visible_bars

        chart_right = self.canvas_w - self.margin_right
        time_axis_y = self.margin_top + self.chart_h
        if x >= chart_right:
            self._drag_mode = "y_scale"
        elif y >= time_axis_y:
            self._drag_mode = "x_scale"
        else:
            self._drag_mode = "pan"

    def _on_drag_motion(self, event) -> None:
        if self._drag_start_x is None or self._drag_start_y is None or not self.candles:
            return
        x = float(event.x)
        y = float(event.y)
        dx = x - self._drag_start_x
        dy = y - self._drag_start_y

        if self._drag_mode == "y_scale":
            # TradingView Right Price Axis drag: drag UP -> taller/zoomed in; drag DOWN -> shorter/zoomed out
            scale_factor = math.exp(-dy / 160.0)
            self.y_zoom = max(0.35, min(4.5, self._drag_start_y_zoom * scale_factor))
            self._reset_price_lock()
            self._render_exness_chart(force=True)
            return

        if self._drag_mode == "x_scale":
            # TradingView Bottom Time Axis drag: drag RIGHT -> wider/fewer candles; drag LEFT -> narrower/more candles
            scale_factor = math.exp(-dx / 200.0)
            max_b = max(60, min(self.MAX_VISIBLE_BARS, len(self.candles) or self.MAX_VISIBLE_BARS))
            self.visible_bars = max(self.MIN_VISIBLE_BARS, min(max_b, int(round(self._drag_start_vis_bars * scale_factor))))
            self._clamp_view_offset()
            self._reset_price_lock()
            self._render_exness_chart(force=True)
            return

        # Main chart pan: continuous horizontal movement (History <-> Right Edge <-> Center <-> Left) + vertical price pan
        bar_step = max(4.0, self._render_bar_step)
        vis = max(self.MIN_VISIBLE_BARS, min(len(self.candles), self.visible_bars))
        start_net = float(self._drag_start_offset) - (float(self._drag_start_pad_ratio) * float(vis))
        new_net = start_net + (dx / bar_step)
        max_off = float(max(0, len(self.candles) - 10))
        new_net = max(-(0.72 * float(vis)), min(max_off, new_net))
        if new_net >= 0.0:
            self.view_offset = int(round(new_net))
            self.right_pad_ratio = 0.0
        else:
            self.view_offset = 0
            self.right_pad_ratio = max(0.0, min(0.72, (-new_net) / float(max(1, vis))))
        self._clamp_view_offset()

        # Vertical drag pans price range cleanly (TradingView style when dragging vertically)
        if abs(dy) >= 2.0 and self.scale_y > 0:
            self.y_pan_price = self._drag_start_y_pan + (dy / max(0.0001, self.scale_y))
        self._reset_price_lock()
        self._render_exness_chart(force=True)

    def _on_drag_end(self, _event) -> None:
        self._drag_mode = None
        self._drag_start_x = None
        self._drag_start_y = None

    def manual_refresh(self) -> None:
        """Clear cache, force-fetch fresh candles, and trigger immediate fresh AI & Tabula scan."""
        self.candles = []
        self.has_mt5_rates = False
        self._clear_timeframe_markers(clear_all_overlays=False)
        self._last_fallback_sync = 0.0
        self._last_rate_poll = 0.0
        self._last_ai_auto_ts = 0.0
        self._is_analyzing_ai = False
        self._pending_ai_result = None
        if hasattr(self, "btn_ai_analyze"):
            self.btn_ai_analyze.configure(text="🤖 AI", state="normal")
        self._reset_price_lock()
        self._last_render_sig = None
        self.fetch_exness_candles()
        self._maybe_scan_tabula_roadmap(force=True)
        if self.settings.ai.enabled and self.candles:
            self.trigger_ai_analysis()

    def fetch_exness_candles(self) -> None:
        """Fetch candles directly from Exness MetaTrader 5 or Binance fallback."""
        target_sym = self.symbol
        self.lbl_symbol_name.configure(text=self.symbol)
        if "XAU" in target_sym.upper() or "GOLD" in target_sym.upper():
            self.lbl_symbol_name.configure(text_color="#F59E0B")
        else:
            self.lbl_symbol_name.configure(text_color=theme.ACCENT_CYAN)

        rates = []
        # 1. Try querying Exness MT5 directly via engine
        if self.engine:
            rates = self.engine.get_exness_rates(symbol=target_sym, timeframe=self.active_timeframe, count=240)
        else:
            try:
                from execution.mt5_bridge import MT5ExecutionBridge
                bridge = MT5ExecutionBridge(self.settings.mt5)
                rates = bridge._sync_get_rates(symbol=target_sym, timeframe=self.active_timeframe, count=240)
            except Exception:
                pass

        tf_secs = {"1m": 60, "5m": 300, "1h": 3600}.get(self.active_timeframe, 60)
        live_data = self.engine.get_exness_live_tick(target_sym) if self.engine else {}
        broker_now = live_data.get("time", 0.0) if live_data else 0.0
        now_ts = broker_now if broker_now > 0 else time.time()

        # Check if MT5 rates are truly fresh (within 3 bars of current time)
        if rates and abs(now_ts - rates[-1]["timestamp"]) <= (tf_secs * 3):
            self.has_mt5_rates = True
            self.candles = rates
            self._maybe_scan_tabula_roadmap()
            self._render_exness_chart()
            return

        # MT5 rates are offline or stale — fetch fresh real-time candles from Binance REST API immediately
        self.has_mt5_rates = False
        self._fetch_fallback_candles()

        # If current cached candles exist, render immediately
        if self.candles:
            self._render_exness_chart()

    def _fetch_fallback_candles(self) -> None:
        """Fetch historical klines from Binance public API when MT5 is offline or stale."""
        if self._is_fetching_fallback:
            return
        self._is_fetching_fallback = True

        target_crypto = "PAXGUSDT" if ("XAU" in self.symbol.upper() or "GOLD" in self.symbol.upper()) else "BTCUSDT"
        tf = self.active_timeframe

        def _worker():
            try:
                is_spot = "PAXG" in target_crypto.upper()
                endpoints = [
                    f"https://api.binance.com/api/v3/klines?symbol={target_crypto}&interval={tf}&limit=240",
                    f"https://data-api.binance.vision/api/v3/klines?symbol={target_crypto}&interval={tf}&limit=240",
                ] if is_spot else [
                    f"https://fapi.binance.com/fapi/v1/klines?symbol={target_crypto}&interval={tf}&limit=240",
                ]

                rates = []
                for url in endpoints:
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": "VetegaBot/1.0"})
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            raw_data = json.loads(resp.read().decode())
                            for k in raw_data:
                                rates.append({
                                    "timestamp": float(k[0]) / 1000.0,
                                    "open": float(k[1]),
                                    "high": float(k[2]),
                                    "low": float(k[3]),
                                    "close": float(k[4]),
                                    "volume": float(k[5]),
                                })
                            if rates:
                                break
                    except Exception:
                        continue

                if rates:
                    self._pending_fallback_rates = rates
            except Exception as e:
                logger.debug(f"Fallback klines fetch note: {e}")
            finally:
                self._is_fetching_fallback = False

        try:
            self.after(250, self._flush_pending_results)
        except Exception:
            pass
        threading.Thread(target=_worker, daemon=True).start()

    def _flush_pending_results(self) -> None:
        rates = self._pending_fallback_rates
        if rates is not None:
            self._pending_fallback_rates = None
            self._apply_fallback_candles(rates)
        tab_res = self._pending_tabula_result
        if tab_res is not None:
            self._pending_tabula_result = None
            self._apply_scanned_tabula(*tab_res)
        ai_res = self._pending_ai_result
        if ai_res is not None:
            self._pending_ai_result = None
            self._apply_ai_analysis(*ai_res)

    def refresh_ai_profiles(self, settings: Optional[AppSettings] = None) -> None:
        """Reload available AI providers (Muse AI, Gemini, OpenAI, Claude, Custom) into chart selector."""
        if settings is not None:
            self.settings = settings
            self.ai_advisor.update_settings(settings)
        if not hasattr(self, "combo_ai_provider"):
            return
        names = [p.name for p in self.settings.ai.profiles if p.enabled] or ["Muse AI (muse.ai)"]
        self.combo_ai_provider.configure(values=names)
        active = self.settings.ai.get_active_profile().name
        self.combo_ai_provider.set(active if active in names else names[0])
        if hasattr(self, "lbl_ai_status") and _asset_family(self.symbol) not in self._ai_by_asset:
            self.lbl_ai_status.configure(text=f"🤖 AI Ready ({active})", text_color="#C084FC")

    def _on_ai_profile_selected(self, chosen_name: str) -> None:
        self.settings.ai.active_profile = chosen_name
        self.ai_advisor.update_settings(self.settings)
        self.settings.save_to_file()
        if hasattr(self, "lbl_ai_status"):
            self.lbl_ai_status.configure(text=f"🤖 Active AI: {chosen_name}", text_color="#C084FC")

    def _open_ai_key_dialog(self) -> None:
        """Open in-chart popup modal to set API key, switch/add AI providers, test, and run on Gold chart."""
        dlg = ctk.CTkToplevel(self)
        dlg.title("🔑 AI API Key & Provider Setup (Muse.ai / Gemini / Custom)")
        dlg.geometry("500x470")
        dlg.configure(fg_color=theme.BG_DARK)
        try:
            dlg.transient(self.winfo_toplevel())
            dlg.grab_set()
        except Exception:
            pass

        card = ctk.CTkFrame(dlg, fg_color=theme.BG_CARD, corner_radius=10, border_width=1, border_color="#7C3AED")
        card.pack(fill="both", expand=True, padx=14, pady=14)

        ctk.CTkLabel(
            card,
            text="🔑 Connect AI to Gold Chart (Muse AI / Gemini / Custom)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            text_color="#E9D5FF",
        ).pack(anchor="w", padx=16, pady=(12, 8))

        names = [p.name for p in self.settings.ai.profiles] or ["Muse AI (muse.ai)"]
        cur_prof = self.settings.ai.get_active_profile()

        ctk.CTkLabel(card, text="Saved AI Profile:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w", padx=16)
        dlg_prof_menu = ctk.CTkOptionMenu(card, values=names, fg_color=theme.BG_INPUT, button_color="#7C3AED")
        dlg_prof_menu.set(cur_prof.name if cur_prof.name in names else names[0])
        dlg_prof_menu.pack(fill="x", padx=16, pady=(2, 6))

        row_meta = ctk.CTkFrame(card, fg_color="transparent")
        row_meta.pack(fill="x", padx=16, pady=2)
        row_meta.grid_columnconfigure(0, weight=1)
        row_meta.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(row_meta, text="Preset Type:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(row_meta, text="Dialect:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).grid(row=0, column=1, sticky="w", padx=(8, 0))
        dlg_type_menu = ctk.CTkOptionMenu(row_meta, values=list(PROVIDER_SPECS.keys()), fg_color=theme.BG_INPUT, button_color=theme.BG_PANEL)
        dlg_type_menu.grid(row=1, column=0, sticky="ew", pady=(2, 4))
        dlg_fmt_menu = ctk.CTkOptionMenu(row_meta, values=["openai_chat", "openai_responses", "gemini_native", "anthropic"], fg_color=theme.BG_INPUT, button_color=theme.BG_PANEL)
        dlg_fmt_menu.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(2, 4))

        ctk.CTkLabel(card, text="Profile Name (edit to create new AI slot):", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w", padx=16)
        dlg_name = ctk.CTkEntry(card, fg_color=theme.BG_INPUT, border_color=theme.BORDER_COLOR, height=30)
        dlg_name.pack(fill="x", padx=16, pady=(2, 6))

        ctk.CTkLabel(card, text="Base URL:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w", padx=16)
        dlg_url = ctk.CTkEntry(card, fg_color=theme.BG_INPUT, border_color=theme.BORDER_COLOR, height=30)
        dlg_url.pack(fill="x", padx=16, pady=(2, 6))

        ctk.CTkLabel(card, text="Model Name:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w", padx=16)
        dlg_model = ctk.CTkEntry(card, fg_color=theme.BG_INPUT, border_color=theme.BORDER_COLOR, height=30)
        dlg_model.pack(fill="x", padx=16, pady=(2, 6))

        key_hdr = ctk.CTkFrame(card, fg_color="transparent")
        key_hdr.pack(fill="x", padx=16)
        ctk.CTkLabel(key_hdr, text="API Key:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(side="left")
        show_var = tk.BooleanVar(value=False)

        dlg_key = ctk.CTkEntry(card, show="*", fg_color=theme.BG_INPUT, border_color=theme.BORDER_COLOR, height=32)

        def _toggle_show() -> None:
            dlg_key.configure(show="" if show_var.get() else "*")

        ctk.CTkCheckBox(key_hdr, text="Show", variable=show_var, width=50, checkbox_width=14, checkbox_height=14, font=ctk.CTkFont(size=10), command=_toggle_show).pack(side="right")
        dlg_key.pack(fill="x", padx=16, pady=(2, 8))

        lbl_dlg_status = ctk.CTkLabel(card, text="Paste API Key, click Test Key, then Save & Analyze.", font=ctk.CTkFont(size=11), text_color=theme.TEXT_SECONDARY, wraplength=440)
        lbl_dlg_status.pack(anchor="w", padx=16, pady=(0, 8))

        def _fill_from_profile(p: AIProviderProfile) -> None:
            dlg_type_menu.set(p.provider_type if p.provider_type in PROVIDER_SPECS else "custom")
            dlg_fmt_menu.set(p.api_format)
            for ent, val in ((dlg_name, p.name), (dlg_url, p.base_url), (dlg_model, p.model), (dlg_key, p.api_key)):
                ent.delete(0, tk.END)
                ent.insert(0, val)

        _fill_from_profile(cur_prof)

        def _on_dlg_prof(sel_name: str) -> None:
            _fill_from_profile(self.settings.ai.get_active_profile(sel_name))

        def _on_dlg_type(ptype: str) -> None:
            spec = PROVIDER_SPECS.get(ptype.lower(), PROVIDER_SPECS["custom"])
            for ent, val in ((dlg_name, spec["label"]), (dlg_url, spec["base_url"]), (dlg_model, spec["model"])):
                ent.delete(0, tk.END)
                ent.insert(0, val)
            dlg_fmt_menu.set(spec["api_format"])

        dlg_prof_menu.configure(command=_on_dlg_prof)
        dlg_type_menu.configure(command=_on_dlg_type)

        def _collect() -> AIProviderProfile:
            return AIProviderProfile(
                name=dlg_name.get().strip() or "Custom AI",
                provider_type=dlg_type_menu.get().strip().lower() or "custom",
                base_url=dlg_url.get().strip() or "https://api.meta.ai/v1",
                model=dlg_model.get().strip() or "muse-spark-1.3",
                api_key=dlg_key.get().strip(),
                api_format=dlg_fmt_menu.get().strip() or "openai_chat",
                enabled=True,
            )

        test_box: Dict[str, Any] = {"res": None, "busy": False}

        def _poll_test() -> None:
            if not dlg.winfo_exists():
                return
            if test_box["res"] is None:
                if test_box["busy"]:
                    dlg.after(180, _poll_test)
                return
            r = test_box["res"]
            test_box["res"] = None
            test_box["busy"] = False
            btn_dlg_test.configure(text="⚡ Test Key", state="normal")
            if r.get("success"):
                lbl_dlg_status.configure(text=f"● CONNECTED: {r.get('provider')} ({r.get('model')}) in {r.get('latency_ms')}ms", text_color=theme.ACCENT_GREEN)
            else:
                lbl_dlg_status.configure(text=f"● ERROR: {r.get('error')}", text_color=theme.ACCENT_RED)

        def _run_test() -> None:
            if test_box["busy"]:
                return
            prof_snap = _collect()
            test_box["busy"] = True
            test_box["res"] = None
            btn_dlg_test.configure(text="⏳ Testing...", state="disabled")
            lbl_dlg_status.configure(text=f"Testing {prof_snap.name} ({prof_snap.model})...", text_color=theme.ACCENT_AMBER)

            def _wk() -> None:
                test_box["res"] = self.ai_advisor.test_connection(prof_snap)

            dlg.after(180, _poll_test)
            threading.Thread(target=_wk, daemon=True).start()

        def _save_and_run() -> None:
            prof_new = _collect()
            self.settings.ai.upsert_profile(prof_new)
            self.settings.ai.active_profile = prof_new.name
            self.settings.save_to_file()
            self.refresh_ai_profiles(self.settings)
            if self.on_ai_changed:
                self.on_ai_changed(self.settings)
            try:
                dlg.destroy()
            except Exception:
                pass
            if self.candles:
                self.trigger_ai_analysis(prof_new.name)

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(4, 12))
        btn_row.grid_columnconfigure(0, weight=1)
        btn_row.grid_columnconfigure(1, weight=1)

        btn_dlg_test = ctk.CTkButton(
            btn_row, text="⚡ Test Key", fg_color=theme.BG_INPUT, hover_color=theme.HOVER_COLOR,
            border_width=1, border_color="#C084FC", text_color="#E9D5FF", height=34, command=_run_test,
        )
        btn_dlg_test.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        ctk.CTkButton(
            btn_row, text="💾 Save & Run AI", fg_color="#7C3AED", hover_color="#6D28D9",
            text_color="#FFFFFF", font=ctk.CTkFont(size=12, weight="bold"), height=34, command=_save_and_run,
        ).grid(row=0, column=1, padx=(6, 0), sticky="ew")

    def _poll_pending_ai(self) -> None:
        """Flush async AI output promptly every 200ms until completion."""
        self._flush_pending_results()
        if self._is_analyzing_ai or self._pending_ai_result is not None:
            try:
                if self.winfo_exists():
                    self.after(200, self._poll_pending_ai)
            except Exception:
                pass

    def trigger_ai_analysis(self, profile_name: Optional[str] = None) -> None:
        """Analyze the active chart (XAUUSD/BTCUSD) asynchronously with Google Gemini or selected AI."""
        if not self.candles:
            return
        if self._is_analyzing_ai and (time.time() - self._ai_started_ts) < 28.0:
            return
        prof = self.ai_advisor.ai_cfg.get_active_profile(profile_name)
        spec = PROVIDER_SPECS.get((prof.provider_type or "custom").lower(), PROVIDER_SPECS["custom"])
        if spec.get("requires_key", True) and not resolve_profile_api_key(prof):
            if hasattr(self, "lbl_ai_status"):
                self.lbl_ai_status.configure(text=f"🔑 {prof.name} needs an API key — click '🔑 Key' to connect", text_color=theme.ACCENT_AMBER)
            self._open_ai_key_dialog()
            return
        self._is_analyzing_ai = True
        self._ai_started_ts = time.time()
        self._last_ai_auto_ts = time.time()
        asset_key = _asset_family(self.symbol)
        sym_snap = self.symbol
        tf_snap = self.active_timeframe
        candles_snap = list(self.candles[-60:])
        bid_snap = float(self.live_bid or candles_snap[-1]["close"])
        ask_snap = float(self.live_ask or bid_snap)
        bub_snap = list(self._rendered_bubbles)
        rej_snap = list(self._rendered_rejections)
        rm_snap = dict(self._tabula_by_asset.get(asset_key) or self.tabula_roadmap or {})
        bw_snap = list(self.bid_walls)
        aw_snap = list(self.ask_walls)
        v3_snap = dict(self._latest_v3_status)
        hm_snap = dict(self._latest_hyper_math)

        if hasattr(self, "btn_ai_analyze"):
            self.btn_ai_analyze.configure(text="⏳...", state="disabled")
        if hasattr(self, "lbl_ai_status"):
            self.lbl_ai_status.configure(text=f"🤖 {prof.name} analyzing {sym_snap} (MTF + Flow)...", text_color=theme.ACCENT_AMBER)

        def _worker() -> None:
            try:
                htf_15m: List[Dict[str, Any]] = []
                htf_1h: List[Dict[str, Any]] = []
                open_pos: List[Dict[str, Any]] = []
                if self.engine and hasattr(self.engine, "get_exness_rates"):
                    try:
                        htf_15m = self.engine.get_exness_rates(symbol=sym_snap, timeframe="15m", count=90) or []
                        htf_1h = self.engine.get_exness_rates(symbol=sym_snap, timeframe="1h", count=90) or []
                    except Exception:
                        pass
                if self.engine and hasattr(self.engine, "execution"):
                    try:
                        open_pos = self.engine.execution.bridge._sync_get_open_positions(sym_snap) or []
                    except Exception:
                        pass
                res = self.ai_advisor.analyze_chart(
                    symbol=sym_snap,
                    timeframe=tf_snap,
                    candles=candles_snap,
                    live_bid=bid_snap,
                    live_ask=ask_snap,
                    bubbles=bub_snap,
                    rejections=rej_snap,
                    roadmap=rm_snap,
                    bid_walls=bw_snap,
                    ask_walls=aw_snap,
                    v3_status=v3_snap,
                    open_positions=open_pos,
                    htf_15m=htf_15m,
                    htf_1h=htf_1h,
                    hyper_math=hm_snap,
                    profile_name=prof.name,
                )
                self._pending_ai_result = (asset_key, res.to_dict())
            except Exception as exc:
                self._pending_ai_result = (
                    asset_key,
                    {"provider_name": prof.name, "bias": "WAIT", "confidence": 0.0, "summary": str(exc), "error": str(exc), "timestamp": time.time()},
                )
            finally:
                self._is_analyzing_ai = False

        try:
            self.after(200, self._poll_pending_ai)
        except Exception:
            pass
        threading.Thread(target=_worker, daemon=True).start()

    def _apply_ai_analysis(self, asset_key: str, res_dict: Dict[str, Any]) -> None:
        if hasattr(self, "btn_ai_analyze"):
            self.btn_ai_analyze.configure(text="🤖 AI", state="normal")
        self._ai_by_asset[asset_key] = res_dict
        if asset_key != _asset_family(self.symbol):
            return
        err = res_dict.get("error")
        pname = res_dict.get("provider_name", "AI")
        if err:
            if hasattr(self, "lbl_ai_status"):
                self.lbl_ai_status.configure(text=f"⚠ {pname}: {str(err)[:65]}", text_color=theme.ACCENT_RED)
            return
        bias = str(res_dict.get("bias", "WAIT")).upper()
        conf = float(res_dict.get("confidence", 0.0) or 0.0)
        ep = float(res_dict.get("entry_price", 0.0) or 0.0)
        slp = float(res_dict.get("sl_price", 0.0) or 0.0)
        tpp = float(res_dict.get("tp_price", 0.0) or 0.0)
        rr = float(res_dict.get("rr_ratio", 0.0) or 0.0)
        col = theme.ACCENT_GREEN if bias == "BUY" else (theme.ACCENT_RED if bias == "SELL" else theme.ACCENT_CYAN)
        if bias in ("BUY", "SELL") and ep > 0 and slp > 0 and tpp > 0:
            rr_s = f" 1:{rr:.1f}R" if rr > 0 else ""
            status_txt = f"🤖 {pname}: {bias} {conf*100:.0f}% | E:{ep:,.2f} SL:{slp:,.2f} TP:{tpp:,.2f}{rr_s}"
        else:
            summary = str(res_dict.get("summary", "") or "")
            status_txt = f"🤖 {pname}: WAIT {conf*100:.0f}% | {summary[:52]}"
        if hasattr(self, "lbl_ai_status"):
            self.lbl_ai_status.configure(text=status_txt, text_color=col)
        self._render_exness_chart(force=True)

    def _apply_fallback_candles(self, rates: List[Dict[str, Any]]) -> None:
        if rates:
            self.candles = rates
            self._maybe_scan_tabula_roadmap()
            self._render_exness_chart()

    def update_tabula(self, roadmap_data: Dict[str, Any]) -> None:
        """Store incoming per-asset Time Tabula roadmap smoothly without tick jitter."""
        if not isinstance(roadmap_data, dict):
            return
        asset = str(roadmap_data.get("asset", "") or "").upper()
        if not asset:
            return

        if asset == _asset_family(self.symbol):
            roadmap_data = rebase_roadmap_payload(roadmap_data, self._chart_ref_price())

        prev_rm = self._tabula_by_asset.get(asset)
        if prev_rm and isinstance(prev_rm, dict):
            atr_v = max(float(roadmap_data.get("atr", 0.0) or prev_rm.get("atr", 0.0) or 1.0), 1.0)
            stabilized = False
            for k in ("buy_zones", "sell_zones"):
                nl = roadmap_data.get(k) or []
                ol = prev_rm.get(k) or []
                if nl and ol:
                    nz0, oz0 = nl[0], ol[0]
                    if (
                        nz0.get("status") == oz0.get("status")
                        and abs(float(nz0.get("target_price", 0.0)) - float(oz0.get("target_price", 0.0))) < (0.14 * atr_v)
                    ):
                        nl[0] = dict(oz0)
                        stabilized = True
            if stabilized and roadmap_data.get("post_entry") == prev_rm.get("post_entry"):
                # Keep previous visual timestamp if top structural zones haven't moved meaningfully
                roadmap_data = dict(roadmap_data)
                roadmap_data["updated_at"] = prev_rm.get("updated_at", roadmap_data.get("updated_at", 0.0))

        self._tabula_by_asset[asset] = roadmap_data
        if asset == _asset_family(self.symbol):
            self.tabula_roadmap = roadmap_data
            self._render_exness_chart(force=False)

    def _maybe_scan_tabula_roadmap(self, force: bool = False) -> None:
        """Populate Time Tabula BUY/SELL Entry Zones on Gold/BTC chart even before trading starts."""
        asset = _asset_family(self.symbol)
        if asset not in ("GOLD", "BTC") or self._is_scanning_tabula:
            return
        now = time.time()
        if not force and (now - self._last_tabula_scan.get(asset, 0.0)) < 25.0:
            if asset in self._tabula_by_asset:
                self.tabula_roadmap = self._tabula_by_asset[asset]
            return
        self._is_scanning_tabula = True
        self._last_tabula_scan[asset] = now
        sym_snap = self.symbol
        candles_snap = list(self.candles)

        def _worker():
            try:
                mt5_sym = "XAUUSD" if asset == "GOLD" else "BTCUSD"
                crypto_sym = "PAXGUSDT" if asset == "GOLD" else "BTCUSDT"
                cb_prod = "PAXG-USD" if asset == "GOLD" else "BTC-USD"

                scan_candles = candles_snap
                if len(scan_candles) < 20:
                    bridge = self.engine.execution.bridge if self.engine else None
                    prov = MultiSourceCandleProvider(bridge=bridge)
                    res = prov.fetch_candles(mt5_sym, "15m", 120)
                    if res.candles:
                        scan_candles = res.candles
                if not scan_candles:
                    return

                mid = float(scan_candles[-1]["close"])
                trs: List[float] = []
                for idx_c in range(max(1, len(scan_candles) - 15), len(scan_candles)):
                    hi_c = float(scan_candles[idx_c]["high"])
                    lo_c = float(scan_candles[idx_c]["low"])
                    pc_c = float(scan_candles[idx_c - 1]["close"])
                    trs.append(max(hi_c - lo_c, abs(hi_c - pc_c), abs(lo_c - pc_c)))
                atr = max(sum(trs) / max(len(trs), 1), 1.50 if asset == "GOLD" else mid * 0.002)

                cb_book: Optional[OrderBook] = None
                if self.engine and hasattr(self.engine, "feed"):
                    ex_cb = self.engine.feed.get_source_book("coinbase")
                    if ex_cb and ex_cb.mid_price > 0 and _asset_family(ex_cb.symbol) == asset:
                        cb_book = ex_cb

                if cb_book is None:
                    try:
                        req = urllib.request.Request(
                            f"https://api.exchange.coinbase.com/products/{cb_prod}/book?level=2",
                            headers={"User-Agent": "VetegaBot-ChartTabula/1.0"},
                        )
                        with urllib.request.urlopen(req, timeout=4.0) as resp:
                            raw = json.loads(resp.read().decode("utf-8"))
                        cb_bids = [(float(p), float(s)) for p, s, *_ in raw.get("bids", [])[:50]]
                        cb_asks = [(float(p), float(s)) for p, s, *_ in raw.get("asks", [])[:50]]
                        if cb_bids and cb_asks:
                            b_tmp = OrderBook(crypto_sym)
                            b_tmp.set_snapshot(cb_bids, cb_asks)
                            cb_book = b_tmp
                    except Exception:
                        cb_book = None

                if self.engine and hasattr(self.engine, "brain"):
                    tab_eng = self.engine.brain.time_tabula
                    trend = TrendAnalyzer.analyze(scan_candles, mid, atr).direction
                else:
                    if self._local_tabula is None:
                        tab_path = Path(__file__).resolve().parents[2] / "config" / "time_tabula.json"
                        self._local_tabula = TimeTabulaEngine(storage_path=tab_path if tab_path.exists() else None)
                    tab_eng = self._local_tabula
                    trend = TrendAnalyzer.analyze(scan_candles, mid, atr).direction

                liq_zones = [dataclasses.asdict(lz) for lz in OrderFlowMapper().map_liquidation_zones(mid, atr)]
                rm = tab_eng.build_roadmap(
                    symbol=crypto_sym,
                    mt5_symbol=mt5_sym,
                    mid=mid,
                    atr=atr,
                    coinbase_book=cb_book,
                    candles=scan_candles,
                    flow_map={"liquidation_zones": liq_zones},
                    trend_direction=trend,
                    sl_atr_mult=self.settings.risk.sl_atr_mult,
                    tp_atr_mult=self.settings.risk.tp_atr_mult,
                )
                payload = rm.to_dict()
                self._pending_tabula_result = (payload, sym_snap)
            except Exception as e:
                self._last_tabula_scan.pop(asset, None)
                logger.debug(f"ChartTabula scan note: {e}")
            finally:
                self._is_scanning_tabula = False

        try:
            self.after(250, self._flush_pending_results)
        except Exception:
            pass
        threading.Thread(target=_worker, daemon=True).start()

    def _apply_scanned_tabula(self, payload: Dict[str, Any], target_sym: str) -> None:
        if _asset_family(target_sym) == _asset_family(self.symbol):
            self.update_tabula(payload)
        else:
            asset = str(payload.get("asset", "")).upper()
            if asset:
                self._tabula_by_asset[asset] = payload

    def _poll_exness_live(self) -> None:
        """Recurring poll to sync live Exness bid/ask and advance forming candles."""
        try:
            self._flush_pending_results()
            target_sym = self.symbol
            now = time.time()
            tf_secs = {"1m": 60, "5m": 300, "1h": 3600}.get(self.active_timeframe, 60)
            live_data = {}

            # 1. Periodically fetch candles from Exness MT5 (every 1.5 seconds)
            if (now - self._last_rate_poll) >= 1.5:
                self._last_rate_poll = now
                rates = []
                if self.engine:
                    rates = self.engine.get_exness_rates(symbol=target_sym, timeframe=self.active_timeframe, count=240)
                    live_data = self.engine.get_exness_live_tick(target_sym)
                else:
                    try:
                        from execution.mt5_bridge import MT5ExecutionBridge
                        bridge = MT5ExecutionBridge(self.settings.mt5)
                        rates = bridge._sync_get_rates(symbol=target_sym, timeframe=self.active_timeframe, count=240)
                        live_data = bridge.get_live_tick(target_sym)
                    except Exception:
                        pass

                broker_now = live_data.get("time", 0.0) if live_data else 0.0
                now_ts = broker_now if broker_now > 0 else now

                # Verify MT5 rates are truly fresh (within 3 bars of current time)
                if rates and abs(now_ts - rates[-1]["timestamp"]) <= (tf_secs * 3):
                    self.has_mt5_rates = True
                    if not self.candles:
                        self.candles = rates
                    else:
                        latest_new_ts = rates[-1]["timestamp"]
                        current_latest_ts = self.candles[-1]["timestamp"]
                        if latest_new_ts > current_latest_ts:
                            if self.view_offset > 0:
                                added_bars = sum(1 for c in rates if float(c.get("timestamp", 0.0) or 0.0) > current_latest_ts)
                                if added_bars > 0:
                                    self.view_offset += added_bars
                            self.candles = rates
                            self._clamp_view_offset()
                        else:
                            self.candles[-1] = rates[-1]
                else:
                    self.has_mt5_rates = False
                    # Auto-sync fallback from Binance every 15 seconds if MT5 rates are not feeding or stale
                    if (now - self._last_fallback_sync) >= 15.0 or not self.candles:
                        self._last_fallback_sync = now
                        self._fetch_fallback_candles()
            else:
                # Live tick query between rate polls
                if self.engine:
                    live_data = self.engine.get_exness_live_tick(target_sym)
                else:
                    try:
                        from execution.mt5_bridge import MT5ExecutionBridge
                        bridge = MT5ExecutionBridge(self.settings.mt5)
                        live_data = bridge.get_live_tick(target_sym)
                    except Exception:
                        pass

            # 2. Extract live bid/ask
            active_price = 0.0
            if live_data:
                bid = live_data.get("bid", 0.0)
                ask = live_data.get("ask", 0.0)
                spread = live_data.get("spread", 0.0)
                if bid > 0 and ask > 0:
                    self.live_bid = bid
                    self.live_ask = ask
                    self.live_spread = spread
                    self._has_mt5_tick = True
                    active_price = bid

                    self.lbl_bid_ask.configure(text=f"BID: ${bid:,.2f}  |  ASK: ${ask:,.2f}")
                    self.lbl_spread.configure(text=f"(Spread: {spread:.2f})")
            elif self.live_bid > 0:
                active_price = self.live_bid

            # 3. Dynamic candle advancing & updating
            if self.candles and active_price > 0:
                last_c = self.candles[-1]
                last_c_ts = last_c.get("timestamp", 0)

                broker_now = live_data.get("time", 0.0) if live_data else 0.0
                now_ref = broker_now if (self.has_mt5_rates and broker_now > 0) else now
                current_bar_ts = int(now_ref // tf_secs) * tf_secs
                gap = current_bar_ts - last_c_ts

                if gap >= (tf_secs * 2):
                    # Gap detected (>2 bars old): NEVER mutate the old bar! That bar is closed in history.
                    # Immediately re-fetch full fresh series from Binance
                    if (now - self._last_fallback_sync) >= 3.0:
                        self._last_fallback_sync = now
                        self._fetch_fallback_candles()
                elif gap >= tf_secs:
                    # Exactly one timeframe period elapsed: advance and open fresh forming candle!
                    new_bar = {
                        "timestamp": current_bar_ts,
                        "open": active_price,
                        "high": active_price,
                        "low": active_price,
                        "close": active_price,
                        "volume": 1.0,
                    }
                    self._append_forming_candle(new_bar)
                else:
                    # Within active bar period: smoothly update close, high, low
                    last_c["close"] = active_price
                    last_c["high"] = max(last_c["high"], active_price)
                    last_c["low"] = min(last_c["low"], active_price)

            if self.candles:
                if not (self.engine and self.engine.is_running):
                    self._maybe_scan_tabula_roadmap()
                ai_interval = float(getattr(self.settings.ai, "auto_analyze_interval_sec", 0.0) or 0.0)
                if self.settings.ai.enabled and ai_interval > 0 and (now - self._last_ai_auto_ts) >= ai_interval:
                    self.trigger_ai_analysis()
                self._render_exness_chart(force=False)
        except Exception:
            pass
        finally:
            try:
                if self.winfo_exists():
                    self.after(500, self._poll_exness_live)
            except Exception:
                pass

    def _on_canvas_resize(self, event) -> None:
        if event.width <= 10 or event.height <= 10:
            return
        self.canvas_w = float(event.width)
        self.canvas_h = float(event.height)
        self.chart_h = max(140.0, self.canvas_h - self.margin_top - 30.0)
        self._reset_price_lock()
        self._render_exness_chart()

    def _chart_ref_price(self) -> float:
        """Active Exness MT5 candle/quote reference price on the visible chart."""
        if self.live_bid > 0:
            return float(self.live_bid)
        if self.candles:
            return float(self.candles[-1].get("close", 0.0) or 0.0)
        return 0.0

    def _translate_sensor_price(self, price: float, sensor_mid: float) -> float:
        """Translate cross-venue sensor price (e.g., PAXGUSDT) onto active Exness MT5 candle scale."""
        if price <= 0 or sensor_mid <= 0:
            return price
        offset = compute_cross_venue_offset(sensor_mid, self._chart_ref_price())
        return price + offset if offset != 0.0 else price

    def _translate_sensor_items(
        self,
        items: Any,
        price_key: str,
        sensor_mid: float,
    ) -> List[Dict[str, Any]]:
        """Translate a list of wall/liquidation dicts from sensor venue scale onto Exness chart scale."""
        if not isinstance(items, list):
            return []
        offset = compute_cross_venue_offset(sensor_mid, self._chart_ref_price()) if sensor_mid > 0 else 0.0
        out: List[Dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            cp = dict(item)
            val = float(cp.get(price_key, 0.0) or 0.0)
            if val > 0 and offset != 0.0:
                cp[price_key] = round(val + offset, 2)
            out.append(cp)
        return out

    @staticmethod
    def _upsert_bar_event(bucket: List[Dict[str, Any]], ev: Dict[str, Any], maxlen: int = 30) -> None:
        """Insert or update event on matching bar timestamp without duplicates or alternating-side clutter."""
        ts = float(ev.get("timestamp", 0.0) or 0.0)
        side = str(ev.get("side", ev.get("action", "BUY"))).upper()
        ev_pct = float(ev.get("pct", 0.0) or 0.0)

        for idx in range(len(bucket) - 1, -1, -1):
            cur = bucket[idx]
            if abs(float(cur.get("timestamp", 0.0) or 0.0) - ts) < 1.0:
                cur_side = str(cur.get("side", cur.get("action", ""))).upper()
                if cur_side == side:
                    merged = dict(cur)
                    merged.update(ev)
                    merged["pct"] = max(float(cur.get("pct", 0.0) or 0.0), ev_pct)
                    merged["usd"] = max(float(cur.get("usd", 0.0) or 0.0), float(ev.get("usd", 0.0) or 0.0))
                    if "kyle_ratio" in cur and "kyle_ratio" in ev:
                        merged["kyle_ratio"] = min(float(cur["kyle_ratio"]), float(ev["kyle_ratio"]))
                    bucket[idx] = merged
                    return
                if ev_pct >= float(cur.get("pct", 0.0) or 0.0):
                    bucket[idx] = dict(ev)
                return

        bucket.append(dict(ev))
        if len(bucket) > maxlen:
            del bucket[:-maxlen]

    def _can_accept_sensor_fallback(self, sensor_price: float) -> bool:
        """Allow sensor quotes/candles only when Exness MT5 quote & scale are not active."""
        if sensor_price <= 0:
            return False
        if self.live_bid <= 0 and not self.candles:
            return True
        if self.has_mt5_rates or self._has_mt5_tick:
            return False
        return compute_cross_venue_offset(sensor_price, self._chart_ref_price()) == 0.0

    def update_market_data(self, data: Dict[str, Any]) -> None:
        """Receive order book & overlay telemetry."""
        ev_sym = data.get("symbol")
        if ev_sym and _asset_family(str(ev_sym)) != _asset_family(self.symbol):
            return

        v3 = data.get("v3_status")
        if isinstance(v3, dict) and v3:
            self._latest_v3_status = dict(v3)
        mid_px = float(data.get("mid_price", 0.0) or 0.0)
        bar_ts = float(self.candles[-1].get("timestamp", time.time())) if self.candles else time.time()
        overlay_updated = False

        if v3 and hasattr(self, "lbl_v3_hud"):
            c1_txt = f"C1:{v3.get('c1_stack_count', 0)}/3"
            c2_txt = f"C2:{v3.get('c2_z_score', 0.0):.1f}"
            c3_txt = f"C3:{v3.get('c3_absorption_pct', 0.0):.0f}%"
            cvd_txt = f"CVD:{v3.get('cvd', 0.0):+.1f}"
            hud_color = theme.ACCENT_GREEN if v3.get("all_confirmed") else (theme.ACCENT_CYAN if (v3.get("c1_pass") or v3.get("c2_pass")) else theme.TEXT_MUTED)
            self.lbl_v3_hud.configure(text=f"[{c1_txt}] [{c2_txt}] [{c3_txt}] [{cvd_txt}]", text_color=hud_color)

            abs_pct = float(v3.get("c3_absorption_pct", 0.0) or 0.0)
            abs_ext = float(v3.get("c3_absorption_extreme", 0.0) or 0.0)
            abs_px = abs_ext if abs_ext > 0 else float(v3.get("c2_big_order_price", 0.0) or mid_px)
            if (v3.get("c3_pass") or abs_pct >= 72.0) and abs_px > 0:
                abs_side = str(v3.get("c3_direction", "NEUTRAL")).upper()
                if abs_side not in ("BUY", "SELL"):
                    abs_side = str(v3.get("c1_direction", "NEUTRAL")).upper()
                if abs_side not in ("BUY", "SELL"):
                    abs_side = "BUY" if abs_px <= mid_px else "SELL"

                abs_px = self._translate_sensor_price(abs_px, mid_px)
                ev = {
                    "timestamp": bar_ts,
                    "price": abs_px,
                    "side": abs_side,
                    "pct": abs_pct,
                    "usd": float(v3.get("c2_big_order_usd", 0.0) or 0.0),
                    "live_v3": True,
                }
                self._upsert_bar_event(self.absorption_events, ev, maxlen=30)
                overlay_updated = True

        hm = data.get("hyper_math") or {}
        if hm:
            self._latest_hyper_math = hm
            hm_abs = str(hm.get("absorption", "NONE")).upper()
            hm_str = float(hm.get("absorption_strength", 0.0) or 0.0)
            hm_px = float(hm.get("absorption_price", 0.0) or mid_px)
            if hm_abs in ("BULLISH_ABSORPTION", "BEARISH_ABSORPTION") and hm_str >= 0.40 and hm_px > 0:
                hm_side = "BUY" if hm_abs == "BULLISH_ABSORPTION" else "SELL"
                ev_hm = {
                    "timestamp": bar_ts,
                    "price": self._translate_sensor_price(hm_px, mid_px),
                    "side": hm_side,
                    "pct": round(55.0 + hm_str * 44.0, 1),
                    "usd": 0.0,
                    "kyle_ratio": float(hm.get("kyle_lambda_ratio", 1.0) or 1.0),
                    "iceberg_refills": int(hm.get("iceberg_refills", 0) or 0),
                    "live_v3": True,
                }
                self._upsert_bar_event(self.absorption_events, ev_hm, maxlen=30)
                overlay_updated = True

        rej = data.get("rejection_point") or hm.get("rejection_point")
        if isinstance(rej, dict) and float(rej.get("score", 0.0) or 0.0) >= 0.68:
            r_ext = self._translate_sensor_price(float(rej.get("absorption_zone_price", mid_px) or mid_px), mid_px)
            r_trig = self._translate_sensor_price(float(rej.get("trigger_price", mid_px) or mid_px), mid_px)
            r_sl = self._translate_sensor_price(float(rej.get("structural_sl", 0.0) or 0.0), mid_px)
            rej_ev = {
                "timestamp": float(rej.get("bar_timestamp", 0.0) or bar_ts),
                "side": str(rej.get("action", "SELL")).upper(),
                "extreme_price": r_ext,
                "price": r_trig,
                "structural_sl": r_sl,
                "score": float(rej.get("score", 0.7)),
                "wick_ratio": float(rej.get("wick_ratio", 0.0)),
                "vol_mult": float(rej.get("vol_mult", 1.0)),
                "kyle_ratio": float(rej.get("kyle_lambda_ratio", 1.0)),
                "iceberg_refills": int(rej.get("iceberg_refills", 0)),
                "tags": list(rej.get("tags", [])),
                "is_live": True,
            }
            self._upsert_bar_event(self.rejection_events, rej_ev, maxlen=20)
            overlay_updated = True

        if "bid_walls" in data:
            self.bid_walls = self._translate_sensor_items(data.get("bid_walls", []), "price", mid_px)
        if "ask_walls" in data:
            self.ask_walls = self._translate_sensor_items(data.get("ask_walls", []), "price", mid_px)

        flow_map = data.get("order_flow_map", {})
        if flow_map:
            self.liq_zones = self._translate_sensor_items(flow_map.get("liquidation_zones", []), "center_price", mid_px)
        if data.get("time_tabula"):
            self.update_tabula(data["time_tabula"])

        # Live quote updates from data feed if MT5 live ticks are idle
        mid = float(data.get("mid_price", 0.0))
        best_bid = data.get("best_bid", (0.0, 0.0))[0] if isinstance(data.get("best_bid"), (list, tuple)) else 0.0
        best_ask = data.get("best_ask", (0.0, 0.0))[0] if isinstance(data.get("best_ask"), (list, tuple)) else 0.0
        
        if mid > 0 and self._can_accept_sensor_fallback(mid):
            self.live_bid = float(best_bid) if best_bid > 0 else mid
            self.live_ask = float(best_ask) if best_ask > 0 else mid
            self.live_spread = float(data.get("spread", 0.0))
            self.lbl_bid_ask.configure(text=f"BID: ${self.live_bid:,.2f}  |  ASK: ${self.live_ask:,.2f}")
            if self.live_spread > 0:
                self.lbl_spread.configure(text=f"(Spread: {self.live_spread:.2f})")

        # Synchronize candles from strategy engine if MT5 rates are not streaming
        feed_candles = data.get("candles", [])
        if not self.has_mt5_rates and self._can_accept_sensor_fallback(mid):
            if feed_candles:
                self.candles = feed_candles
                self._render_exness_chart()
            elif not self.candles:
                self._fetch_fallback_candles()
        elif not self.candles and feed_candles:
            self.candles = feed_candles
            self._render_exness_chart()
        elif overlay_updated and self.candles:
            self._render_exness_chart(force=False)

    def _append_forming_candle(self, bar: Dict[str, Any]) -> None:
        """Append a newly opened candle bar while preserving historical scroll offset."""
        self.candles.append(bar)
        if len(self.candles) > 260:
            self.candles.pop(0)
        if self.view_offset > 0:
            self.view_offset += 1
            self._clamp_view_offset()

    def update_candle_tick(self, data: Dict[str, Any]) -> None:
        """Instant O(1) tick update for active forming candle from trade tape."""
        ev_sym = data.get("symbol")
        if ev_sym and _asset_family(str(ev_sym)) != _asset_family(self.symbol):
            return
        price = float(data.get("price", 0.0))
        c_dict = data.get("candle")

        if price > 0 and self._can_accept_sensor_fallback(price):
            self.live_bid = price
            self.live_ask = price
            self.lbl_bid_ask.configure(text=f"LAST: ${price:,.2f}")

        if not self.has_mt5_rates and c_dict and self._can_accept_sensor_fallback(float(c_dict.get("close", price) or price)):
            if self.candles:
                c_ts = c_dict.get("timestamp", 0)
                last_ts = self.candles[-1].get("timestamp", 0)
                if c_ts > last_ts:
                    # New candle bar opened!
                    self._append_forming_candle(c_dict)
                else:
                    self.candles[-1] = c_dict
            else:
                self.candles = [c_dict]
            self._render_exness_chart(force=False)

    def add_signal(self, sig: Dict[str, Any]) -> None:
        """Record signal to draw arrow on chart."""
        if not isinstance(sig, dict):
            return
        ev_sym = sig.get("mt5_symbol") or sig.get("symbol")
        if ev_sym and _asset_family(str(ev_sym)) != _asset_family(self.symbol):
            return
        sc = dict(sig)
        sp = float(sc.get("price", 0.0) or 0.0)
        if sp > 0 and str(sc.get("model", "")) != "DAY_TRADER_11_SKILLS":
            sc["price"] = self._translate_sensor_price(sp, sp)
        self.signals.append(sc)
        if len(self.signals) > 15:
            self.signals.pop(0)
        self._render_exness_chart()

    @staticmethod
    def _pick_clear_y(target_y: float, used_ys: List[float], y_min: float, y_max: float, min_sep: float = 18.0) -> float:
        """Adjust label y-position vertically if it collides with an existing pill label."""
        clamped = max(y_min, min(y_max, target_y))
        for step in (0.0, -min_sep, min_sep, -2 * min_sep, 2 * min_sep, -3 * min_sep, 3 * min_sep):
            cand = max(y_min, min(y_max, clamped + step))
            if all(abs(cand - prev_y) >= (min_sep - 2.0) for prev_y in used_ys):
                used_ys.append(cand)
                return cand
        used_ys.append(clamped)
        return clamped

    def _draw_pill_label(
        self,
        x: float,
        y: float,
        text: str,
        fg: str,
        bg: str,
        border: str,
        anchor: str = "w",
        font_size: int = 8,
        source_y: Optional[float] = None,
    ) -> None:
        """Draw a crisp bordered badge label cleanly on canvas."""
        txt_id = self.canvas.create_text(
            x, y, text=text, fill=fg, font=(theme.MONO_FONT, font_size, "bold"), anchor=anchor
        )
        bbox = self.canvas.bbox(txt_id)
        if bbox:
            x0, y0, x1, y1 = bbox
            rect_id = self.canvas.create_rectangle(
                x0 - 5, y0 - 2, x1 + 5, y1 + 2, fill=bg, outline=border, width=1
            )
            self.canvas.tag_lower(rect_id, txt_id)
            if source_y is not None and abs(source_y - y) >= 6.0:
                tick_x = x - 6 if anchor == "w" else x + 6
                self.canvas.create_line(tick_x, source_y, tick_x, y, fill=border, dash=(2, 2), width=1)

    def _draw_right_axis_tag(
        self,
        y: float,
        text: str,
        bg: str,
        fg: str,
        used_ys: Optional[List[float]] = None,
        y_min: Optional[float] = None,
        y_max: Optional[float] = None,
    ) -> float:
        """Draw crisp price tag on right price axis with vertical anti-overlap protection."""
        draw_y = y
        if used_ys is not None:
            lo_y = y_min if y_min is not None else (self.margin_top + 10.0)
            hi_y = y_max if y_max is not None else (self.margin_top + self.chart_h - 10.0)
            draw_y = self._pick_clear_y(y, used_ys, lo_y, hi_y, min_sep=17.0)
        self.canvas.create_rectangle(
            self.canvas_w - self.margin_right + 2, draw_y - 8, self.canvas_w - 3, draw_y + 8, fill=bg, outline=""
        )
        self.canvas.create_text(
            self.canvas_w - self.margin_right + 5, draw_y, text=text, fill=fg,
            font=(theme.MONO_FONT, 8, "bold"), anchor="w",
        )
        return draw_y

    def _render_exness_chart(self, force: bool = True) -> None:
        """
        Render Exness / MT5 Candlestick Chart with smooth zoom, drag-pan,
        uncluttered Whale Walls, and explicit BUY ZONE / SELL ZONE / SL / TP labels.
        """
        if not self.candles:
            self.canvas.delete("all")
            self.canvas.create_text(
                self.canvas_w / 2.0, self.canvas_h / 2.0,
                text=f"Connecting to Exness MT5 Terminal for {self.symbol} ({self.active_timeframe.upper()})...\nPlease ensure MetaTrader 5 is running.",
                fill=theme.ACCENT_CYAN,
                font=(theme.FONT_FAMILY, 12, "bold"),
                justify="center",
            )
            return

        self._clamp_view_offset()
        vis = max(self.MIN_VISIBLE_BARS, min(len(self.candles), self.visible_bars))
        end_idx = max(1, len(self.candles) - self.view_offset)
        start_idx = max(0, end_idx - vis)
        display_candles = self.candles[start_idx:end_idx]
        n = len(display_candles)
        if n == 0:
            return

        active_asset = _asset_family(self.symbol)
        active_rm = self._tabula_by_asset.get(active_asset)
        if not active_rm and self.tabula_roadmap and str(self.tabula_roadmap.get("asset", "")).upper() == active_asset:
            active_rm = self.tabula_roadmap
        if active_rm:
            active_rm = rebase_roadmap_payload(active_rm, self._chart_ref_price())
        active_ai = self._ai_by_asset.get(active_asset)
        if active_ai and active_ai.get("error"):
            active_ai = None

        last_c = display_candles[-1]
        render_sig = (
            self.symbol,
            self.active_timeframe,
            len(self.candles),
            start_idx,
            end_idx,
            self.visible_bars,
            round(self.right_pad_ratio, 3),
            round(self.y_zoom, 3),
            round(self.y_pan_price, 4),
            round(self.canvas_w, 1),
            round(self.canvas_h, 1),
            last_c.get("timestamp"),
            round(float(last_c.get("close", 0.0)), 4),
            round(float(last_c.get("high", 0.0)), 4),
            round(float(last_c.get("low", 0.0)), 4),
            round(float(last_c.get("volume", 0.0) or 0.0), 1),
            round(self.live_bid, 4),
            round(self.live_ask, 4),
            bool(self.show_walls_var.get()),
            bool(self.show_abs_var.get()),
            bool(self.show_liq_var.get()),
            bool(self.show_tabula_var.get()),
            bool(self.show_signals_var.get()),
            bool(self.show_ai_var.get()),
            round(float(active_rm.get("updated_at", 0.0) or 0.0), 2) if active_rm else 0.0,
            round(float(active_ai.get("timestamp", 0.0) or 0.0), 2) if active_ai else 0.0,
            len(self.bid_walls),
            len(self.ask_walls),
            len(self.absorption_events),
            tuple((round(float(e.get("price", 0.0) or 0.0), 2), round(float(e.get("pct", 0.0) or 0.0), 1), str(e.get("side", ""))) for e in self.absorption_events[-3:]),
            len(self.rejection_events),
            round(float(self.rejection_events[-1].get("score", 0.0)), 3) if self.rejection_events else 0.0,
            len(self.signals),
        )
        if not force and render_sig == self._last_render_sig:
            return
        self._last_render_sig = render_sig

        self.canvas.delete("all")

        # Update Zoom Badge & Mid toggle accent
        if hasattr(self, "lbl_zoom"):
            if self.view_offset > 0:
                z_txt = f"{n}B(-{self.view_offset})"
            elif self.right_pad_ratio >= 0.38:
                z_txt = f"{n}B[Mid]"
            else:
                z_txt = f"{n}B"
            self.lbl_zoom.configure(text=z_txt)
        if hasattr(self, "btn_center_view"):
            is_centered = (self.view_offset == 0 and self.right_pad_ratio >= 0.38)
            self.btn_center_view.configure(
                fg_color="#F59E0B" if is_centered else "transparent",
                text_color="#000000" if is_centered else theme.ACCENT_AMBER,
            )

        # 1. Dynamic Zoomable Bar Geometry (TradingView-style Open Right Whitespace & Free Center Pan)
        usable_w = max(120.0, self.canvas_w - self.margin_right - self.margin_left - 24.0)
        bar_step = usable_w / max(1, vis)
        bar_w = max(2.0, min(20.0, bar_step * 0.68))
        right_shift_px = usable_w * (self.right_pad_ratio if self.view_offset == 0 else 0.0)
        x_latest = max(self.margin_left + (bar_step * 4.0), (self.canvas_w - self.margin_right - 18.0) - right_shift_px)
        self._render_bar_step = bar_step
        self._render_x_latest = x_latest
        self._render_display_candles = display_candles

        # 2. Calculate Viewport Price Range from ACTUALLY visible on-screen candles
        on_screen_bars = max(6, int(math.ceil((x_latest - self.margin_left) / max(1.0, bar_step))) + 1)
        vis_slice = display_candles[-min(len(display_candles), on_screen_bars):]
        highs = [float(c["high"]) for c in vis_slice]
        lows = [float(c["low"]) for c in vis_slice]
        if self.view_offset == 0:
            if self.live_bid > 0:
                highs.append(self.live_bid)
                lows.append(self.live_bid)
            if self.live_ask > 0:
                highs.append(self.live_ask)
                lows.append(self.live_ask)

        raw_min = min(lows)
        raw_max = max(highs)
        candle_span = max(raw_max - raw_min, 1.0)

        # When tracking live price at default Y-zoom, fit nearby nearest BUY ZONE / SELL ZONE & SL cleanly without flattening candles
        if self.show_tabula_var.get() and active_rm and self.view_offset == 0 and abs(self.y_zoom - 1.0) < 0.05:
            rm_atr = max(float(active_rm.get("atr", 0.0) or 0.0), candle_span * 0.12, 1.0)
            mid_v = (raw_min + raw_max) * 0.5
            max_include_dist = max(candle_span * 0.9, rm_atr * 2.5)
            max_span_allowed = max(candle_span * 1.45, rm_atr * 3.0)
            for side_key in ("buy_zones", "sell_zones"):
                zlist = active_rm.get(side_key) or []
                if zlist:
                    z0 = zlist[0]
                    tp = float(z0.get("target_price", 0.0) or 0.0)
                    z_sl = float(z0.get("planned_sl", 0.0) or 0.0)
                    if tp > 0 and abs(tp - mid_v) <= max_include_dist:
                        cand_min = min(raw_min, float(z0.get("zone_low", tp) or tp))
                        cand_max = max(raw_max, float(z0.get("zone_high", tp) or tp))
                        if (cand_max - cand_min) <= max_span_allowed:
                            raw_min, raw_max = cand_min, cand_max
                        if z_sl > 0 and abs(z_sl - tp) <= rm_atr * 2.5:
                            sl_min = min(raw_min, z_sl)
                            sl_max = max(raw_max, z_sl)
                            if (sl_max - sl_min) <= max_span_allowed:
                                raw_min, raw_max = sl_min, sl_max

        if self.show_ai_var.get() and active_ai and str(active_ai.get("bias", "")).upper() in ("BUY", "SELL") and self.view_offset == 0 and abs(self.y_zoom - 1.0) < 0.05:
            ai_ep0 = float(active_ai.get("entry_price", 0.0) or 0.0)
            ai_sl0 = float(active_ai.get("sl_price", 0.0) or 0.0)
            ai_tp0 = float(active_ai.get("tp_price", 0.0) or 0.0)
            max_ai_span = max(candle_span * 1.45, 3.0)
            for lvl in (ai_ep0, ai_sl0, ai_tp0):
                if lvl > 0:
                    c_min = min(raw_min, lvl)
                    c_max = max(raw_max, lvl)
                    if (c_max - c_min) <= max_ai_span:
                        raw_min, raw_max = c_min, c_max

        base_span = max(4.0, (raw_max - raw_min))
        center_p = 0.5 * (raw_min + raw_max) + self.y_pan_price
        half_span = (0.5 * base_span * 1.16) / max(0.35, self.y_zoom)
        target_min_p = center_p - half_span
        target_max_p = center_p + half_span

        # Viewport hysteresis: prevent BUY/SELL zones & candles from wobbling up/down on tiny live ticks
        can_use_lock = (
            not force
            and self.view_offset == 0
            and abs(self.y_zoom - 1.0) < 0.02
            and abs(self.y_pan_price) < 1e-6
            and self._locked_min_p is not None
            and self._locked_max_p is not None
        )
        if can_use_lock:
            locked_span = max(1.0, self._locked_max_p - self._locked_min_p)
            live_min_px = min([float(c["low"]) for c in display_candles[-3:]] + ([self.live_bid] if self.live_bid > 0 else []))
            live_max_px = max([float(c["high"]) for c in display_candles[-3:]] + ([self.live_ask] if self.live_ask > 0 else []))
            inside_safe_band = (
                live_min_px >= (self._locked_min_p + 0.05 * locked_span)
                and live_max_px <= (self._locked_max_p - 0.05 * locked_span)
            )
            span_stable = (
                self._locked_base_span > 0
                and abs(base_span - self._locked_base_span) / self._locked_base_span <= 0.25
            )
            if inside_safe_band and span_stable:
                self.min_p = self._locked_min_p
                self.max_p = self._locked_max_p
            else:
                self.min_p = target_min_p
                self.max_p = target_max_p
                self._locked_min_p = target_min_p
                self._locked_max_p = target_max_p
                self._locked_base_span = base_span
        else:
            self.min_p = target_min_p
            self.max_p = target_max_p
            if self.view_offset == 0 and abs(self.y_zoom - 1.0) < 0.02 and abs(self.y_pan_price) < 1e-6:
                self._locked_min_p = target_min_p
                self._locked_max_p = target_max_p
                self._locked_base_span = base_span

        p_range = max(1.0, self.max_p - self.min_p)
        self.scale_y = self.chart_h / p_range

        # Update top Mathematical Strip HUD
        if hasattr(self, "lbl_math_strip"):
            if active_rm:
                bz0 = (active_rm.get("buy_zones") or [None])[0]
                sz0 = (active_rm.get("sell_zones") or [None])[0]
                vwap_v = float(active_rm.get("vwap", 0.0) or 0.0)
                atr_v = float(active_rm.get("atr", 0.0) or 0.0)
                tr_v = str(active_rm.get("trend_direction", "NEUTRAL"))
                b_txt = f"BUY ZONE ${bz0['target_price']:,.2f} (SL ${bz0['planned_sl']:,.2f})" if bz0 else "BUY ZONE: ---"
                s_txt = f"SELL ZONE ${sz0['target_price']:,.2f} (SL ${sz0['planned_sl']:,.2f})" if sz0 else "SELL ZONE: ---"
                v_txt = f"VWAP ${vwap_v:,.2f}" if vwap_v > 0 else "VWAP ---"
                self.lbl_math_strip.configure(
                    text=f"Trend: {tr_v} | ATR: ${atr_v:,.2f} | {v_txt} | {b_txt} | {s_txt}"
                )
            else:
                self.lbl_math_strip.configure(
                    text="Math Roadmap: Scanning BUY ZONE, SELL ZONE & SL..."
                )

        time_axis_y = self.margin_top + self.chart_h
        y_top_limit = self.margin_top + 11.0
        y_bot_limit = time_axis_y - 11.0
        chart_right = self.canvas_w - self.margin_right

        # 3. Horizontal Grid & Right Price Scale (7 Clean Levels + TradingView Axis Dividers)
        for i in range(7):
            frac = i / 6.0
            grid_p = self.min_p + (frac * p_range)
            y_g = self.margin_top + (self.max_p - grid_p) * self.scale_y
            self.canvas.create_line(
                self.margin_left, y_g, chart_right, y_g,
                fill="#172033", dash=(2, 5), width=1
            )
            self.canvas.create_text(
                chart_right + 6, y_g,
                text=f"${grid_p:,.2f}",
                fill=theme.TEXT_SECONDARY,
                font=(theme.MONO_FONT, 8),
                anchor="w",
            )

        # TradingView-style Right Price Axis & Bottom Time Axis dividers
        self.canvas.create_line(chart_right, self.margin_top, chart_right, time_axis_y, fill=theme.BORDER_COLOR, width=1)
        self.canvas.create_line(self.margin_left, time_axis_y, chart_right, time_axis_y, fill=theme.BORDER_COLOR, width=1)

        # 4. Ultra-subtle Zone & Wall Bands BEHIND Candlesticks (so candlesticks pop clearly!)
        if self.show_tabula_var.get() and active_rm:
            for side_key, fill_tint, edge_col, dash_pat in (
                ("buy_zones", "#051A14", "#0D9488", (5, 4)),
                ("sell_zones", "#1A0810", "#E11D48", (5, 4)),
            ):
                for idx_z, z in enumerate((active_rm.get(side_key) or [])[:2]):
                    tp = float(z.get("target_price", 0.0) or 0.0)
                    z_lo = float(z.get("zone_low", tp) or tp)
                    z_hi = float(z.get("zone_high", tp) or tp)
                    if z_hi < self.min_p or z_lo > self.max_p:
                        continue
                    y_lo = min(self.margin_top + self.chart_h, max(self.margin_top, self.margin_top + (self.max_p - z_lo) * self.scale_y))
                    y_hi = min(self.margin_top + self.chart_h, max(self.margin_top, self.margin_top + (self.max_p - z_hi) * self.scale_y))
                    self.canvas.create_rectangle(
                        self.margin_left, min(y_hi, y_lo), chart_right, max(y_hi, y_lo),
                        fill=fill_tint, outline=edge_col if idx_z == 0 else "", width=1,
                    )
                    if self.min_p <= tp <= self.max_p:
                        y_tp = self.margin_top + (self.max_p - tp) * self.scale_y
                        self.canvas.create_line(
                            self.margin_left, y_tp, chart_right, y_tp,
                            fill=edge_col, dash=dash_pat, width=2 if idx_z == 0 else 1,
                        )
                    if idx_z == 0:
                        for lvl, lcol, ldash in (
                            (float(z.get("planned_sl", 0.0) or 0.0), "#F59E0B", (5, 3)),
                            (float(z.get("planned_tp", 0.0) or 0.0), "#38BDF8", (3, 3)),
                        ):
                            if self.min_p <= lvl <= self.max_p:
                                yl = self.margin_top + (self.max_p - lvl) * self.scale_y
                                self.canvas.create_line(self.margin_left, yl, chart_right, yl, fill=lcol, dash=ldash, width=1)

            vwap_p = float(active_rm.get("vwap", 0.0) or 0.0)
            if vwap_p > 0 and self.min_p <= vwap_p <= self.max_p:
                y_vw = self.margin_top + (self.max_p - vwap_p) * self.scale_y
                self.canvas.create_line(self.margin_left, y_vw, chart_right, y_vw, fill="#A78BFA", dash=(4, 4), width=1)

        # Subtle Whale Wall Tinted Strips BEHIND Candles
        wall_band_half = max((active_rm.get("atr", 0.0) if active_rm else 0.0) * 0.08, p_range * 0.008)
        if self.show_walls_var.get():
            for wlist, tint_fill, line_col in (
                (self.bid_walls[:2], "#071C18", "#10B981"),
                (self.ask_walls[:2], "#1D0911", "#EF4444"),
            ):
                for idx_w, w in enumerate(wlist):
                    wp = float(w.get("price", 0.0) or 0.0)
                    if self.min_p <= wp <= self.max_p:
                        y_hi = max(self.margin_top, self.margin_top + (self.max_p - (wp + wall_band_half)) * self.scale_y)
                        y_lo = min(self.margin_top + self.chart_h, self.margin_top + (self.max_p - (wp - wall_band_half)) * self.scale_y)
                        y_w = self.margin_top + (self.max_p - wp) * self.scale_y
                        self.canvas.create_rectangle(self.margin_left, y_hi, chart_right, y_lo, fill=tint_fill, outline="")
                        self.canvas.create_line(
                            self.margin_left, y_w, chart_right, y_w,
                            fill=line_col, dash=(4, 3), width=2 if idx_w == 0 else 1,
                        )

        if self.show_liq_var.get() and self.liq_zones:
            for z in self.liq_zones:
                if z.get("leverage_tier") in ("100x", "50x"):
                    cp = z.get("center_price", 0.0)
                    if self.min_p <= cp <= self.max_p:
                        y_cp = self.margin_top + (self.max_p - cp) * self.scale_y
                        z_col = "#F59E0B" if "LONG" in z.get("zone_type", "") else "#EC4899"
                        self.canvas.create_line(self.margin_left, y_cp, chart_right, y_cp, fill=z_col, dash=(2, 5), width=1)

        # Light TradingView-Style Long/Short Position Tool BEHIND Candlesticks (Soft Green TP + Soft Red SL)
        tv_box_bounds = None
        if self.show_ai_var.get() and active_ai and str(active_ai.get("bias", "")).upper() in ("BUY", "SELL"):
            ai_ep_b = float(active_ai.get("entry_price", 0.0) or 0.0)
            ai_sl_b = float(active_ai.get("sl_price", 0.0) or 0.0)
            ai_tp_b = float(active_ai.get("tp_price", 0.0) or 0.0)
            if ai_ep_b > 0 and ai_sl_b > 0 and ai_tp_b > 0:
                x_tv_left = max(self.margin_left + 14.0, x_latest - min(5.0 * bar_step, usable_w * 0.22))
                x_tv_right = chart_right - 4.0
                if x_tv_right - x_tv_left < 85.0:
                    x_tv_left = max(self.margin_left + 14.0, x_tv_right - 85.0)
                tv_box_bounds = (x_tv_left, x_tv_right)

                def _y_tv(px_v: float) -> float:
                    return max(self.margin_top, min(time_axis_y, self.margin_top + (self.max_p - px_v) * self.scale_y))

                # Subtle Green Profit Zone (Entry <-> TP) — lets candlesticks remain crystal clear
                tp_lo, tp_hi = min(ai_ep_b, ai_tp_b), max(ai_ep_b, ai_tp_b)
                if tp_hi >= self.min_p and tp_lo <= self.max_p:
                    y1, y2 = _y_tv(tp_hi), _y_tv(tp_lo)
                    if abs(y2 - y1) >= 1.0:
                        self.canvas.create_rectangle(x_tv_left, y1, x_tv_right, y2, fill="#061E18", outline="")

                # Subtle Red Stop-Loss Zone (Entry <-> SL)
                sl_lo, sl_hi = min(ai_ep_b, ai_sl_b), max(ai_ep_b, ai_sl_b)
                if sl_hi >= self.min_p and sl_lo <= self.max_p:
                    y1, y2 = _y_tv(sl_hi), _y_tv(sl_lo)
                    if abs(y2 - y1) >= 1.0:
                        self.canvas.create_rectangle(x_tv_left, y1, x_tv_right, y2, fill="#1F0B12", outline="")

                # Thin Crisp Entry, Green TP & Red SL Horizon Lines
                if self.min_p <= ai_ep_b <= self.max_p:
                    y_ep_l = self.margin_top + (self.max_p - ai_ep_b) * self.scale_y
                    self.canvas.create_line(x_tv_left, y_ep_l, chart_right, y_ep_l, fill="#94A3B8", width=1)
                if self.min_p <= ai_tp_b <= self.max_p:
                    y_tp_l = self.margin_top + (self.max_p - ai_tp_b) * self.scale_y
                    self.canvas.create_line(x_tv_left, y_tp_l, chart_right, y_tp_l, fill="#22C55E", width=1)
                if self.min_p <= ai_sl_b <= self.max_p:
                    y_sl_l = self.margin_top + (self.max_p - ai_sl_b) * self.scale_y
                    self.canvas.create_line(x_tv_left, y_sl_l, chart_right, y_sl_l, fill="#EF4444", width=1)

        # 5. Draw Candlesticks ON TOP of Zones (Full Height, No Volume Histogram)
        min_label_px = 76.0 if self.active_timeframe == "1h" else 56.0
        time_label_step = max(1, int(math.ceil(min_label_px / max(bar_step, 1.0))))
        for idx, c in enumerate(reversed(display_candles)):
            x_mid = x_latest - (idx * bar_step)
            if x_mid < (self.margin_left + (bar_w / 2.0)):
                break

            op = float(c["open"])
            hi = float(c["high"])
            lo = float(c["low"])
            cl = float(c["close"])

            is_bullish = cl >= op
            col = "#00B074" if is_bullish else "#F6465D"

            y_hi = max(self.margin_top, min(time_axis_y, self.margin_top + (self.max_p - hi) * self.scale_y))
            y_lo = max(self.margin_top, min(time_axis_y, self.margin_top + (self.max_p - lo) * self.scale_y))
            y_op = max(self.margin_top, min(time_axis_y, self.margin_top + (self.max_p - op) * self.scale_y))
            y_cl = max(self.margin_top, min(time_axis_y, self.margin_top + (self.max_p - cl) * self.scale_y))

            if self.min_p <= hi or self.max_p >= lo:
                self.canvas.create_line(x_mid, y_hi, x_mid, y_lo, fill=col, width=1)
                x1 = x_mid - (bar_w / 2.0)
                x2 = x_mid + (bar_w / 2.0)
                body_top = min(y_op, y_cl)
                body_bot = max(y_op, y_cl)
                if (body_bot - body_top) < 1.5:
                    body_bot = body_top + 1.5
                self.canvas.create_rectangle(x1, body_top, x2, body_bot, fill=col, outline=col)

            if idx % time_label_step == 0 or idx == 0:
                ts = c.get("timestamp", 0)
                if ts > 0:
                    t_fmt = "%H:%M" if self.active_timeframe in ("1m", "5m") else "%d %b %H:%M"
                    t_str = time.strftime(t_fmt, time.localtime(ts))
                    self.canvas.create_text(
                        x_mid, time_axis_y + 12,
                        text=t_str,
                        fill=theme.TEXT_MUTED,
                        font=(theme.FONT_FAMILY, 7),
                        anchor="center",
                    )

        # 5a. Big Absorption Zone Circles & Top-Class Rejection Points
        if self.show_abs_var.get():
            self._draw_absorption_bubbles(
                display_candles, x_latest, bar_step, bar_w, chart_right, time_axis_y, active_rm,
                start_idx=start_idx, end_idx=end_idx,
            )
        else:
            self._rendered_bubbles = []
            self._rendered_rejections = []

        # 5b. Draw Executed / Generated Trade Signal Arrows on Candles
        if self.show_signals_var.get() and self.signals:
            for sig in self.signals[-12:]:
                s_px = float(sig.get("price", 0.0) or 0.0)
                s_type = str(sig.get("signal_type", "")).upper()
                s_ts = float(sig.get("timestamp", 0.0) or 0.0)
                if s_px <= 0 or not (self.min_p <= s_px <= self.max_p):
                    continue
                # Snap horizontally to nearest visible bar if timestamp matches
                sig_x = x_latest
                if s_ts > 0:
                    best_i = min(
                        range(len(display_candles)),
                        key=lambda i: abs(float(display_candles[i].get("timestamp", 0.0)) - s_ts),
                    )
                    bars_from_right = (len(display_candles) - 1) - best_i
                    sig_x = x_latest - (bars_from_right * bar_step)
                if self.margin_left <= sig_x <= chart_right:
                    ys = self.margin_top + (self.max_p - s_px) * self.scale_y
                    if s_type == "BUY":
                        self.canvas.create_text(sig_x, min(y_bot_limit, ys + 12), text="▲ BUY", fill="#34D399", font=(theme.FONT_FAMILY, 8, "bold"))
                    elif s_type == "SELL":
                        self.canvas.create_text(sig_x, max(y_top_limit, ys - 12), text="▼ SELL", fill="#FB7185", font=(theme.FONT_FAMILY, 8, "bold"))

        # 6. Non-Overlapping Crisp Pill Labels (BUY ZONE, SELL ZONE, SL, TP, WHALE WALL, VWAP)
        used_left_ys: List[float] = []
        used_right_ys: List[float] = []
        used_axis_ys: List[float] = []
        default_spread = 0.25 if active_asset == "GOLD" else 5.0
        bid_p = self.live_bid if self.live_bid > 0 else float(display_candles[-1]["close"])
        ask_p = self.live_ask if self.live_ask > 0 else (bid_p + (self.live_spread if self.live_spread > 0 else default_spread))
        if self.min_p <= bid_p <= self.max_p:
            y_bid_reserved = max(y_top_limit, min(y_bot_limit, self.margin_top + (self.max_p - bid_p) * self.scale_y))
            used_axis_ys.append(y_bid_reserved)

        if self.show_tabula_var.get() and active_rm:
            off_top: List[str] = []
            off_bot: List[str] = []
            for side_key, tag_short, tag_entry, fg_c, bg_c, bd_c in (
                ("buy_zones", "BUY ZONE", "PLAN BUY ENTRY", "#6EE7B7", "#064E3B", "#10B981"),
                ("sell_zones", "SELL ZONE", "PLAN SELL ENTRY", "#FDA4AF", "#4C0519", "#F43F5E"),
            ):
                for idx_z, z in enumerate((active_rm.get(side_key) or [])[:2]):
                    tp = float(z.get("target_price", 0.0) or 0.0)
                    z_lo = float(z.get("zone_low", tp) or tp)
                    z_hi = float(z.get("zone_high", tp) or tp)
                    z_sl = float(z.get("planned_sl", 0.0) or 0.0)
                    z_tp = float(z.get("planned_tp", 0.0) or 0.0)
                    z_rr = float(z.get("planned_rr", 0.0) or 0.0)
                    conf = float(z.get("combined_confidence", 0.5) or 0.5)
                    ev_r = float(z.get("expected_r", (conf * z_rr) - (1.0 - conf)) or 0.0)
                    src_short = (z.get("sources") or ["ZONE"])[0]
                    if self.min_p <= tp <= self.max_p:
                        y_tp = self.margin_top + (self.max_p - tp) * self.scale_y
                        y_lbl = self._pick_clear_y(y_tp, used_left_ys, y_top_limit, y_bot_limit)
                        side_num = idx_z + 1
                        pill_txt = f"{tag_short} #{side_num} [{tag_entry}] ${tp:,.2f} ({conf*100:.0f}%)"
                        self._draw_pill_label(
                            self.margin_left + 10, y_lbl, pill_txt,
                            fg=fg_c, bg=bg_c, border=bd_c, anchor="w", font_size=7, source_y=y_tp,
                        )
                        self._draw_right_axis_tag(
                            y_tp, f"{tp:,.2f}", bd_c,
                            "#000000" if side_key == "buy_zones" else "#FFFFFF",
                            used_ys=used_axis_ys, y_min=y_top_limit, y_max=y_bot_limit,
                        )

                        if idx_z == 0:
                            sl_lbl = f"SL ({'BUY' if side_key == 'buy_zones' else 'SELL'} #1) ${z_sl:,.2f}"
                            tp_lbl = f"TP ({'BUY' if side_key == 'buy_zones' else 'SELL'} #1) ${z_tp:,.2f}"
                            for lvl, ltxt, lfg, lbg, lbd in (
                                (z_sl, sl_lbl, "#FDE68A", "#451A03", "#F59E0B"),
                                (z_tp, tp_lbl, "#BAE6FD", "#082F49", "#38BDF8"),
                            ):
                                if self.min_p <= lvl <= self.max_p:
                                    yl = self.margin_top + (self.max_p - lvl) * self.scale_y
                                    yl_lbl = self._pick_clear_y(yl, used_left_ys, y_top_limit, y_bot_limit)
                                    self._draw_pill_label(
                                        self.margin_left + 10, yl_lbl, ltxt,
                                        fg=lfg, bg=lbg, border=lbd, anchor="w", font_size=7, source_y=yl,
                                    )
                                    self._draw_right_axis_tag(
                                        yl, f"SL {lvl:,.2f}" if "SL" in ltxt else f"TP {lvl:,.2f}", lbd, "#000000",
                                        used_ys=used_axis_ys, y_min=y_top_limit, y_max=y_bot_limit,
                                    )
                    elif tp > self.max_p:
                        off_top.append(f"▼ {tag_short} #{idx_z+1} [{tag_entry}] ${tp:,.2f}")
                    elif tp > 0 and tp < self.min_p:
                        off_bot.append(f"▲ {tag_short} #{idx_z+1} [{tag_entry}] ${tp:,.2f}")

            if off_top:
                y_ot = self._pick_clear_y(self.margin_top + 12, used_left_ys, y_top_limit, y_bot_limit)
                self._draw_pill_label(
                    self.margin_left + 10, y_ot, "  |  ".join(off_top[:2]),
                    fg="#FDA4AF", bg="#3B0A18", border="#F43F5E", anchor="w", font_size=7,
                )
            if off_bot:
                y_ob = self._pick_clear_y(self.margin_top + self.chart_h - 12, used_left_ys, y_top_limit, y_bot_limit)
                self._draw_pill_label(
                    self.margin_left + 10, y_ob, "  |  ".join(off_bot[:2]),
                    fg="#6EE7B7", bg="#063B2C", border="#10B981", anchor="w", font_size=7,
                )

            vwap_p = float(active_rm.get("vwap", 0.0) or 0.0)
            if vwap_p > 0 and self.min_p <= vwap_p <= self.max_p:
                y_vw = self.margin_top + (self.max_p - vwap_p) * self.scale_y
                y_vw_lbl = self._pick_clear_y(y_vw, used_right_ys, y_top_limit, y_bot_limit)
                self._draw_pill_label(
                    chart_right - 10, y_vw_lbl, f"VWAP ${vwap_p:,.2f}",
                    fg="#DDD6FE", bg="#2E1065", border="#A78BFA", anchor="e", font_size=7, source_y=y_vw,
                )

            post_state = active_rm.get("post_entry")
            if isinstance(post_state, dict) and post_state.get("ticket"):
                rec_a = str(post_state.get("recommended_action", "MONITOR_NEUTRAL"))
                p_col = "#10B981" if rec_a == "HOLD_FAVORABLE" else ("#F59E0B" if rec_a in ("LOCK_TIGHT_DEFENSE", "SHIFT_SL_WAIT") else ("#EF4444" if rec_a == "EARLY_DEFENSIVE_EXIT" else "#38BDF8"))
                y_pe = self._pick_clear_y(self.margin_top + 12, used_right_ys, y_top_limit, y_bot_limit)
                self._draw_pill_label(
                    chart_right - 10, y_pe,
                    f"🛡 #{post_state['ticket']} {rec_a} (Thesis {post_state.get('thesis_score', 0):+.2f})",
                    fg=p_col, bg="#0F172A", border=p_col, anchor="e", font_size=8,
                )

        if self.show_walls_var.get():
            for wlist, w_tag, fg_c, bg_c, bd_c in (
                (self.bid_walls[:2], "BID WALL", "#6EE7B7", "#063B2C", "#10B981"),
                (self.ask_walls[:2], "ASK WALL", "#FCA5A5", "#450A0A", "#EF4444"),
            ):
                for idx_w, w in enumerate(wlist):
                    wp = float(w.get("price", 0.0) or 0.0)
                    wn = float(w.get("notional", 0.0) or 0.0)
                    if self.min_p <= wp <= self.max_p:
                        y_w = self.margin_top + (self.max_p - wp) * self.scale_y
                        y_wl = self._pick_clear_y(y_w, used_right_ys, y_top_limit, y_bot_limit)
                        w_txt = f"{w_tag} #{idx_w+1} ${wp:,.2f}" + (f" (${wn/1000.0:.0f}k)" if wn >= 1000 else "")
                        self._draw_pill_label(
                            chart_right - 10, y_wl, w_txt,
                            fg=fg_c, bg=bg_c, border=bd_c, anchor="e", font_size=7, source_y=y_w,
                        )

        if self.show_liq_var.get() and self.liq_zones:
            for z in self.liq_zones:
                if z.get("leverage_tier") in ("100x", "50x"):
                    cp = z.get("center_price", 0.0)
                    if self.min_p <= cp <= self.max_p:
                        y_cp = self.margin_top + (self.max_p - cp) * self.scale_y
                        z_col = "#F59E0B" if "LONG" in z.get("zone_type", "") else "#EC4899"
                        y_zl = self._pick_clear_y(y_cp, used_right_ys, y_top_limit, y_bot_limit)
                        self._draw_pill_label(
                            chart_right - 10, y_zl, f"{z.get('leverage_tier')} Liq ${cp:,.2f}",
                            fg=z_col, bg="#1E1B4B", border=z_col, anchor="e", font_size=7, source_y=y_cp,
                        )

        if self.show_ai_var.get() and active_ai:
            ai_bias = str(active_ai.get("bias", "WAIT")).upper()
            ai_conf = float(active_ai.get("confidence", 0.0) or 0.0)
            ai_name = str(active_ai.get("provider_name", "AI"))
            ai_ep = float(active_ai.get("entry_price", 0.0) or 0.0)
            ai_sl = float(active_ai.get("sl_price", 0.0) or 0.0)
            ai_tp = float(active_ai.get("tp_price", 0.0) or 0.0)
            ai_grade = str(active_ai.get("setup_grade", "") or "")
            ai_stype = str(active_ai.get("setup_type", "") or "")
            ai_rr = float(active_ai.get("rr_ratio", 0.0) or 0.0)
            if ai_rr <= 0 and ai_ep > 0 and ai_sl > 0 and ai_tp > 0 and abs(ai_ep - ai_sl) > 1e-6:
                ai_rr = abs(ai_tp - ai_ep) / abs(ai_ep - ai_sl)
            sl_pts = abs(ai_ep - ai_sl) if (ai_ep > 0 and ai_sl > 0) else 0.0
            tp_pts = abs(ai_tp - ai_ep) if (ai_ep > 0 and ai_tp > 0) else 0.0

            ai_col = "#22C55E" if ai_bias == "BUY" else ("#EF4444" if ai_bias == "SELL" else "#A855F7")
            ai_bg = "#064E3B" if ai_bias == "BUY" else ("#4C0519" if ai_bias == "SELL" else "#2E1065")

            if ai_bias not in ("BUY", "SELL"):
                y_ai_wait = self._pick_clear_y(self.margin_top + 14, used_right_ys, y_top_limit, y_bot_limit)
                self._draw_pill_label(
                    chart_right - 10, y_ai_wait,
                    f"🤖 {ai_name}: WAIT ({ai_conf*100:.0f}%)",
                    fg="#E9D5FF", bg="#1E1038", border="#7C3AED", anchor="e", font_size=7,
                )
            else:
                drew_ai_ep = False
                ai_off_top: List[str] = []
                ai_off_bot: List[str] = []
                rr_s = f" {ai_rr:.1f}R" if ai_rr > 0 else ""
                tp_tag = f"AI TP ${ai_tp:,.2f}{rr_s}"
                sl_tag = f"AI SL ${ai_sl:,.2f}"
                ep_tag = f"🤖 {ai_name}: {ai_bias} {ai_conf*100:.0f}% ${ai_ep:,.2f}"

                for px_lvl, tag_txt, short_tag, fg_p, lc, bgc, axis_lbl, axis_fg in (
                    (ai_ep, ep_tag, f"AI {ai_bias} ${ai_ep:,.2f}", "#FFFFFF", "#38BDF8", ai_bg, f"AI {ai_ep:,.2f}", "#FFFFFF"),
                    (ai_tp, tp_tag, f"AI TP ${ai_tp:,.2f}", "#DCFCE7", "#22C55E", "#0C2D22", "AI TP", "#000000"),
                    (ai_sl, sl_tag, f"AI SL ${ai_sl:,.2f}", "#FEE2E2", "#EF4444", "#3B0D14", "AI SL", "#FFFFFF"),
                ):
                    if px_lvl <= 0:
                        continue
                    if self.min_p <= px_lvl <= self.max_p:
                        if px_lvl == ai_ep:
                            drew_ai_ep = True
                        y_ai = self.margin_top + (self.max_p - px_lvl) * self.scale_y
                        if not tv_box_bounds:
                            self.canvas.create_line(self.margin_left, y_ai, chart_right, y_ai, fill=lc, dash=(7, 3), width=2 if px_lvl == ai_ep else 1)
                        y_al = self._pick_clear_y(y_ai, used_right_ys, y_top_limit, y_bot_limit)
                        self._draw_pill_label(
                            chart_right - 10, y_al, tag_txt, fg=fg_p, bg=bgc, border=lc, anchor="e",
                            font_size=8 if px_lvl == ai_ep else 7, source_y=y_ai,
                        )
                        self._draw_right_axis_tag(
                            y_ai, axis_lbl, lc, axis_fg,
                            used_ys=used_axis_ys, y_min=y_top_limit, y_max=y_bot_limit,
                        )
                    elif px_lvl > self.max_p:
                        ai_off_top.append(short_tag)
                    else:
                        ai_off_bot.append(short_tag)

                if not drew_ai_ep:
                    y_ai_hdr = self._pick_clear_y(self.margin_top + 14, used_right_ys, y_top_limit, y_bot_limit)
                    self._draw_pill_label(
                        chart_right - 10, y_ai_hdr, f"🤖 {ai_name}: {ai_bias} {ai_conf*100:.0f}%",
                        fg="#FFFFFF", bg=ai_bg, border=ai_col, anchor="e", font_size=8,
                    )
                if ai_off_top:
                    y_at = self._pick_clear_y(self.margin_top + 12, used_right_ys, y_top_limit, y_bot_limit)
                    self._draw_pill_label(
                        chart_right - 10, y_at, f"▲ {' | '.join(ai_off_top)}",
                        fg="#DCFCE7", bg="#14532D", border="#22C55E", anchor="e", font_size=7,
                    )
                if ai_off_bot:
                    y_ab = self._pick_clear_y(self.margin_top + self.chart_h - 12, used_right_ys, y_top_limit, y_bot_limit)
                    self._draw_pill_label(
                        chart_right - 10, y_ab, f"▼ {' | '.join(ai_off_bot)}",
                        fg="#FEE2E2", bg="#7F1D1D", border="#EF4444", anchor="e", font_size=7,
                    )

        # 7. Exness Live Dual Bid/Ask Lines & Right Badges
        if self.min_p <= bid_p <= self.max_p:
            y_bid = self.margin_top + (self.max_p - bid_p) * self.scale_y
            self.canvas.create_line(self.margin_left, y_bid, chart_right, y_bid, fill=theme.ACCENT_CYAN, dash=(3, 3), width=1)
            self._draw_right_axis_tag(y_bid, f"{bid_p:,.2f}", theme.ACCENT_CYAN, "#000000")

        if self.min_p <= ask_p <= self.max_p:
            y_ask = self.margin_top + (self.max_p - ask_p) * self.scale_y
            self.canvas.create_line(self.margin_left, y_ask, chart_right, y_ask, fill="#F6465D", dash=(3, 3), width=1)
            self._draw_right_axis_tag(
                y_ask, f"{ask_p:,.2f}", "#F6465D", "#FFFFFF",
                used_ys=used_axis_ys, y_min=y_top_limit, y_max=y_bot_limit,
            )

        # Preserve active hover crosshair across background price redraws (zero flicker)
        if self._crosshair_xy is not None:
            self._draw_crosshair(*self._crosshair_xy)

    def _detect_candle_absorptions_and_rejections(
        self,
        display_candles: List[Dict[str, Any]],
        active_rm: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Delegate to shared zero-lag institutional Absorption & Top-Class Rejection engine."""
        atr_est = float((active_rm or {}).get("atr", 0.0) or 0.0)
        buy_lvls = [float(w.get("price", 0.0) or 0.0) for w in self.bid_walls[:3]] + [
            float(z.get("target_price", 0.0) or 0.0) for z in ((active_rm or {}).get("buy_zones") or [])[:2]
        ]
        sell_lvls = [float(w.get("price", 0.0) or 0.0) for w in self.ask_walls[:3]] + [
            float(z.get("target_price", 0.0) or 0.0) for z in ((active_rm or {}).get("sell_zones") or [])[:2]
        ]
        hm = self._latest_hyper_math or {}
        live_kyle = float(hm.get("kyle_lambda_ratio", 1.0) or 1.0) if hm else None
        live_refills = int(hm.get("iceberg_refills", 0) or 0)
        return detect_candle_absorption_and_rejection(
            display_candles,
            atr=atr_est,
            buy_levels=buy_lvls,
            sell_levels=sell_lvls,
            live_kyle_ratio=live_kyle,
            live_iceberg_refills=live_refills,
            max_bubbles=8,
            max_rejections=5,
        )

    def _detect_candle_absorptions(
        self,
        display_candles: List[Dict[str, Any]],
        active_rm: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Backward-compatible wrapper returning detected Big Absorption bubbles."""
        bubbles, _ = self._detect_candle_absorptions_and_rejections(display_candles, active_rm=active_rm)
        return bubbles

    @staticmethod
    def _pick_clear_marker_y(
        cx: float,
        target_y: float,
        placed: List[Tuple[float, float]],
        y_min: float,
        y_max: float,
        x_thresh: float = 115.0,
        y_sep: float = 18.0,
    ) -> float:
        """Avoid overlapping centered chart marker pills near identical (x, y) coordinates."""
        clamped = max(y_min, min(y_max, target_y))
        nearby_ys = [py for px, py in placed if abs(px - cx) < x_thresh]
        if not nearby_ys:
            placed.append((cx, clamped))
            return clamped
        for step in (0.0, -y_sep, y_sep, -2 * y_sep, 2 * y_sep, -3 * y_sep, 3 * y_sep):
            cand = max(y_min, min(y_max, clamped + step))
            if all(abs(cand - py) >= (y_sep - 2.0) for py in nearby_ys):
                placed.append((cx, cand))
                return cand
        placed.append((cx, clamped))
        return clamped

    def _draw_absorption_bubbles(
        self,
        display_candles: List[Dict[str, Any]],
        x_latest: float,
        bar_step: float,
        bar_w: float,
        chart_right: float,
        time_axis_y: float,
        active_rm: Optional[Dict[str, Any]] = None,
        start_idx: int = 0,
        end_idx: Optional[int] = None,
    ) -> None:
        """Render Big Absorption Circles and Top-Class Rejection Point Beacons."""
        candles_len = len(display_candles)
        if candles_len == 0:
            return

        # Compute baselines over a wider context ending at end_idx so zoom/pan never shifts detections
        eff_end = end_idx if (end_idx is not None and 0 < end_idx <= len(self.candles)) else len(self.candles)
        ctx_start = max(0, eff_end - max(candles_len, 120))
        if self.candles and eff_end >= start_idx + candles_len and ctx_start <= start_idx:
            ctx_candles = self.candles[ctx_start:eff_end]
            idx_offset = start_idx - ctx_start
        else:
            ctx_candles = display_candles
            idx_offset = 0

        raw_detected, raw_rejs = self._detect_candle_absorptions_and_rejections(ctx_candles, active_rm=active_rm)
        detected: List[Dict[str, Any]] = []
        for b in raw_detected:
            rel_i = int(b["bar_idx"]) - idx_offset
            if 0 <= rel_i < candles_len:
                bc = dict(b)
                bc["bar_idx"] = rel_i
                detected.append(bc)

        detected_rejs: List[Dict[str, Any]] = []
        for r in raw_rejs:
            rel_i = int(r["bar_idx"]) - idx_offset
            if 0 <= rel_i < candles_len:
                rc = dict(r)
                rc["bar_idx"] = rel_i
                detected_rejs.append(rc)

        by_key: Dict[Tuple[int, str], Dict[str, Any]] = {(int(b["bar_idx"]), str(b["side"])): b for b in detected}
        tf_secs = {"1m": 60, "5m": 300, "1h": 3600}.get(self.active_timeframe, 60)
        first_ts = float(display_candles[0].get("timestamp", 0.0) or 0.0)
        last_ts = float(display_candles[-1].get("timestamp", 0.0) or 0.0)

        def _snap_bar_idx(ts: float) -> Optional[int]:
            if ts <= 0:
                return candles_len - 1
            if first_ts > 0 and last_ts >= first_ts:
                if ts < (first_ts - tf_secs) or ts > (last_ts + tf_secs):
                    return None
            return min(
                range(candles_len),
                key=lambda i: abs(float(display_candles[i].get("timestamp", 0.0) or 0.0) - ts),
            )

        # Merge live HyperMath / V3 C3 absorption bubbles only when timestamp belongs to visible bars
        for ev in self.absorption_events[-8:]:
            ep = float(ev.get("price", 0.0) or 0.0)
            if ep <= 0 or not (self.min_p <= ep <= self.max_p):
                continue
            best_i = _snap_bar_idx(float(ev.get("timestamp", 0.0) or 0.0))
            if best_i is None:
                continue
            side = str(ev.get("side", "BUY")).upper()
            by_key[(best_i, side)] = {
                "bar_idx": best_i,
                "timestamp": float(ev.get("timestamp", 0.0) or 0.0),
                "price": ep,
                "side": side,
                "score": 6.0 + (float(ev.get("pct", 90.0)) / 25.0),
                "pct": float(ev.get("pct", 95.0)),
                "usd": float(ev.get("usd", 0.0)),
                "kyle_ratio": float(ev.get("kyle_ratio", 1.0) or 1.0),
                "iceberg_refills": int(ev.get("iceberg_refills", 0) or 0),
                "live_v3": True,
            }

        structural_b = sorted([b for b in by_key.values() if not b.get("live_v3")], key=lambda b: b["score"], reverse=True)
        live_b = sorted([b for b in by_key.values() if b.get("live_v3")], key=lambda b: (b.get("timestamp", 0.0), b["score"]), reverse=True)
        merged = (live_b[:2] + structural_b[:6])[:8]
        self._rendered_bubbles = merged
        placed_markers: List[Tuple[float, float]] = []
        lbl_x_min = self.margin_left + 58.0
        lbl_x_max = max(lbl_x_min, chart_right - 58.0)

        # Scale bubble radius dynamically with candlestick bar width (adjusts smoothly when zooming)
        base_r = max(4.5, min(11.0, bar_w * 0.90))
        for rank, b in enumerate(merged):
            px = float(b["price"])
            if not (self.min_p <= px <= self.max_p):
                continue
            bars_from_right = (candles_len - 1) - int(b["bar_idx"])
            cx = x_latest - (bars_from_right * bar_step)
            if cx < self.margin_left + 6.0 or cx > chart_right - 6.0:
                continue
            cy = self.margin_top + (self.max_p - px) * self.scale_y
            if cy < self.margin_top + 6.0 or cy > time_axis_y - 6.0:
                continue

            is_buy = str(b.get("side", "BUY")).upper() == "BUY"
            outer_col = "#10B981" if is_buy else "#F43F5E"
            inner_fill = "#064E3B" if is_buy else "#4C0519"
            core_col = "#6EE7B7" if is_buy else "#FDA4AF"

            strength = min(1.0, max(0.0, (float(b.get("score", 2.0)) - 1.5) / 5.5))
            r_outer = base_r + strength * max(2.0, bar_w * 0.35)
            r_inner = max(3.0, r_outer * 0.58)

            self.canvas.create_oval(
                cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer,
                outline=outer_col, width=2 if b.get("live_v3") or rank < 3 else 1, dash=(3, 2) if not b.get("live_v3") else (),
            )
            self.canvas.create_oval(
                cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner,
                fill=inner_fill, outline=core_col, width=1,
            )
            self.canvas.create_oval(cx - 2.0, cy - 2.0, cx + 2.0, cy + 2.0, fill=core_col, outline="")

            if b.get("live_v3") or rank < 3:
                if float(b.get("usd", 0.0) or 0.0) > 0:
                    b_lbl = f"BIG ABS {'BUY' if is_buy else 'SELL'} ${float(b['usd'])/1000.0:.0f}k"
                elif float(b.get("kyle_ratio", 1.0) or 1.0) <= 0.48:
                    b_lbl = f"ABS {'BUY' if is_buy else 'SELL'} λ={float(b['kyle_ratio']):.2f}"
                else:
                    b_lbl = f"ABS {'BUY' if is_buy else 'SELL'} ({float(b.get('vol_mult', 1.3)):.1f}x)"
                lbl_x = max(lbl_x_min, min(lbl_x_max, cx))
                raw_y = cy + (r_outer + 9.0 if is_buy else -(r_outer + 9.0))
                lbl_y = self._pick_clear_marker_y(lbl_x, raw_y, placed_markers, self.margin_top + 12.0, time_axis_y - 12.0)
                self._draw_pill_label(
                    lbl_x, lbl_y, b_lbl, fg=core_col, bg=inner_fill, border=outer_col, anchor="center", font_size=7, source_y=cy,
                )

        # Merge & render Top-Class Rejection Points (diamond beacon on extreme + ★ REJECT label + structural SL line)
        rej_by_key: Dict[Tuple[int, str], Dict[str, Any]] = {(int(r["bar_idx"]), str(r["side"])): r for r in detected_rejs}
        for ev in self.rejection_events[-6:]:
            ep = float(ev.get("extreme_price", 0.0) or ev.get("price", 0.0) or 0.0)
            if ep <= 0 or not (self.min_p <= ep <= self.max_p):
                continue
            best_i = _snap_bar_idx(float(ev.get("timestamp", 0.0) or 0.0))
            if best_i is None:
                continue
            side = str(ev.get("side", "SELL")).upper()
            rej_by_key[(best_i, side)] = {
                "bar_idx": best_i,
                "timestamp": float(ev.get("timestamp", 0.0) or 0.0),
                "side": side,
                "extreme_price": ep,
                "structural_sl": float(ev.get("structural_sl", 0.0) or 0.0),
                "score": float(ev.get("score", 0.72)),
                "kyle_ratio": float(ev.get("kyle_ratio", 1.0)),
                "vol_mult": float(ev.get("vol_mult", 1.0)),
                "is_live": True,
            }

        structural_rj = sorted([r for r in rej_by_key.values() if not r.get("is_live")], key=lambda r: r.get("score", 0.0), reverse=True)
        live_rj = sorted([r for r in rej_by_key.values() if r.get("is_live")], key=lambda r: (r.get("timestamp", 0.0), r.get("score", 0.0)), reverse=True)
        merged_rejs = (live_rj[:2] + structural_rj[:4])[:5]
        self._rendered_rejections = merged_rejs
        for rank, r in enumerate(merged_rejs):
            ep = float(r.get("extreme_price", 0.0) or 0.0)
            if not (self.min_p <= ep <= self.max_p):
                continue
            bars_from_right = (candles_len - 1) - int(r["bar_idx"])
            cx = x_latest - (bars_from_right * bar_step)
            if cx < self.margin_left + 8.0 or cx > chart_right - 8.0:
                continue
            cy = self.margin_top + (self.max_p - ep) * self.scale_y
            if cy < self.margin_top + 6.0 or cy > time_axis_y - 6.0:
                continue

            is_sell = str(r.get("side", "SELL")).upper() == "SELL"
            fg_c = "#FDE047" if is_sell else "#67E8F9"
            bd_c = "#F43F5E" if is_sell else "#10B981"
            bg_c = "#881337" if is_sell else "#065F46"

            # Diamond beacon pinned cleanly at the swept rejection tip
            d_r = max(4.0, min(7.0, bar_w * 0.55))
            self.canvas.create_polygon(
                cx, cy - d_r, cx + d_r, cy, cx, cy + d_r, cx - d_r, cy,
                fill=fg_c, outline=bd_c, width=2,
            )

            # Structural SL marker tick just outside the top rejection wick on strongest/live rejections
            sl_px = float(r.get("structural_sl", 0.0) or 0.0)
            if (rank < 2 or r.get("is_live")) and sl_px > 0 and self.min_p <= sl_px <= self.max_p:
                y_sl = self.margin_top + (self.max_p - sl_px) * self.scale_y
                if self.margin_top + 4.0 <= y_sl <= time_axis_y - 4.0:
                    w_half = max(12.0, bar_step * 1.1)
                    self.canvas.create_line(cx - w_half, y_sl, cx + w_half, y_sl, fill="#F59E0B", width=1, dash=(2, 2))

            if rank < 3 or r.get("is_live"):
                pct_sc = int(round(float(r.get("score", 0.7)) * 100.0))
                r_lbl = f"★ REJECT {'SELL' if is_sell else 'BUY'} {pct_sc}%"
                lbl_x = max(lbl_x_min, min(lbl_x_max, cx))
                raw_y = cy - (d_r + 11.0) if is_sell else cy + (d_r + 11.0)
                lbl_y = self._pick_clear_marker_y(lbl_x, raw_y, placed_markers, self.margin_top + 11.0, time_axis_y - 11.0)
                self._draw_pill_label(
                    lbl_x, lbl_y, r_lbl, fg=fg_c, bg=bg_c, border=bd_c, anchor="center", font_size=7, source_y=cy,
                )

    def _draw_crosshair(self, mx: float, my: float) -> None:
        if not self._render_display_candles:
            return
        if mx < self.margin_left or mx > (self.canvas_w - self.margin_right) or my < self.margin_top or my > (self.margin_top + self.chart_h):
            self.canvas.delete("crosshair")
            return

        hovered_p = self.max_p - ((my - self.margin_top) / max(0.0001, self.scale_y))
        self.canvas.delete("crosshair")

        chart_right = self.canvas_w - self.margin_right
        time_axis_y = self.margin_top + self.chart_h
        self.canvas.create_line(self.margin_left, my, chart_right, my, fill="#64748B", dash=(2, 2), tags="crosshair")
        self.canvas.create_rectangle(chart_right + 2, my - 8, self.canvas_w - 4, my + 8, fill=theme.BG_CARD, outline=theme.BORDER_HIGHLIGHT, tags="crosshair")
        self.canvas.create_text(chart_right + 5, my, text=f"${hovered_p:,.2f}", fill=theme.TEXT_PRIMARY, font=(theme.MONO_FONT, 8), anchor="w", tags="crosshair")
        self.canvas.create_line(mx, self.margin_top, mx, time_axis_y, fill="#64748B", dash=(2, 2), tags="crosshair")

        bar_step = max(1.0, self._render_bar_step)
        steps_back = int(round((self._render_x_latest - mx) / bar_step))
        disp = self._render_display_candles
        if 0 <= steps_back < len(disp):
            bar_idx = len(disp) - 1 - steps_back
            c = disp[bar_idx]
            op = float(c["open"])
            hi = float(c["high"])
            lo = float(c["low"])
            cl = float(c["close"])
            v = float(c.get("volume", 0.0) or 0.0)
            chg = ((cl - op) / op) * 100.0 if op > 0 else 0.0
            sign = "+" if chg >= 0 else ""
            t_str = time.strftime("%d %b %H:%M", time.localtime(c.get("timestamp", 0)))
            extra = ""
            m_rej = next((r for r in self._rendered_rejections if int(r.get("bar_idx", -1)) == bar_idx), None)
            m_bub = next((b for b in self._rendered_bubbles if int(b.get("bar_idx", -1)) == bar_idx), None)
            if m_rej:
                extra += f"  |  ★ REJECT {m_rej['side']} {int(round(m_rej['score']*100))}% (λ={m_rej.get('kyle_ratio', 1.0):.2f})"
            elif m_bub:
                extra += f"  |  ABS {m_bub['side']} ({m_bub.get('vol_mult', 1.0):.1f}x, λ={m_bub.get('kyle_ratio', 1.0):.2f})"
            self.lbl_snap_ohlc.configure(
                text=f"[{t_str}]  O: {op:,.2f}  H: {hi:,.2f}  L: {lo:,.2f}  C: {cl:,.2f}  ({sign}{chg:.2f}%)  Vol: {v:,.0f}{extra}"
            )

    def _on_mouse_move(self, event) -> None:
        """TradingView-style interactive axis cursor hints, crosshair & OHLC readout."""
        mx = float(event.x)
        my = float(event.y)
        chart_right = self.canvas_w - self.margin_right
        time_axis_y = self.margin_top + self.chart_h

        if mx >= chart_right:
            self.canvas.configure(cursor="sb_v_double_arrow")
            self._crosshair_xy = None
            self.canvas.delete("crosshair")
            return
        if my >= time_axis_y:
            self.canvas.configure(cursor="sb_h_double_arrow")
            self._crosshair_xy = None
            self.canvas.delete("crosshair")
            return

        self.canvas.configure(cursor="crosshair")
        if not self.candles:
            return
        self._crosshair_xy = (mx, my)
        self._draw_crosshair(mx, my)

    def _on_mouse_leave(self, _event) -> None:
        self._crosshair_xy = None
        self.canvas.delete("crosshair")
