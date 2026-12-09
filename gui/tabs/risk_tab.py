"""
Risk Management & Whale Algorithm Parameters Tab.
Controls dynamic ATR SL/TP, Fixed SL override, Trailing Stops,
Drawdown limits, Single-Position enforcement, and Whale Thresholds.
Engineered for high visibility and sharp contrast in dark mode.
"""

from __future__ import annotations
import tkinter as tk
from typing import Callable, Optional
import customtkinter as ctk

from config.settings import AppSettings
import gui.theme as theme


class RiskTab(ctk.CTkFrame):
    """
    GUI tab allowing configuration of dynamic risk management and whale detection mathematics.
    """

    def __init__(
        self,
        parent,
        settings: AppSettings,
        on_save: Optional[Callable[[AppSettings], None]] = None,
        **kwargs,
    ):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.settings = settings
        self.on_save = on_save

        self._build_ui()
        self.load_from_settings(self.settings)

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._scroll = ctk.CTkScrollableFrame(self, fg_color=theme.BG_DARK)
        self._scroll.grid(row=0, column=0, sticky="nsew")
        self._scroll.grid_columnconfigure(0, weight=1)
        self._scroll.grid_columnconfigure(1, weight=1)

        # -----------------------------
        # Left Panel: Dynamic Risk Rules
        # -----------------------------
        risk_frame = ctk.CTkFrame(
            self._scroll,
            fg_color=theme.BG_PANEL,
            corner_radius=12,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        risk_frame.grid(row=0, column=0, padx=15, pady=15, sticky="nsew")

        title_risk = ctk.CTkLabel(
            risk_frame,
            text="Dynamic Risk Management (The Shield)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=16, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        title_risk.pack(anchor="w", padx=20, pady=(15, 10))

        # Risk Per Trade (%)
        self.lbl_risk_pct = ctk.CTkLabel(
            risk_frame,
            text="Risk per Trade: 1.0%",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_risk_pct.pack(anchor="w", padx=20, pady=(5, 0))
        self.slider_risk_pct = ctk.CTkSlider(
            risk_frame,
            from_=0.1,
            to=5.0,
            number_of_steps=49,
            button_color=theme.ACCENT_CYAN,
            progress_color=theme.ACCENT_CYAN,
            command=self._on_risk_slider_change,
        )
        self.slider_risk_pct.pack(fill="x", padx=20, pady=(2, 8))

        # Max Drawdown (%)
        self.lbl_max_dd = ctk.CTkLabel(
            risk_frame,
            text="Max Drawdown Circuit Breaker: 5.0%",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_max_dd.pack(anchor="w", padx=20, pady=(5, 0))
        self.slider_max_dd = ctk.CTkSlider(
            risk_frame,
            from_=1.0,
            to=20.0,
            number_of_steps=38,
            button_color=theme.ACCENT_RED,
            progress_color=theme.ACCENT_RED,
            command=self._on_dd_slider_change,
        )
        self.slider_max_dd.pack(fill="x", padx=20, pady=(2, 8))

        # ATR Timeframe
        lbl_tf = ctk.CTkLabel(
            risk_frame,
            text="ATR Volatility Timeframe:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_tf.pack(anchor="w", padx=20, pady=(5, 0))
        self.combo_tf = ctk.CTkComboBox(
            risk_frame,
            values=["5m", "15m", "1m", "1h"],
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            dropdown_fg_color=theme.BG_PANEL,
            dropdown_text_color=theme.TEXT_PRIMARY,
            button_color=theme.ACCENT_CYAN,
            height=30,
        )
        self.combo_tf.pack(fill="x", padx=20, pady=(2, 8))

        # ATR Initial SL Multiplier
        self.lbl_sl_atr = ctk.CTkLabel(
            risk_frame,
            text="Initial Stop Loss: 1.5x ATR",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_sl_atr.pack(anchor="w", padx=20, pady=(5, 0))
        self.slider_sl_atr = ctk.CTkSlider(
            risk_frame,
            from_=0.5,
            to=4.0,
            number_of_steps=35,
            button_color=theme.ACCENT_CYAN,
            progress_color=theme.ACCENT_CYAN,
            command=self._on_sl_slider_change,
        )
        self.slider_sl_atr.pack(fill="x", padx=20, pady=(2, 8))

        # Optional Fixed SL Distance (Points / USD)
        lbl_fixed_sl = ctk.CTkLabel(
            risk_frame,
            text="Fixed Stop Loss Distance ($ / Points, Optional):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.ACCENT_AMBER,
        )
        lbl_fixed_sl.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_fixed_sl = ctk.CTkEntry(
            risk_frame,
            placeholder_text="e.g. 500 (Leave empty for dynamic ATR SL)",
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=32,
        )
        self.entry_fixed_sl.pack(fill="x", padx=20, pady=(2, 8))

        # ATR Initial TP Multiplier
        self.lbl_tp_atr = ctk.CTkLabel(
            risk_frame,
            text="Initial Take Profit (1:2 R:R): 3.0x ATR",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_tp_atr.pack(anchor="w", padx=20, pady=(5, 0))
        self.slider_tp_atr = ctk.CTkSlider(
            risk_frame,
            from_=1.0,
            to=8.0,
            number_of_steps=70,
            button_color=theme.ACCENT_GREEN,
            progress_color=theme.ACCENT_GREEN,
            command=self._on_tp_slider_change,
        )
        self.slider_tp_atr.pack(fill="x", padx=20, pady=(2, 8))

        # Break-Even Shift Multiplier
        self.lbl_be_atr = ctk.CTkLabel(
            risk_frame,
            text="Break-Even Shift at Profit: 1.0x ATR",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_be_atr.pack(anchor="w", padx=20, pady=(5, 0))
        self.slider_be_atr = ctk.CTkSlider(
            risk_frame,
            from_=0.5,
            to=3.0,
            number_of_steps=25,
            button_color=theme.ACCENT_AMBER,
            progress_color=theme.ACCENT_AMBER,
            command=self._on_be_slider_change,
        )
        self.slider_be_atr.pack(fill="x", padx=20, pady=(2, 8))

        # Trailing Stop Start Multiplier
        self.lbl_trail_atr = ctk.CTkLabel(
            risk_frame,
            text="Trailing Stop Activation: 2.0x ATR (Trails by 1.0x ATR)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_trail_atr.pack(anchor="w", padx=20, pady=(5, 0))
        self.slider_trail_atr = ctk.CTkSlider(
            risk_frame,
            from_=1.0,
            to=5.0,
            number_of_steps=40,
            button_color=theme.ACCENT_PURPLE,
            progress_color=theme.ACCENT_PURPLE,
            command=self._on_trail_slider_change,
        )
        self.slider_trail_atr.pack(fill="x", padx=20, pady=(2, 8))

        # Single-Position / Anti-Double-Entry Switch
        self.switch_single_entry = ctk.CTkSwitch(
            risk_frame,
            text="Strict Single Position Mode (Block Double Entries)",
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_GREEN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_single_entry.pack(anchor="w", padx=20, pady=(8, 6))

        # Break-Even Toggle & No-SL/No-TP/No-BE Mode
        self.switch_enable_be = ctk.CTkSwitch(
            risk_frame,
            text="Enable Break-Even Shift (Move SL to Entry)",
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_AMBER,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_enable_be.pack(anchor="w", padx=20, pady=(4, 6))

        self.switch_no_sl_no_tp = ctk.CTkSwitch(
            risk_frame,
            text="No SL / No TP / No BE Mode (Exit on EMA9/21 Cross or Reversal)",
            text_color=theme.ACCENT_AMBER,
            progress_color=theme.ACCENT_AMBER,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_no_sl_no_tp.pack(anchor="w", padx=20, pady=(4, 12))

        # -------------------------------------
        # Right Panel: Whale Algorithm Settings
        # -------------------------------------
        whale_frame = ctk.CTkFrame(
            self._scroll,
            fg_color=theme.BG_PANEL,
            corner_radius=12,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        whale_frame.grid(row=0, column=1, padx=15, pady=15, sticky="nsew")

        self.title_whale = ctk.CTkLabel(
            whale_frame,
            text="Whale Detection Algorithm (The Brain)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=16, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        self.title_whale.pack(anchor="w", padx=20, pady=(15, 10))

        # Liquidity Wall Std Dev Multiplier
        self.lbl_sigma = ctk.CTkLabel(
            whale_frame,
            text="Liquidity Wall Multiplier: 3.0 σ (Std Dev)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_sigma.pack(anchor="w", padx=20, pady=(5, 0))
        self.slider_sigma = ctk.CTkSlider(
            whale_frame,
            from_=1.5,
            to=5.0,
            number_of_steps=35,
            button_color=theme.ACCENT_CYAN,
            progress_color=theme.ACCENT_CYAN,
            command=self._on_sigma_slider_change,
        )
        self.slider_sigma.pack(fill="x", padx=20, pady=(2, 8))

        # Minimum Wall Notional (USD)
        lbl_min_usd = ctk.CTkLabel(
            whale_frame,
            text="Minimum Liquidity Wall Size (USD):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_min_usd.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_min_notional = ctk.CTkEntry(
            whale_frame,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=32,
        )
        self.entry_min_notional.pack(fill="x", padx=20, pady=(2, 8))

        # Aggressive Whale Market Trade Threshold (USD)
        lbl_agg_usd = ctk.CTkLabel(
            whale_frame,
            text="Aggressive Whale Market Order Threshold (USD):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_agg_usd.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_agg_threshold = ctk.CTkEntry(
            whale_frame,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=32,
        )
        self.entry_agg_threshold.pack(fill="x", padx=20, pady=(2, 8))

        # Imbalance Ratio Threshold
        lbl_imb_ratio = ctk.CTkLabel(
            whale_frame,
            text="Min Order Book Imbalance Ratio (within 1% range):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_imb_ratio.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_imb_ratio = ctk.CTkEntry(
            whale_frame,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=32,
        )
        self.entry_imb_ratio.pack(fill="x", padx=20, pady=(2, 10))

        # Anchoring and Wall Cancellation Toggles
        self.switch_anchor = ctk.CTkSwitch(
            whale_frame,
            text="Anchor SL Beyond Whale Wall (Safeguarded - Never Squeezed)",
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_anchor.pack(anchor="w", padx=20, pady=(4, 8))

        self.switch_wall_pull = ctk.CTkSwitch(
            whale_frame,
            text="Emergency Exit if Anchored Whale Wall is Pulled/Cancelled",
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_wall_pull.pack(anchor="w", padx=20, pady=(4, 8))

        self.switch_auto_flip = ctk.CTkSwitch(
            whale_frame,
            text="Auto-Flip Position on Large Counter-Order Flow (Close & Reverse)",
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_GREEN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_auto_flip.pack(anchor="w", padx=20, pady=(4, 8))

        self.switch_enable_brain = ctk.CTkSwitch(
            whale_frame,
            text="Enable TradingBrain (V3 3-Confirmation, SniperZones & Safety Gates)",
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_enable_brain.pack(anchor="w", padx=20, pady=(4, 8))

        self.switch_enable_day_trader = ctk.CTkSwitch(
            whale_frame,
            text="Enable 24/7 Auto Day-Trader Engine (Gold & Bitcoin ORB)",
            text_color=theme.TEXT_PRIMARY,
            progress_color="#7C3AED",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_enable_day_trader.pack(anchor="w", padx=20, pady=(4, 12))

        # Save Button
        self.btn_save = ctk.CTkButton(
            whale_frame,
            text="Save Risk & Algorithm Parameters",
            fg_color=theme.ACCENT_CYAN,
            hover_color=theme.ACCENT_CYAN_HOVER,
            text_color="#000000",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            height=40,
            command=self._on_save_clicked,
        )
        self.btn_save.pack(fill="x", padx=20, pady=(10, 5))

        self.lbl_save_status = ctk.CTkLabel(
            whale_frame,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=theme.ACCENT_GREEN,
        )
        self.lbl_save_status.pack(padx=20, pady=(0, 8))

    def _on_risk_slider_change(self, val: float) -> None:
        self.lbl_risk_pct.configure(text=f"Risk per Trade: {val:.1f}%")

    def _on_dd_slider_change(self, val: float) -> None:
        self.lbl_max_dd.configure(text=f"Max Drawdown Circuit Breaker: {val:.1f}%")

    def _on_sl_slider_change(self, val: float) -> None:
        self.lbl_sl_atr.configure(text=f"Initial Stop Loss: {val:.1f}x ATR")

    def _on_tp_slider_change(self, val: float) -> None:
        self.lbl_tp_atr.configure(text=f"Initial Take Profit (1:2 R:R): {val:.1f}x ATR")

    def _on_be_slider_change(self, val: float) -> None:
        self.lbl_be_atr.configure(text=f"Break-Even Shift at Profit: {val:.1f}x ATR")

    def _on_trail_slider_change(self, val: float) -> None:
        self.lbl_trail_atr.configure(text=f"Trailing Stop Activation: {val:.1f}x ATR (Trails by 1.0x ATR)")

    def _on_sigma_slider_change(self, val: float) -> None:
        self.lbl_sigma.configure(text=f"Liquidity Wall Multiplier: {val:.1f} σ (Std Dev)")

    def _on_save_clicked(self) -> None:
        self.settings.risk.risk_per_trade_pct = float(round(self.slider_risk_pct.get(), 2))
        self.settings.risk.max_drawdown_pct = float(round(self.slider_max_dd.get(), 2))
        self.settings.risk.atr_timeframe = self.combo_tf.get()
        self.settings.risk.sl_atr_mult = float(round(self.slider_sl_atr.get(), 2))
        self.settings.risk.tp_atr_mult = float(round(self.slider_tp_atr.get(), 2))
        self.settings.risk.be_shift_atr_mult = float(round(self.slider_be_atr.get(), 2))
        self.settings.risk.trail_start_atr_mult = float(round(self.slider_trail_atr.get(), 2))

        # Fixed SL override
        fixed_sl_str = self.entry_fixed_sl.get().strip()
        try:
            self.settings.risk.fixed_sl_distance = float(fixed_sl_str) if fixed_sl_str else None
        except ValueError:
            self.settings.risk.fixed_sl_distance = None

        # Anti-double entry & Exit Mode settings
        is_single = bool(self.switch_single_entry.get())
        self.settings.risk.allow_double_entries = not is_single
        self.settings.risk.max_open_positions = 1 if is_single else 2
        self.settings.risk.enable_break_even = bool(self.switch_enable_be.get())
        self.settings.risk.no_sl_no_tp_mode = bool(self.switch_no_sl_no_tp.get())
        if self.settings.risk.no_sl_no_tp_mode:
            self.settings.risk.enable_break_even = False
            self.switch_enable_be.deselect()

        is_gold = self.settings.is_gold_active()
        if is_gold:
            self.settings.gold.wall_std_multiplier = float(round(self.slider_sigma.get(), 2))
            try:
                self.settings.gold.min_wall_notional_usd = float(self.entry_min_notional.get().replace(",", "").strip())
            except ValueError:
                pass
            try:
                self.settings.gold.aggressive_trade_threshold_usd = float(self.entry_agg_threshold.get().replace(",", "").strip())
            except ValueError:
                pass
            try:
                self.settings.gold.imbalance_threshold_ratio = float(self.entry_imb_ratio.get().strip())
            except ValueError:
                pass
        else:
            self.settings.whale.wall_std_multiplier = float(round(self.slider_sigma.get(), 2))
            try:
                self.settings.whale.min_wall_notional_usd = float(self.entry_min_notional.get().replace(",", "").strip())
            except ValueError:
                pass
            try:
                self.settings.whale.aggressive_trade_threshold_usd = float(self.entry_agg_threshold.get().replace(",", "").strip())
            except ValueError:
                pass
            try:
                self.settings.whale.imbalance_threshold_ratio = float(self.entry_imb_ratio.get().strip())
            except ValueError:
                pass

        self.settings.risk.anchor_sl_to_wall = bool(self.switch_anchor.get())
        self.settings.whale.exit_on_wall_pull = bool(self.switch_wall_pull.get())
        self.settings.risk.auto_flip_on_counter_flow = bool(self.switch_auto_flip.get())
        self.settings.risk.enable_trading_brain = bool(self.switch_enable_brain.get())
        self.settings.risk.enable_day_trader_auto = bool(self.switch_enable_day_trader.get())

        self.settings.save_to_file()
        asset_label = "Gold (XAUUSDm)" if is_gold else "Bitcoin (BTCUSDm)"
        self.lbl_save_status.configure(text=f"✓ Parameters saved successfully for {asset_label}")
        self.after(4000, lambda: self.lbl_save_status.configure(text=""))

        if self.on_save:
            self.on_save(self.settings)

    def load_from_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.slider_risk_pct.set(settings.risk.risk_per_trade_pct)
        self._on_risk_slider_change(settings.risk.risk_per_trade_pct)

        self.slider_max_dd.set(settings.risk.max_drawdown_pct)
        self._on_dd_slider_change(settings.risk.max_drawdown_pct)

        self.combo_tf.set(settings.risk.atr_timeframe)

        self.slider_sl_atr.set(settings.risk.sl_atr_mult)
        self._on_sl_slider_change(settings.risk.sl_atr_mult)

        # Fixed SL
        self.entry_fixed_sl.delete(0, tk.END)
        if getattr(settings.risk, "fixed_sl_distance", None) is not None:
            self.entry_fixed_sl.insert(0, str(settings.risk.fixed_sl_distance))

        self.slider_tp_atr.set(settings.risk.tp_atr_mult)
        self._on_tp_slider_change(settings.risk.tp_atr_mult)

        self.slider_be_atr.set(settings.risk.be_shift_atr_mult)
        self._on_be_slider_change(settings.risk.be_shift_atr_mult)

        self.slider_trail_atr.set(settings.risk.trail_start_atr_mult)
        self._on_trail_slider_change(settings.risk.trail_start_atr_mult)

        if not getattr(settings.risk, "allow_double_entries", False):
            self.switch_single_entry.select()
        else:
            self.switch_single_entry.deselect()

        if getattr(settings.risk, "enable_break_even", True):
            self.switch_enable_be.select()
        else:
            self.switch_enable_be.deselect()

        if getattr(settings.risk, "no_sl_no_tp_mode", False):
            self.switch_no_sl_no_tp.select()
        else:
            self.switch_no_sl_no_tp.deselect()

        is_gold = settings.is_gold_active()
        if is_gold:
            self.title_whale.configure(
                text="🪙 Gold Institutional Algorithm (XAU / PAXG)",
                text_color="#F59E0B",
            )
            self.slider_sigma.set(settings.gold.wall_std_multiplier)
            self._on_sigma_slider_change(settings.gold.wall_std_multiplier)

            self.entry_min_notional.delete(0, tk.END)
            self.entry_min_notional.insert(0, f"{settings.gold.min_wall_notional_usd:,.0f}")

            self.entry_agg_threshold.delete(0, tk.END)
            self.entry_agg_threshold.insert(0, f"{settings.gold.aggressive_trade_threshold_usd:,.0f}")

            self.entry_imb_ratio.delete(0, tk.END)
            self.entry_imb_ratio.insert(0, str(settings.gold.imbalance_threshold_ratio))
        else:
            self.title_whale.configure(
                text="₿ Whale Detection Algorithm (BTC Crypto)",
                text_color=theme.ACCENT_CYAN,
            )
            self.slider_sigma.set(settings.whale.wall_std_multiplier)
            self._on_sigma_slider_change(settings.whale.wall_std_multiplier)

            self.entry_min_notional.delete(0, tk.END)
            self.entry_min_notional.insert(0, f"{settings.whale.min_wall_notional_usd:,.0f}")

            self.entry_agg_threshold.delete(0, tk.END)
            self.entry_agg_threshold.insert(0, f"{settings.whale.aggressive_trade_threshold_usd:,.0f}")

            self.entry_imb_ratio.delete(0, tk.END)
            self.entry_imb_ratio.insert(0, str(settings.whale.imbalance_threshold_ratio))

        if settings.risk.anchor_sl_to_wall:
            self.switch_anchor.select()
        else:
            self.switch_anchor.deselect()

        if settings.whale.exit_on_wall_pull:
            self.switch_wall_pull.select()
        else:
            self.switch_wall_pull.deselect()

        if getattr(settings.risk, "auto_flip_on_counter_flow", True):
            self.switch_auto_flip.select()
        else:
            self.switch_auto_flip.deselect()

        if getattr(settings.risk, "enable_trading_brain", True):
            self.switch_enable_brain.select()
        else:
            self.switch_enable_brain.deselect()

        if getattr(settings.risk, "enable_day_trader_auto", True):
            self.switch_enable_day_trader.select()
        else:
            self.switch_enable_day_trader.deselect()
