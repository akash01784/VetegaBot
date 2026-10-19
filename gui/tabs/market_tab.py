"""
Live Market Tab for Real-Time Institutional Order Flow, L2 Imbalance,
Pre-Mapped Big Orders, and Liquidation Heatmap Tracking.
"""

from __future__ import annotations
import tkinter as tk
import time
from typing import Dict, List, Any, Optional
import customtkinter as ctk

from config.settings import AppSettings
import gui.theme as theme


class MarketTab(ctk.CTkFrame):
    """
    Real-time institutional trading terminal displaying:
    1. Pre-mapped Big Orders & Whale Blocks (Support & Resistance)
    2. Multi-tier depth imbalances (0.25%, 0.50%, 1.00%, 2.50%, 5.00%)
    3. Estimated Liquidation Clusters (100x, 50x, 25x, 10x Long/Short squeeze zones)
    4. Live Binance Futures Liquidation Feed
    """

    def __init__(self, parent, settings: AppSettings, **kwargs):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.settings = settings
        self._build_ui()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # -----------------------------
        # Row 0: Top Metric Cards
        # -----------------------------
        cards_frame = ctk.CTkFrame(self, fg_color="transparent")
        cards_frame.grid(row=0, column=0, padx=15, pady=(15, 8), sticky="ew")
        for i in range(4):
            cards_frame.grid_columnconfigure(i, weight=1)

        # Card 1: Mid Price & Symbol
        c1 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c1.grid(row=0, column=0, padx=4, sticky="ew")
        self.lbl_card_sym = ctk.CTkLabel(c1, text=f"{self.settings.exchange.crypto_symbol} / {self.settings.exchange.mt5_symbol}", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_SECONDARY)
        self.lbl_card_sym.pack(anchor="w", padx=12, pady=(8, 0))
        self.lbl_card_price = ctk.CTkLabel(c1, text="---.--", font=ctk.CTkFont(family=theme.MONO_FONT, size=22, weight="bold"), text_color=theme.ACCENT_CYAN)
        self.lbl_card_price.pack(anchor="w", padx=12, pady=(2, 8))

        # Card 2: 1% Order Book Imbalance Ratio
        c2 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c2.grid(row=0, column=1, padx=4, sticky="ew")
        ctk.CTkLabel(c2, text="Order Book Imbalance (1%)", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_SECONDARY).pack(anchor="w", padx=12, pady=(8, 0))
        self.lbl_card_imbalance = ctk.CTkLabel(c2, text="1.00x", font=ctk.CTkFont(family=theme.MONO_FONT, size=22, weight="bold"), text_color=theme.TEXT_PRIMARY)
        self.lbl_card_imbalance.pack(anchor="w", padx=12, pady=(2, 8))

        # Card 3: ATR & Volatility
        c3 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c3.grid(row=0, column=2, padx=4, sticky="ew")
        ctk.CTkLabel(c3, text=f"Volatility ATR ({self.settings.risk.atr_timeframe})", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_SECONDARY).pack(anchor="w", padx=12, pady=(8, 0))
        self.lbl_card_atr = ctk.CTkLabel(c3, text="---.--", font=ctk.CTkFont(family=theme.MONO_FONT, size=22, weight="bold"), text_color=theme.ACCENT_AMBER)
        self.lbl_card_atr.pack(anchor="w", padx=12, pady=(2, 8))

        # Card 4: Spread / Position Mode
        c4 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c4.grid(row=0, column=3, padx=4, sticky="ew")
        ctk.CTkLabel(c4, text="Single-Entry Safety Lock", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_SECONDARY).pack(anchor="w", padx=12, pady=(8, 0))
        self.lbl_card_mode = ctk.CTkLabel(c4, text="LOCKED (1 Max)", font=ctk.CTkFont(family=theme.MONO_FONT, size=20, weight="bold"), text_color=theme.ACCENT_GREEN)
        self.lbl_card_mode.pack(anchor="w", padx=12, pady=(2, 8))

        # ----------------------------------------
        # Row 1: Order Book Imbalance Gauge Bar
        # ----------------------------------------
        gauge_panel = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        gauge_panel.grid(row=1, column=0, padx=15, pady=(0, 8), sticky="ew")

        gauge_header = ctk.CTkFrame(gauge_panel, fg_color="transparent")
        gauge_header.pack(fill="x", padx=12, pady=(6, 2))
        self.lbl_bids_vol = ctk.CTkLabel(gauge_header, text="Bids: 0.00 BTC ($0.0M)", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.ACCENT_GREEN)
        self.lbl_bids_vol.pack(side="left")
        self.lbl_imb_bias = ctk.CTkLabel(gauge_header, text="NEUTRAL BIAS (0.00)", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY)
        self.lbl_imb_bias.pack(side="top")
        self.lbl_asks_vol = ctk.CTkLabel(gauge_header, text="Asks: 0.00 BTC ($0.0M)", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.ACCENT_RED)
        self.lbl_asks_vol.pack(side="right")

        self.progress_imbalance = ctk.CTkProgressBar(gauge_panel, height=10, corner_radius=5, progress_color=theme.ACCENT_GREEN, fg_color=theme.ACCENT_RED)
        self.progress_imbalance.pack(fill="x", padx=12, pady=(0, 8))
        self.progress_imbalance.set(0.5)

        # -------------------------------------------------------------
        # Row 2: Main Split Container (Left: Order Flow Map | Right: Liquidation Map)
        # -------------------------------------------------------------
        main_split = ctk.CTkFrame(self, fg_color="transparent")
        main_split.grid(row=2, column=0, padx=15, pady=(0, 8), sticky="nsew")
        main_split.grid_columnconfigure(0, weight=1)
        main_split.grid_columnconfigure(1, weight=1)
        main_split.grid_rowconfigure(0, weight=1)

        # --------------------------------------------
        # LEFT COLUMN: PRE-MAPPED BIG ORDERS & IMBALANCE
        # --------------------------------------------
        left_panel = ctk.CTkFrame(main_split, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        left_panel.grid(row=0, column=0, padx=(0, 6), sticky="nsew")
        left_panel.grid_rowconfigure(1, weight=1)
        left_panel.grid_rowconfigure(3, weight=1)
        left_panel.grid_columnconfigure(0, weight=1)

        # Header Left
        hdr_left = ctk.CTkFrame(left_panel, fg_color="transparent")
        hdr_left.grid(row=0, column=0, padx=12, pady=(8, 4), sticky="ew")
        ctk.CTkLabel(
            hdr_left,
            text="Institutional Order Book & Pre-Mapped Big Orders",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        ).pack(side="left")

        # Top Left: Big Orders Box (Support Bids & Resistance Asks)
        self.box_big_orders = ctk.CTkTextbox(
            left_panel,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            activate_scrollbars=True,
        )
        self.box_big_orders.grid(row=1, column=0, padx=10, pady=(0, 6), sticky="nsew")

        # Mid Left Header: Multi-Tier Depth Imbalance Radar
        ctk.CTkLabel(
            left_panel,
            text="Multi-Tier Imbalance Depth Radar (0.25% - 5.00%)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.ACCENT_AMBER,
        ).grid(row=2, column=0, padx=12, pady=(4, 2), sticky="w")

        self.box_imbalance_radar = ctk.CTkTextbox(
            left_panel,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            height=130,
            activate_scrollbars=True,
        )
        self.box_imbalance_radar.grid(row=3, column=0, padx=10, pady=(0, 10), sticky="nsew")

        # --------------------------------------------
        # RIGHT COLUMN: PRE-MAPPED LIQUIDATION ZONES & LIVE FEED
        # --------------------------------------------
        right_panel = ctk.CTkFrame(main_split, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        right_panel.grid(row=0, column=1, padx=(6, 0), sticky="nsew")
        right_panel.grid_rowconfigure(1, weight=1)
        right_panel.grid_rowconfigure(3, weight=1)
        right_panel.grid_columnconfigure(0, weight=1)

        # Header Right
        hdr_right = ctk.CTkFrame(right_panel, fg_color="transparent")
        hdr_right.grid(row=0, column=0, padx=12, pady=(8, 4), sticky="ew")
        ctk.CTkLabel(
            hdr_right,
            text="Pre-Mapped Liquidation Zones (Hunt & Squeeze Levels)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            text_color=theme.ACCENT_RED,
        ).pack(side="left")

        # Top Right: Liquidation Zones Map Box
        self.box_liq_zones = ctk.CTkTextbox(
            right_panel,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            activate_scrollbars=True,
        )
        self.box_liq_zones.grid(row=1, column=0, padx=10, pady=(0, 6), sticky="nsew")

        # Mid Right Header: Live Force Orders Stream
        ctk.CTkLabel(
            right_panel,
            text="Live Binance Futures Liquidations (forceOrder Stream)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        ).grid(row=2, column=0, padx=12, pady=(4, 2), sticky="w")

        self.box_live_liqs = ctk.CTkTextbox(
            right_panel,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            height=130,
            activate_scrollbars=True,
        )
        self.box_live_liqs.grid(row=3, column=0, padx=10, pady=(0, 10), sticky="nsew")

        # ----------------------------------------
        # Row 3: Active Signals & Strategy Banner
        # ----------------------------------------
        sig_frame = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        sig_frame.grid(row=3, column=0, padx=15, pady=(0, 12), sticky="ew")

        ctk.CTkLabel(
            sig_frame,
            text="Latest Strategy Signal & Execution Status:",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        ).pack(side="left", padx=(12, 8), pady=8)

        self.lbl_latest_signal = ctk.CTkLabel(
            sig_frame,
            text="MONITORING ORDER FLOW - SINGLE POSITION RESTRICTION ACTIVE (NO DOUBLE ENTRIES)",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=12, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        self.lbl_latest_signal.pack(side="left", padx=5, pady=8)

    def update_market_data(self, data: Dict[str, Any]) -> None:
        """Update live telemetry from MarketData event."""
        mid = data.get("mid_price", 0.0)
        spread = data.get("spread", 0.0)
        atr = data.get("atr", 0.0)
        imbalance = data.get("imbalance", {})
        flow_map = data.get("order_flow_map", {})

        sym = data.get("symbol", self.settings.exchange.crypto_symbol)
        if sym:
            self.lbl_card_sym.configure(text=f"{sym} / {self.settings.exchange.mt5_symbol}")

        if mid > 0:
            self.lbl_card_price.configure(text=f"${mid:,.2f}")
            self.lbl_card_atr.configure(text=f"${atr:.2f}")

        # Imbalance Ratio & Top-Class Imbalance
        is_gold = data.get("is_gold", False)
        top_imb = data.get("top_imbalance", {})
        ratio = top_imb.get("top5_ratio", imbalance.get("imbalance_ratio", 1.0)) if top_imb else imbalance.get("imbalance_ratio", 1.0)
        norm_imb = top_imb.get("composite_score", imbalance.get("normalized_imbalance", 0.0)) if top_imb else imbalance.get("normalized_imbalance", 0.0)
        
        b_vol = imbalance.get("bid_volume", 0.0)
        raw_b_notional = imbalance.get("bid_notional", 0.0)
        a_vol = imbalance.get("ask_volume", 0.0)
        raw_a_notional = imbalance.get("ask_notional", 0.0)

        unit = "oz" if is_gold else "BTC"
        if is_gold:
            b_str = f"Bids: {b_vol:,.1f} {unit} (${raw_b_notional/1000:,.0f}k)"
            a_str = f"Asks: {a_vol:,.1f} {unit} (${raw_a_notional/1000:,.0f}k)"
        else:
            b_str = f"Bids: {b_vol:,.2f} {unit} (${raw_b_notional/1_000_000:,.2f}M)"
            a_str = f"Asks: {a_vol:,.2f} {unit} (${raw_a_notional/1_000_000:,.2f}M)"

        self.lbl_card_imbalance.configure(
            text=f"{ratio:.2f}x",
            text_color=theme.ACCENT_GREEN if ratio > 1.2 else (theme.ACCENT_RED if ratio < 0.8 else theme.TEXT_PRIMARY),
        )

        self.lbl_bids_vol.configure(text=b_str)
        self.lbl_asks_vol.configure(text=a_str)

        progress = max(0.0, min(1.0, (norm_imb + 1.0) / 2.0))
        self.progress_imbalance.set(progress)

        bias_prefix = "GOLD TOP-CLASS " if is_gold else ""
        bias_text = f"{bias_prefix}BULLISH" if norm_imb > 0.08 else (f"{bias_prefix}BEARISH" if norm_imb < -0.08 else f"{bias_prefix}NEUTRAL")
        self.lbl_imb_bias.configure(
            text=f"{bias_text} ({norm_imb:+.2f})",
            text_color=theme.ACCENT_GREEN if norm_imb > 0.08 else (theme.ACCENT_RED if norm_imb < -0.08 else theme.TEXT_PRIMARY),
        )


        # ---------------------------------------------
        # Update Big Orders Box
        # ---------------------------------------------
        self.box_big_orders.delete("1.0", tk.END)
        big_bids = flow_map.get("big_bids", [])
        big_asks = flow_map.get("big_asks", [])

        orders_text = f"{'SIDE':<5} {'PRICE':<11} {'VOLUME':<8} {'NOTIONAL':<11} {'DIST%':<7} {'TIER':<7}\n"
        orders_text += "-" * 52 + "\n"

        if big_bids:
            orders_text += "--- INSTITUTIONAL BID SUPPORT BLOCKS ---\n"
            for b in big_bids[:4]:
                orders_text += f"BID   ${b['price']:<10,.2f} {b['volume']:<8.3f} ${b['notional_usd']:<10,.0f} {b['distance_pct']:<6.2f}% {b['tier']}\n"

        if big_asks:
            orders_text += "--- INSTITUTIONAL ASK RESISTANCE BLOCKS ---\n"
            for a in big_asks[:4]:
                orders_text += f"ASK   ${a['price']:<10,.2f} {a['volume']:<8.3f} ${a['notional_usd']:<10,.0f} +{a['distance_pct']:<5.2f}% {a['tier']}\n"

        if not big_bids and not big_asks:
            orders_text += "Scanning resting order book for institutional whale blocks...\n"

        self.box_big_orders.insert(tk.END, orders_text)

        # ---------------------------------------------
        # Update Multi-Tier Imbalance Radar Box
        # ---------------------------------------------
        self.box_imbalance_radar.delete("1.0", tk.END)
        imbalances = flow_map.get("imbalances", [])
        if imbalances:
            radar_text = f"{'DEPTH':<8} {'BIDS ($)':<12} {'ASKS ($)':<12} {'RATIO':<7} {'BIAS CLASSIFICATION'}\n"
            radar_text += "-" * 56 + "\n"
            for imb in imbalances:
                b_usd = f"${imb['bid_notional_usd']/1000:,.0f}k"
                a_usd = f"${imb['ask_notional_usd']/1000:,.0f}k"
                radar_text += f"{imb['depth_pct']:<7.2f}% {b_usd:<12} {a_usd:<12} {imb['ratio']:<7.2f} {imb['bias_label']}\n"
            self.box_imbalance_radar.insert(tk.END, radar_text)
        else:
            self.box_imbalance_radar.insert(tk.END, "Mapping multi-tier depth imbalances...\n")

        # ---------------------------------------------
        # Update Liquidation Zones Box
        # ---------------------------------------------
        self.box_liq_zones.delete("1.0", tk.END)
        liq_zones = flow_map.get("liquidation_zones", [])
        if liq_zones:
            liq_text = f"{'ZONE / SQUEEZE TYPE':<24} {'CENTER':<10} {'RANGE':<19} {'DIST%':<7} {'RISK'}\n"
            liq_text += "-" * 67 + "\n"
            for z in liq_zones:
                label = f"{z['leverage_tier']} Long Liquidation" if "LONG" in z["zone_type"] else f"{z['leverage_tier']} Short Squeeze"
                rng = f"${z['range_low']:,.0f}-${z['range_high']:,.0f}"
                liq_text += f"{label:<24} ${z['center_price']:<9,.0f} {rng:<19} {z['distance_pct']:<6.1f}% {z['risk_level']}\n"
            self.box_liq_zones.insert(tk.END, liq_text)
        else:
            self.box_liq_zones.insert(tk.END, "Calculating estimated liquidation clusters...\n")

        # ---------------------------------------------
        # Update Live Liquidations Box
        # ---------------------------------------------
        recent_liqs = flow_map.get("recent_liquidations", [])
        self.box_live_liqs.delete("1.0", tk.END)
        if recent_liqs:
            live_text = f"{'TIME':<9} {'TYPE':<11} {'PRICE':<11} {'QTY':<8} {'NOTIONAL'}\n"
            live_text += "-" * 50 + "\n"
            for lq in recent_liqs[:5]:
                t_str = time.strftime("%H:%M:%S", time.localtime(lq["timestamp"]))
                live_text += f"{t_str:<9} {lq['side']:<11} ${lq['price']:<10,.2f} {lq['volume']:<8.3f} ${lq['notional_usd']:<10,.0f}\n"
            self.box_live_liqs.insert(tk.END, live_text)
        else:
            self.box_live_liqs.insert(tk.END, "Listening on Binance Futures forceOrder liquidation stream...\n")

    def display_signal(self, sig: Dict[str, Any]) -> None:
        """Display newly fired strategy signal."""
        sig_type = sig.get("signal_type", "BUY")
        price = sig.get("price", 0.0)
        reason = sig.get("reason", "")
        self.lbl_latest_signal.configure(
            text=f"[{sig_type}] @ ${price:,.2f} | {reason} | SINGLE POSITION ENFORCED",
            text_color=theme.ACCENT_GREEN if sig_type == "BUY" else theme.ACCENT_RED,
        )

    def display_liquidation(self, liq: Dict[str, Any]) -> None:
        """Flash newly intercepted liquidation alert."""
        pass
