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
import time
import tkinter as tk
from typing import Dict, List, Any, Optional, Tuple
import customtkinter as ctk

from config.settings import AppSettings
import gui.theme as theme


class ChartTab(ctk.CTkFrame):
    """
    Exness MT5 Professional Live Candlestick Terminal.
    """

    TIMEFRAMES = ["1m", "5m", "1h"]

    def __init__(self, parent, settings: AppSettings, engine=None, **kwargs):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.settings = settings
        self.engine = engine

        # Active state
        self.active_timeframe: str = "1m"  # Default 1M as requested by user
        self.symbol: str = self.settings.exchange.mt5_symbol or "BTCUSDm"
        self.candles: List[Dict[str, Any]] = []

        # Live Exness Ticks & Spread
        self.live_bid: float = 0.0
        self.live_ask: float = 0.0
        self.live_spread: float = 0.0

        # Institutional Overlays
        self.bid_walls: List[Dict[str, Any]] = []
        self.ask_walls: List[Dict[str, Any]] = []
        self.liq_zones: List[Dict[str, Any]] = []
        self.signals: List[Dict[str, Any]] = []

        # Viewport Dimensions & Coordinate Scaling
        self.canvas_w: float = 960.0
        self.canvas_h: float = 560.0
        self.margin_right: float = 85.0
        self.margin_left: float = 15.0
        self.margin_top: float = 25.0
        self.vol_h: float = 75.0
        self.chart_h: float = 380.0
        self.min_p: float = 0.0
        self.max_p: float = 1.0
        self.scale_y: float = 1.0

        # Toggles
        self.show_walls_var = tk.BooleanVar(value=True)
        self.show_liq_var = tk.BooleanVar(value=True)
        self.show_signals_var = tk.BooleanVar(value=True)

        # UI references
        self.tf_buttons: Dict[str, ctk.CTkButton] = {}
        self.asset_buttons: Dict[str, ctk.CTkButton] = {}
        self._last_rate_poll: float = 0.0

        self._build_ui()

        # Initial fetch directly from Exness MT5
        self.fetch_exness_candles()

        # Recurring background poll for live Exness ticks and auto candle advances
        self._poll_exness_live()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # -------------------------------------------------------------
        # Row 0: Top Header Control Bar (Symbol, Exness Ticker, 1M/5M/1H)
        # -------------------------------------------------------------
        top_bar = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        top_bar.grid(row=0, column=0, padx=12, pady=(10, 6), sticky="ew")

        # 1. Left: Asset Toggle (BTC / GOLD), Broker Badge & Symbol
        left_info = ctk.CTkFrame(top_bar, fg_color="transparent")
        left_info.pack(side="left", padx=10, pady=6)

        # Asset Selector Buttons (BTC vs GOLD)
        asset_frame = ctk.CTkFrame(left_info, fg_color=theme.BG_INPUT, corner_radius=6)
        asset_frame.pack(side="left", padx=(0, 10))

        is_gold_initial = "XAU" in self.symbol.upper() or "GOLD" in self.symbol.upper()

        self.btn_asset_btc = ctk.CTkButton(
            asset_frame,
            text="₿ BTC",
            width=54,
            height=26,
            corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color=theme.ACCENT_CYAN if not is_gold_initial else "transparent",
            text_color="#000000" if not is_gold_initial else theme.TEXT_SECONDARY,
            hover_color=theme.ACCENT_CYAN_HOVER,
            command=lambda: self.set_symbol("BTCUSDm"),
        )
        self.btn_asset_btc.pack(side="left", padx=2, pady=2)
        self.asset_buttons["BTC"] = self.btn_asset_btc

        self.btn_asset_gold = ctk.CTkButton(
            asset_frame,
            text="👑 GOLD",
            width=64,
            height=26,
            corner_radius=4,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color="#F59E0B" if is_gold_initial else "transparent",
            text_color="#000000" if is_gold_initial else theme.TEXT_SECONDARY,
            hover_color="#D97706",
            command=lambda: self.set_symbol("XAUUSDm"),
        )
        self.btn_asset_gold.pack(side="left", padx=2, pady=2)
        self.asset_buttons["GOLD"] = self.btn_asset_gold

        self.lbl_broker_badge = ctk.CTkLabel(
            left_info,
            text="EXNESS MT5",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color="#F59E0B",
            text_color="#000000",
            corner_radius=4,
            width=78,
            height=22,
        )
        self.lbl_broker_badge.pack(side="left", padx=(0, 8))

        self.lbl_symbol_name = ctk.CTkLabel(
            left_info,
            text=self.symbol,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=15, weight="bold"),
            text_color="#F59E0B" if is_gold_initial else theme.ACCENT_CYAN,
        )
        self.lbl_symbol_name.pack(side="left", padx=(0, 10))

        self.lbl_bid_ask = ctk.CTkLabel(
            left_info,
            text="BID: ---.--  |  ASK: ---.--",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=13, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_bid_ask.pack(side="left", padx=(0, 12))

        self.lbl_spread = ctk.CTkLabel(
            left_info,
            text="",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            text_color=theme.TEXT_MUTED,
        )
        self.lbl_spread.pack(side="left")

        # 2. Mid: 3 Interactive Timeframe Buttons (1M, 5M, 1H)
        tf_frame = ctk.CTkFrame(top_bar, fg_color=theme.BG_INPUT, corner_radius=6)
        tf_frame.pack(side="left", padx=15, pady=5)

        for tf in ["1m", "5m", "1h"]:
            label = tf.upper()
            btn = ctk.CTkButton(
                tf_frame,
                text=label,
                width=46,
                height=26,
                corner_radius=4,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
                fg_color=theme.ACCENT_CYAN if tf == self.active_timeframe else "transparent",
                text_color="#000000" if tf == self.active_timeframe else theme.TEXT_SECONDARY,
                hover_color=theme.ACCENT_CYAN_HOVER,
                command=lambda t=tf: self.set_timeframe(t),
            )
            btn.pack(side="left", padx=2, pady=2)
            self.tf_buttons[tf] = btn

        # 3. Right: Overlays & Refresh
        right_ctrls = ctk.CTkFrame(top_bar, fg_color="transparent")
        right_ctrls.pack(side="right", padx=10, pady=6)

        ctk.CTkCheckBox(
            right_ctrls,
            text="Whale Walls",
            variable=self.show_walls_var,
            font=ctk.CTkFont(size=11),
            text_color=theme.TEXT_PRIMARY,
            fg_color=theme.ACCENT_CYAN,
            hover_color=theme.ACCENT_CYAN_HOVER,
            command=self._render_exness_chart,
            height=20,
        ).pack(side="left", padx=5)

        ctk.CTkCheckBox(
            right_ctrls,
            text="Liq Squeeze",
            variable=self.show_liq_var,
            font=ctk.CTkFont(size=11),
            text_color=theme.TEXT_PRIMARY,
            fg_color=theme.ACCENT_AMBER,
            hover_color="#D97706",
            command=self._render_exness_chart,
            height=20,
        ).pack(side="left", padx=5)

        btn_refresh = ctk.CTkButton(
            right_ctrls,
            text="⟳ Refresh",
            width=70,
            height=26,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=theme.BG_CARD,
            hover_color=theme.HOVER_COLOR,
            text_color=theme.ACCENT_CYAN,
            command=self.fetch_exness_candles,
        )
        btn_refresh.pack(side="left", padx=(6, 0))

        # -------------------------------------------------------------
        # Row 1: Real-Time Candlestick Canvas (Native MT5 / Exness Style)
        # -------------------------------------------------------------
        chart_container = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        chart_container.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="nsew")

        # Sub-header for Snap OHLC readout
        sub_hdr = ctk.CTkFrame(chart_container, fg_color="transparent", height=24)
        sub_hdr.pack(fill="x", padx=12, pady=(4, 0))
        self.lbl_snap_ohlc = ctk.CTkLabel(
            sub_hdr,
            text="Hover over any candle for exact Exness quote data...",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            text_color=theme.TEXT_SECONDARY,
        )
        self.lbl_snap_ohlc.pack(side="left")

        # Native C-Speed Canvas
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

    def set_symbol(self, sym: str) -> None:
        """Switch active charting asset between BTCUSDm and XAUUSDm."""
        is_gold = "XAU" in sym.upper() or "GOLD" in sym.upper()
        resolved_sym = "XAUUSDm" if is_gold else "BTCUSDm"

        self.symbol = resolved_sym
        self.settings.exchange.mt5_symbol = resolved_sym

        # Update settings preset and strategy
        if is_gold:
            self.settings.apply_preset("gold")
            self.settings.exchange.mt5_symbol = "XAUUSDm"
            self.lbl_symbol_name.configure(text=self.symbol, text_color="#F59E0B")
            if "BTC" in self.asset_buttons:
                self.asset_buttons["BTC"].configure(fg_color="transparent", text_color=theme.TEXT_SECONDARY)
            if "GOLD" in self.asset_buttons:
                self.asset_buttons["GOLD"].configure(fg_color="#F59E0B", text_color="#000000")
        else:
            self.settings.apply_preset("btc")
            self.settings.exchange.mt5_symbol = "BTCUSDm"
            self.lbl_symbol_name.configure(text=self.symbol, text_color=theme.ACCENT_CYAN)
            if "BTC" in self.asset_buttons:
                self.asset_buttons["BTC"].configure(fg_color=theme.ACCENT_CYAN, text_color="#000000")
            if "GOLD" in self.asset_buttons:
                self.asset_buttons["GOLD"].configure(fg_color="transparent", text_color=theme.TEXT_SECONDARY)

        # Notify engine if running
        if self.engine:
            self.engine.reload_strategy(self.settings)

        # Clear candles and overlays, then immediately fetch new asset candles
        self.candles = []
        self.bid_walls = []
        self.ask_walls = []
        self.liq_zones = []
        self.signals = []
        self.live_bid = 0.0
        self.live_ask = 0.0
        self.live_spread = 0.0
        self._last_rate_poll = 0.0
        self.lbl_bid_ask.configure(text="BID: ---.--  |  ASK: ---.--")
        self.lbl_spread.configure(text="")
        self.fetch_exness_candles()

    def set_timeframe(self, tf: str) -> None:
        """Switch active timeframe between 1m, 5m, 1h."""
        if tf not in self.TIMEFRAMES:
            return
        self.active_timeframe = tf

        # Update button visual states
        for key, btn in self.tf_buttons.items():
            if key == tf:
                btn.configure(fg_color=theme.ACCENT_CYAN, text_color="#000000")
            else:
                btn.configure(fg_color="transparent", text_color=theme.TEXT_SECONDARY)

        # Immediately fetch Exness candles for newly selected timeframe
        self.fetch_exness_candles()

    def fetch_exness_candles(self) -> None:
        """Fetch candles directly from Exness MetaTrader 5."""
        target_sym = self.symbol
        self.lbl_symbol_name.configure(text=self.symbol)
        if "XAU" in target_sym.upper() or "GOLD" in target_sym.upper():
            self.lbl_symbol_name.configure(text_color="#F59E0B")
        else:
            self.lbl_symbol_name.configure(text_color=theme.ACCENT_CYAN)

        # 1. Try querying Exness MT5 directly via engine
        if self.engine:
            rates = self.engine.get_exness_rates(symbol=target_sym, timeframe=self.active_timeframe, count=80)
            if rates:
                self.candles = rates
                self._render_exness_chart()
                return

        # 2. Direct fallback to MT5ExecutionBridge if engine not yet started
        try:
            from execution.mt5_bridge import MT5ExecutionBridge
            bridge = MT5ExecutionBridge(self.settings.mt5)
            rates = bridge._sync_get_rates(symbol=target_sym, timeframe=self.active_timeframe, count=80)
            if rates:
                self.candles = rates
                self._render_exness_chart()
                return
        except Exception:
            pass

        # 3. If MT5 offline, render current cached candles
        if self.candles:
            self._render_exness_chart()

    def _poll_exness_live(self) -> None:
        """Recurring poll to sync live Exness bid/ask and advance forming candles."""
        try:
            target_sym = self.symbol
            now = time.time()

            # 1. Periodically fetch new candles from Exness MT5 (every 1.5 seconds)
            # This ensures that as soon as 1M / 5M / 1H bar closes, the new candle opens immediately!
            if (now - self._last_rate_poll) >= 1.5:
                self._last_rate_poll = now
                rates = []
                if self.engine:
                    rates = self.engine.get_exness_rates(symbol=target_sym, timeframe=self.active_timeframe, count=80)
                else:
                    try:
                        from execution.mt5_bridge import MT5ExecutionBridge
                        bridge = MT5ExecutionBridge(self.settings.mt5)
                        rates = bridge._sync_get_rates(symbol=target_sym, timeframe=self.active_timeframe, count=80)
                    except Exception:
                        pass

                if rates:
                    if not self.candles:
                        self.candles = rates
                    else:
                        latest_new_ts = rates[-1]["timestamp"]
                        current_latest_ts = self.candles[-1]["timestamp"]
                        if latest_new_ts > current_latest_ts:
                            # A NEW CANDLE HAS OPENED on Exness MT5!
                            self.candles = rates
                        else:
                            # Synchronize latest forming candle from MT5
                            self.candles[-1] = rates[-1]

            # 2. Fetch live bid/ask tick for instant tick updates
            live_data = {}
            if self.engine:
                live_data = self.engine.get_exness_live_tick(target_sym)
            else:
                try:
                    from execution.mt5_bridge import MT5ExecutionBridge
                    bridge = MT5ExecutionBridge(self.settings.mt5)
                    live_data = bridge.get_live_tick(target_sym)
                except Exception:
                    pass

            if live_data:
                bid = live_data.get("bid", 0.0)
                ask = live_data.get("ask", 0.0)
                spread = live_data.get("spread", 0.0)
                if bid > 0 and ask > 0:
                    self.live_bid = bid
                    self.live_ask = ask
                    self.live_spread = spread

                    self.lbl_bid_ask.configure(text=f"BID: ${bid:,.2f}  |  ASK: ${ask:,.2f}")
                    self.lbl_spread.configure(text=f"(Spread: {spread:.2f})")

                    # Update latest forming candle close/high/low in real-time
                    if self.candles:
                        last_c = self.candles[-1]
                        last_c["close"] = bid
                        last_c["high"] = max(last_c["high"], bid)
                        last_c["low"] = min(last_c["low"], bid)

            if self.candles:
                self._render_exness_chart()
        except Exception:
            pass
        finally:
            # Re-schedule poll in 600ms
            self.after(600, self._poll_exness_live)

    def _on_canvas_resize(self, event) -> None:
        if event.width <= 10 or event.height <= 10:
            return
        self.canvas_w = float(event.width)
        self.canvas_h = float(event.height)
        self.vol_h = max(50.0, self.canvas_h * 0.16)
        self.chart_h = max(100.0, self.canvas_h - self.vol_h - 40.0)
        self._render_exness_chart()

    def update_market_data(self, data: Dict[str, Any]) -> None:
        """Receive order book & overlay telemetry."""
        if "bid_walls" in data:
            self.bid_walls = data.get("bid_walls", [])
        if "ask_walls" in data:
            self.ask_walls = data.get("ask_walls", [])

        flow_map = data.get("order_flow_map", {})
        if flow_map:
            self.liq_zones = flow_map.get("liquidation_zones", [])

        # If candles supplied and MT5 hasn't populated yet, use as fallback
        if not self.candles and "candles" in data and data["candles"]:
            self.candles = data["candles"]
            self._render_exness_chart()

    def add_signal(self, sig: Dict[str, Any]) -> None:
        """Record signal to draw arrow on chart."""
        self.signals.append(sig)
        if len(self.signals) > 15:
            self.signals.pop(0)
        self._render_exness_chart()

    def _render_exness_chart(self) -> None:
        """
        Render authentic Exness / MetaTrader 5 Candlestick Chart.
        Right-aligned: Newest candle sits on the right, older candles extend to the left.
        """
        self.canvas.delete("all")

        if not self.candles:
            self.canvas.create_text(
                self.canvas_w / 2.0, self.canvas_h / 2.0,
                text=f"Connecting to Exness MT5 Terminal for {self.symbol} ({self.active_timeframe.upper()})...\nPlease ensure MetaTrader 5 is running.",
                fill=theme.ACCENT_CYAN,
                font=(theme.FONT_FAMILY, 12, "bold"),
                justify="center",
            )
            return

        # 1. Determine Candle Bar Dimensions (Right-Aligned)
        bar_w = 9.0        # Candle body width
        bar_gap = 4.0      # Gap between candles
        bar_step = bar_w + bar_gap
        usable_w = self.canvas_w - self.margin_right - self.margin_left

        max_visible_bars = max(10, int(usable_w / bar_step))
        display_candles = self.candles[-max_visible_bars:]
        n = len(display_candles)
        if n == 0:
            return

        # 2. Calculate Viewport Price Range
        highs = [c["high"] for c in display_candles]
        lows = [c["low"] for c in display_candles]
        if self.live_bid > 0:
            highs.append(self.live_bid)
            lows.append(self.live_bid)
        if self.live_ask > 0:
            highs.append(self.live_ask)
            lows.append(self.live_ask)

        raw_min = min(lows)
        raw_max = max(highs)
        pad = max(4.0, (raw_max - raw_min) * 0.08)
        self.min_p = raw_min - pad
        self.max_p = raw_max + pad
        p_range = max(1.0, self.max_p - self.min_p)
        self.scale_y = self.chart_h / p_range

        vols = [c.get("volume", 0.0) for c in display_candles]
        max_vol = max(vols) if (vols and max(vols) > 0) else 1.0
        vol_bottom = self.margin_top + self.chart_h + 15.0 + self.vol_h

        # 3. Horizontal Grid & Right Price Scale (6 Levels)
        for i in range(6):
            frac = i / 5.0
            grid_p = self.min_p + (frac * p_range)
            y_g = self.margin_top + (self.max_p - grid_p) * self.scale_y

            # Subtle grid line
            self.canvas.create_line(
                self.margin_left, y_g, self.canvas_w - self.margin_right, y_g,
                fill="#1E293B", dash=(2, 4), width=1
            )
            # Right price label
            self.canvas.create_text(
                self.canvas_w - self.margin_right + 6, y_g,
                text=f"${grid_p:,.2f}",
                fill=theme.TEXT_SECONDARY,
                font=(theme.MONO_FONT, 8),
                anchor="w",
            )

        # Volume separator line
        self.canvas.create_line(
            self.margin_left, self.margin_top + self.chart_h + 10.0,
            self.canvas_w - self.margin_right, self.margin_top + self.chart_h + 10.0,
            fill=theme.BORDER_COLOR, width=1
        )

        # 4. Draw Candlesticks Anchored on the RIGHT
        # Anchor position of the latest candle:
        x_latest = self.canvas_w - self.margin_right - 25.0

        for idx, c in enumerate(reversed(display_candles)):
            # x_mid calculated from right to left
            x_mid = x_latest - (idx * bar_step)
            if x_mid < (self.margin_left + (bar_w / 2.0)):
                break

            op = c["open"]
            hi = c["high"]
            lo = c["low"]
            cl = c["close"]
            vol = c.get("volume", 0.0)

            is_bullish = cl >= op
            # Exness Colors: Emerald Green for Bullish, Crimson Red for Bearish
            col = "#00B074" if is_bullish else "#F6465D"

            y_hi = self.margin_top + (self.max_p - hi) * self.scale_y
            y_lo = self.margin_top + (self.max_p - lo) * self.scale_y
            y_op = self.margin_top + (self.max_p - op) * self.scale_y
            y_cl = self.margin_top + (self.max_p - cl) * self.scale_y

            # 4a. High-Low Wick Line (Centered 1px)
            self.canvas.create_line(x_mid, y_hi, x_mid, y_lo, fill=col, width=1)

            # 4b. Candle Body Rectangle
            x1 = x_mid - (bar_w / 2.0)
            x2 = x_mid + (bar_w / 2.0)
            body_top = min(y_op, y_cl)
            body_bot = max(y_op, y_cl)
            if (body_bot - body_top) < 1.0:
                body_bot = body_top + 1.0  # Flat bar / Doji line

            self.canvas.create_rectangle(x1, body_top, x2, body_bot, fill=col, outline=col)

            # 4c. Volume Bar
            v_h = (vol / max_vol) * self.vol_h
            self.canvas.create_rectangle(x1, vol_bottom - v_h, x2, vol_bottom, fill=col, outline="", stipple="gray50")

            # 4d. Bottom Time Labels (every 8-10 bars)
            if idx % 8 == 0 or idx == 0:
                ts = c.get("timestamp", 0)
                if ts > 0:
                    t_fmt = "%H:%M" if self.active_timeframe in ("1m", "5m") else "%d %b %H:%M"
                    t_str = time.strftime(t_fmt, time.localtime(ts))
                    self.canvas.create_text(
                        x_mid, vol_bottom + 12,
                        text=t_str,
                        fill=theme.TEXT_MUTED,
                        font=(theme.FONT_FAMILY, 7),
                        anchor="center",
                    )

        # 5. Overlays: Whale Walls & Liquidation Zones
        if self.show_walls_var.get():
            if self.bid_walls:
                bp = self.bid_walls[0].get("price", 0.0)
                if self.min_p <= bp <= self.max_p:
                    y_bp = self.margin_top + (self.max_p - bp) * self.scale_y
                    self.canvas.create_line(self.margin_left, y_bp, self.canvas_w - self.margin_right, y_bp, fill="#10B981", dash=(4, 3), width=1)
                    self.canvas.create_text(self.margin_left + 15, y_bp - 7, text=f"▲ WHALE BID WALL @ ${bp:,.2f}", fill="#10B981", font=(theme.FONT_FAMILY, 8, "bold"), anchor="w")

            if self.ask_walls:
                ap = self.ask_walls[0].get("price", 0.0)
                if self.min_p <= ap <= self.max_p:
                    y_ap = self.margin_top + (self.max_p - ap) * self.scale_y
                    self.canvas.create_line(self.margin_left, y_ap, self.canvas_w - self.margin_right, y_ap, fill="#EF4444", dash=(4, 3), width=1)
                    self.canvas.create_text(self.margin_left + 15, y_ap + 7, text=f"▼ WHALE ASK WALL @ ${ap:,.2f}", fill="#EF4444", font=(theme.FONT_FAMILY, 8, "bold"), anchor="w")

        if self.show_liq_var.get() and self.liq_zones:
            for z in self.liq_zones:
                if z.get("leverage_tier") in ("100x", "50x"):
                    cp = z.get("center_price", 0.0)
                    if self.min_p <= cp <= self.max_p:
                        y_cp = self.margin_top + (self.max_p - cp) * self.scale_y
                        z_col = "#F59E0B" if "LONG" in z.get("zone_type", "") else "#EC4899"
                        self.canvas.create_line(self.margin_left, y_cp, self.canvas_w - self.margin_right, y_cp, fill=z_col, dash=(2, 4), width=1)
                        self.canvas.create_text(self.canvas_w - self.margin_right - 100, y_cp - 6, text=f"{z.get('leverage_tier')} Squeeze", fill=z_col, font=(theme.FONT_FAMILY, 7, "bold"), anchor="w")

        # 6. Exness Live Dual Bid/Ask Lines & Right Badges (Exact Exness Look!)
        bid_p = self.live_bid if self.live_bid > 0 else display_candles[-1]["close"]
        ask_p = self.live_ask if self.live_ask > 0 else (bid_p + (self.live_spread or 5.0))

        # Live Bid Line (Cyan/Blue)
        if self.min_p <= bid_p <= self.max_p:
            y_bid = self.margin_top + (self.max_p - bid_p) * self.scale_y
            self.canvas.create_line(self.margin_left, y_bid, self.canvas_w - self.margin_right, y_bid, fill=theme.ACCENT_CYAN, dash=(3, 3), width=1)
            # Bid badge on right axis
            self.canvas.create_rectangle(self.canvas_w - self.margin_right + 2, y_bid - 8, self.canvas_w - 4, y_bid + 8, fill=theme.ACCENT_CYAN, outline="")
            self.canvas.create_text(self.canvas_w - self.margin_right + 5, y_bid, text=f"{bid_p:,.2f}", fill="#000000", font=(theme.MONO_FONT, 8, "bold"), anchor="w")

        # Live Ask Line (Crimson Red)
        if self.min_p <= ask_p <= self.max_p:
            y_ask = self.margin_top + (self.max_p - ask_p) * self.scale_y
            self.canvas.create_line(self.margin_left, y_ask, self.canvas_w - self.margin_right, y_ask, fill="#F6465D", dash=(3, 3), width=1)
            # Ask badge on right axis
            self.canvas.create_rectangle(self.canvas_w - self.margin_right + 2, y_ask - 8, self.canvas_w - 4, y_ask + 8, fill="#F6465D", outline="")
            self.canvas.create_text(self.canvas_w - self.margin_right + 5, y_ask, text=f"{ask_p:,.2f}", fill="#FFFFFF", font=(theme.MONO_FONT, 8, "bold"), anchor="w")

    def _on_mouse_move(self, event) -> None:
        """TradingView-style interactive crosshair & OHLC readout."""
        if not self.candles:
            return

        mx = float(event.x)
        my = float(event.y)

        if mx < self.margin_left or mx > (self.canvas_w - self.margin_right) or my < self.margin_top or my > (self.margin_top + self.chart_h):
            return

        # Calculate hovered price
        hovered_p = self.max_p - ((my - self.margin_top) / max(0.0001, self.scale_y))

        # Reusable crosshair tags
        self.canvas.delete("crosshair")

        # Horizontal crosshair line & badge
        self.canvas.create_line(self.margin_left, my, self.canvas_w - self.margin_right, my, fill="#64748B", dash=(2, 2), tags="crosshair")
        self.canvas.create_rectangle(self.canvas_w - self.margin_right + 2, my - 8, self.canvas_w - 4, my + 8, fill=theme.BG_CARD, outline=theme.BORDER_HIGHLIGHT, tags="crosshair")
        self.canvas.create_text(self.canvas_w - self.margin_right + 5, my, text=f"${hovered_p:,.2f}", fill=theme.TEXT_PRIMARY, font=(theme.MONO_FONT, 8), anchor="w", tags="crosshair")

        # Vertical crosshair line
        self.canvas.create_line(mx, self.margin_top, mx, self.margin_top + self.chart_h + self.vol_h + 15.0, fill="#64748B", dash=(2, 2), tags="crosshair")

        # Snap to nearest candle and display OHLC
        bar_w = 9.0
        bar_gap = 4.0
        bar_step = bar_w + bar_gap
        x_latest = self.canvas_w - self.margin_right - 25.0

        candle_steps_back = int(round((x_latest - mx) / bar_step))
        if 0 <= candle_steps_back < len(self.candles):
            target_idx = len(self.candles) - 1 - candle_steps_back
            c = self.candles[target_idx]
            op = c["open"]
            hi = c["high"]
            lo = c["low"]
            cl = c["close"]
            v = c.get("volume", 0.0)
            chg = ((cl - op) / op) * 100.0 if op > 0 else 0.0
            sign = "+" if chg >= 0 else ""
            t_str = time.strftime("%d %b %H:%M", time.localtime(c.get("timestamp", 0)))
            self.lbl_snap_ohlc.configure(
                text=f"[{t_str}]  O: {op:,.2f}  H: {hi:,.2f}  L: {lo:,.2f}  C: {cl:,.2f}  ({sign}{chg:.2f}%)  Vol: {v:,.0f}"
            )

    def _on_mouse_leave(self, _event) -> None:
        self.canvas.delete("crosshair")
