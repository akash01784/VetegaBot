"""
Live Market Tab for Real-Time Order Flow, L2 Imbalance, and Institutional Walls.
"""

from __future__ import annotations
import tkinter as tk
from typing import Dict, List, Any, Optional
import customtkinter as ctk

from config.settings import AppSettings
import gui.theme as theme


class MarketTab(ctk.CTkFrame):
    """
    Real-time dashboard displaying Order Book Imbalance, Support/Resistance Walls,
    Whale market trades, and live generated signals.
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
        cards_frame.grid(row=0, column=0, padx=15, pady=(15, 10), sticky="ew")
        for i in range(4):
            cards_frame.grid_columnconfigure(i, weight=1)

        # Card 1: Mid Price & Symbol
        c1 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c1.grid(row=0, column=0, padx=5, sticky="ew")
        self.lbl_card_sym = ctk.CTkLabel(c1, text=f"{self.settings.exchange.crypto_symbol} / {self.settings.exchange.mt5_symbol}", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_SECONDARY)
        self.lbl_card_sym.pack(anchor="w", padx=15, pady=(10, 0))
        self.lbl_card_price = ctk.CTkLabel(c1, text="---.--", font=ctk.CTkFont(family=theme.MONO_FONT, size=24, weight="bold"), text_color=theme.ACCENT_CYAN)
        self.lbl_card_price.pack(anchor="w", padx=15, pady=(2, 10))

        # Card 2: 1% Order Book Imbalance Ratio
        c2 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c2.grid(row=0, column=1, padx=5, sticky="ew")
        ctk.CTkLabel(c2, text="Order Book Imbalance (1%)", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_SECONDARY).pack(anchor="w", padx=15, pady=(10, 0))
        self.lbl_card_imbalance = ctk.CTkLabel(c2, text="1.00x", font=ctk.CTkFont(family=theme.MONO_FONT, size=24, weight="bold"), text_color=theme.TEXT_PRIMARY)
        self.lbl_card_imbalance.pack(anchor="w", padx=15, pady=(2, 10))

        # Card 3: ATR & Volatility
        c3 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c3.grid(row=0, column=2, padx=5, sticky="ew")
        ctk.CTkLabel(c3, text=f"Volatility ATR ({self.settings.risk.atr_timeframe})", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_SECONDARY).pack(anchor="w", padx=15, pady=(10, 0))
        self.lbl_card_atr = ctk.CTkLabel(c3, text="---.--", font=ctk.CTkFont(family=theme.MONO_FONT, size=24, weight="bold"), text_color=theme.ACCENT_AMBER)
        self.lbl_card_atr.pack(anchor="w", padx=15, pady=(2, 10))

        # Card 4: Spread & Feed Status
        c4 = ctk.CTkFrame(cards_frame, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        c4.grid(row=0, column=3, padx=5, sticky="ew")
        ctk.CTkLabel(c4, text="Spread / Feed Latency", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_SECONDARY).pack(anchor="w", padx=15, pady=(10, 0))
        self.lbl_card_spread = ctk.CTkLabel(c4, text="---.--", font=ctk.CTkFont(family=theme.MONO_FONT, size=24, weight="bold"), text_color=theme.TEXT_PRIMARY)
        self.lbl_card_spread.pack(anchor="w", padx=15, pady=(2, 10))

        # ----------------------------------------
        # Row 1: Order Book Imbalance Gauge Bar
        # ----------------------------------------
        gauge_panel = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        gauge_panel.grid(row=1, column=0, padx=15, pady=(0, 10), sticky="ew")

        gauge_header = ctk.CTkFrame(gauge_panel, fg_color="transparent")
        gauge_header.pack(fill="x", padx=15, pady=(8, 2))
        self.lbl_bids_vol = ctk.CTkLabel(gauge_header, text="Bids: 0.00 BTC ($0.0M)", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.ACCENT_GREEN)
        self.lbl_bids_vol.pack(side="left")
        self.lbl_imb_bias = ctk.CTkLabel(gauge_header, text="NEUTRAL BIAS (0.00)", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY)
        self.lbl_imb_bias.pack(side="top")
        self.lbl_asks_vol = ctk.CTkLabel(gauge_header, text="Asks: 0.00 BTC ($0.0M)", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.ACCENT_RED)
        self.lbl_asks_vol.pack(side="right")

        self.progress_imbalance = ctk.CTkProgressBar(gauge_panel, height=12, corner_radius=6, progress_color=theme.ACCENT_GREEN, fg_color=theme.ACCENT_RED)
        self.progress_imbalance.pack(fill="x", padx=15, pady=(0, 10))
        self.progress_imbalance.set(0.5)

        # --------------------------------------------
        # Row 2: Detected Liquidity Walls (Two Columns)
        # --------------------------------------------
        walls_container = ctk.CTkFrame(self, fg_color="transparent")
        walls_container.grid(row=2, column=0, padx=15, pady=(0, 10), sticky="nsew")
        walls_container.grid_columnconfigure(0, weight=1)
        walls_container.grid_columnconfigure(1, weight=1)
        walls_container.grid_rowconfigure(0, weight=1)

        # Bid Walls (Support)
        bid_panel = ctk.CTkFrame(walls_container, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        bid_panel.grid(row=0, column=0, padx=(0, 8), sticky="nsew")

        ctk.CTkLabel(
            bid_panel,
            text="Institutional Bid Walls (Support Liquidity)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            text_color=theme.ACCENT_GREEN,
        ).pack(anchor="w", padx=15, pady=(10, 5))

        self.box_bid_walls = ctk.CTkTextbox(
            bid_panel,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=12),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            activate_scrollbars=True,
        )
        self.box_bid_walls.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        # Ask Walls (Resistance)
        ask_panel = ctk.CTkFrame(walls_container, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        ask_panel.grid(row=0, column=1, padx=(8, 0), sticky="nsew")

        ctk.CTkLabel(
            ask_panel,
            text="Institutional Ask Walls (Resistance Liquidity)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            text_color=theme.ACCENT_RED,
        ).pack(anchor="w", padx=15, pady=(10, 5))

        self.box_ask_walls = ctk.CTkTextbox(
            ask_panel,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=12),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            activate_scrollbars=True,
        )
        self.box_ask_walls.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        # ----------------------------------------
        # Row 3: Active Signals & Tape Banner
        # ----------------------------------------
        sig_frame = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=8, border_width=1, border_color=theme.BORDER_COLOR)
        sig_frame.grid(row=3, column=0, padx=15, pady=(0, 15), sticky="ew")

        ctk.CTkLabel(
            sig_frame,
            text="Latest Generated Algorithmic Signal:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        ).pack(side="left", padx=(15, 10), pady=10)

        self.lbl_latest_signal = ctk.CTkLabel(
            sig_frame,
            text="MONITORING ORDER FLOW - NO ACTIVE SIGNALS YET",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=13, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        self.lbl_latest_signal.pack(side="left", padx=5, pady=10)

    def update_market_data(self, data: Dict[str, Any]) -> None:
        """Update live telemetry from MarketData event."""
        mid = data.get("mid_price", 0.0)
        spread = data.get("spread", 0.0)
        atr = data.get("atr", 0.0)
        imbalance = data.get("imbalance", {})
        bid_walls = data.get("bid_walls", [])
        ask_walls = data.get("ask_walls", [])

        if mid > 0:
            self.lbl_card_price.configure(text=f"${mid:,.2f}")
            self.lbl_card_spread.configure(text=f"${spread:.2f}")
            self.lbl_card_atr.configure(text=f"${atr:.2f}")

        # Imbalance Ratio
        ratio = imbalance.get("imbalance_ratio", 1.0)
        norm_imb = imbalance.get("normalized_imbalance", 0.0)
        b_vol = imbalance.get("bid_volume", 0.0)
        b_notional = imbalance.get("bid_notional", 0.0) / 1_000_000.0
        a_vol = imbalance.get("ask_volume", 0.0)
        a_notional = imbalance.get("ask_notional", 0.0) / 1_000_000.0

        self.lbl_card_imbalance.configure(
            text=f"{ratio:.2f}x",
            text_color=theme.ACCENT_GREEN if ratio > 1.2 else (theme.ACCENT_RED if ratio < 0.8 else theme.TEXT_PRIMARY),
        )

        # Gauge update
        self.lbl_bids_vol.configure(text=f"Bids: {b_vol:,.2f} (${b_notional:.2f}M)")
        self.lbl_asks_vol.configure(text=f"Asks: {a_vol:,.2f} (${a_notional:.2f}M)")

        # Normalized progress (0.0 to 1.0)
        # norm_imb ranges -1.0 (100% asks) to +1.0 (100% bids)
        progress = max(0.0, min(1.0, (norm_imb + 1.0) / 2.0))
        self.progress_imbalance.set(progress)

        bias_text = "BULLISH BIAS" if norm_imb > 0.1 else ("BEARISH BIAS" if norm_imb < -0.1 else "NEUTRAL")
        self.lbl_imb_bias.configure(
            text=f"{bias_text} ({norm_imb:+.2f})",
            text_color=theme.ACCENT_GREEN if norm_imb > 0.1 else (theme.ACCENT_RED if norm_imb < -0.1 else theme.TEXT_PRIMARY),
        )

        # Update Bid Walls Table
        self.box_bid_walls.delete("1.0", tk.END)
        if bid_walls:
            header = f"{'PRICE':<12} {'VOLUME':<10} {'NOTIONAL':<12} {'Z-SCORE':<8} {'DIST %':<8}\n"
            header += "-" * 54 + "\n"
            self.box_bid_walls.insert(tk.END, header)
            for w in bid_walls:
                row = (
                    f"${w['price']:<11,.2f} "
                    f"{w['volume']:<10.3f} "
                    f"${w['notional']:<11,.0f} "
                    f"+{w['z_score']:<7.1f}σ "
                    f"{w['distance_pct']:<7.2f}%\n"
                )
                self.box_bid_walls.insert(tk.END, row)
        else:
            self.box_bid_walls.insert(tk.END, "Scanning order book depth for institutional Bid walls...\n")

        # Update Ask Walls Table
        self.box_ask_walls.delete("1.0", tk.END)
        if ask_walls:
            header = f"{'PRICE':<12} {'VOLUME':<10} {'NOTIONAL':<12} {'Z-SCORE':<8} {'DIST %':<8}\n"
            header += "-" * 54 + "\n"
            self.box_ask_walls.insert(tk.END, header)
            for w in ask_walls:
                row = (
                    f"${w['price']:<11,.2f} "
                    f"{w['volume']:<10.3f} "
                    f"${w['notional']:<11,.0f} "
                    f"+{w['z_score']:<7.1f}σ "
                    f"{w['distance_pct']:<7.2f}%\n"
                )
                self.box_ask_walls.insert(tk.END, row)
        else:
            self.box_ask_walls.insert(tk.END, "Scanning order book depth for institutional Ask walls...\n")

    def display_signal(self, sig: Dict[str, Any]) -> None:
        """Display newly fired strategy signal."""
        sig_type = sig.get("signal_type", "BUY")
        price = sig.get("price", 0.0)
        reason = sig.get("reason", "")
        self.lbl_latest_signal.configure(
            text=f"[{sig_type}] @ ${price:,.2f} | {reason}",
            text_color=theme.ACCENT_GREEN if sig_type == "BUY" else theme.ACCENT_RED,
        )
