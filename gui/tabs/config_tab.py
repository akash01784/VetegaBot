"""
Configuration Tab for MT5 Credentials, Broker Servers, and Exchange Data Feeds.
Provides instant interactive connection testing with live diagnostic feedback.
"""

from __future__ import annotations
import threading
import tkinter as tk
from typing import Callable, Optional, Dict, Any
import customtkinter as ctk

from config.settings import AppSettings, AIProviderProfile
from algorithms.ai_advisor import MultiAIAdvisor, PROVIDER_SPECS
import gui.theme as theme


class ConfigTab(ctk.CTkFrame):
    """
    GUI tab allowing configuration of MT5 and Crypto Exchange endpoints
    with live connection status diagnostics.
    """

    def __init__(
        self,
        parent,
        settings: AppSettings,
        on_save: Optional[Callable[[AppSettings], None]] = None,
        on_test_mt5: Optional[Callable[[Dict[str, Any]], None]] = None,
        **kwargs,
    ):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.settings = settings
        self.on_save = on_save
        self.on_test_mt5 = on_test_mt5
        self._pending_ai_test: Optional[Dict[str, Any]] = None
        self._is_testing_ai: bool = False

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
        # Section 1: MT5 / Broker Setup
        # -----------------------------
        mt5_frame = ctk.CTkFrame(
            self._scroll,
            fg_color=theme.BG_PANEL,
            corner_radius=12,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        mt5_frame.grid(row=0, column=0, padx=15, pady=15, sticky="nsew")

        title_mt5 = ctk.CTkLabel(
            mt5_frame,
            text="MetaTrader 5 / Exness Broker Setup",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=16, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        title_mt5.pack(anchor="w", padx=20, pady=(15, 10))

        # MT5 Login ID
        lbl_login = ctk.CTkLabel(
            mt5_frame,
            text="Account Login ID (e.g. 10245678):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_login.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_mt5_login = ctk.CTkEntry(
            mt5_frame,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            placeholder_text="Enter MT5 Account Number",
            placeholder_text_color=theme.TEXT_MUTED,
            height=35,
        )
        self.entry_mt5_login.pack(fill="x", padx=20, pady=(2, 8))

        # MT5 Password
        lbl_pwd = ctk.CTkLabel(
            mt5_frame,
            text="Account Password:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_pwd.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_mt5_pwd = ctk.CTkEntry(
            mt5_frame,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            placeholder_text="Enter MT5 Trading Password",
            placeholder_text_color=theme.TEXT_MUTED,
            show="•",
            height=35,
        )
        self.entry_mt5_pwd.pack(fill="x", padx=20, pady=(2, 8))

        # MT5 Server
        lbl_server = ctk.CTkLabel(
            mt5_frame,
            text="Broker Server (e.g. Exness-MT5Real or Exness-MT5Trial):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_server.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_mt5_server = ctk.CTkEntry(
            mt5_frame,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            placeholder_text="Exness-MT5Real / Exness-MT5Trial",
            placeholder_text_color=theme.TEXT_MUTED,
            height=35,
        )
        self.entry_mt5_server.pack(fill="x", padx=20, pady=(2, 8))

        # MT5 Executable Path
        lbl_path = ctk.CTkLabel(
            mt5_frame,
            text="Terminal Executable Path (Optional):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_path.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_mt5_path = ctk.CTkEntry(
            mt5_frame,
            placeholder_text="C:\\Program Files\\MetaTrader 5\\terminal64.exe",
            placeholder_text_color=theme.TEXT_MUTED,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=35,
        )
        self.entry_mt5_path.pack(fill="x", padx=20, pady=(2, 10))

        # Simulation Mode Switch
        self.switch_sim = ctk.CTkSwitch(
            mt5_frame,
            text="Paper Trading Simulation Mode (Dry Run / Test)",
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.switch_sim.pack(anchor="w", padx=20, pady=(5, 12))

        # Test Connection Button
        self.btn_test_mt5 = ctk.CTkButton(
            mt5_frame,
            text="⚡ Test MT5 Connection",
            fg_color=theme.HOVER_COLOR,
            hover_color=theme.BORDER_HIGHLIGHT,
            border_width=1,
            border_color=theme.ACCENT_CYAN,
            text_color=theme.ACCENT_CYAN,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            height=38,
            command=self._on_test_mt5_clicked,
        )
        self.btn_test_mt5.pack(fill="x", padx=20, pady=(5, 10))

        # Status Feedback Card (Direct visual confirmation)
        self.card_status = ctk.CTkFrame(
            mt5_frame,
            fg_color=theme.BG_CARD,
            corner_radius=8,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        self.card_status.pack(fill="x", padx=20, pady=(0, 15))

        self.lbl_status_header = ctk.CTkLabel(
            self.card_status,
            text="● MT5 Connection: Not Tested",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.TEXT_MUTED,
        )
        self.lbl_status_header.pack(anchor="w", padx=12, pady=(10, 4))

        self.lbl_status_detail = ctk.CTkLabel(
            self.card_status,
            text="Enter your Login, Password, Server and click 'Test MT5 Connection' to verify.",
            font=ctk.CTkFont(size=11),
            text_color=theme.TEXT_SECONDARY,
            wraplength=480,
            justify="left",
        )
        self.lbl_status_detail.pack(anchor="w", padx=12, pady=(0, 10))

        # -----------------------------------
        # Section 2: Data Ingestion & Mapping
        # -----------------------------------
        feed_frame = ctk.CTkFrame(
            self._scroll,
            fg_color=theme.BG_PANEL,
            corner_radius=12,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        feed_frame.grid(row=0, column=1, padx=15, pady=15, sticky="nsew")

        title_feed = ctk.CTkLabel(
            feed_frame,
            text="Crypto Order Flow Ingestion & Symbol Mapping",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=16, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        title_feed.pack(anchor="w", padx=20, pady=(15, 10))

        # -----------------------------
        # Quick Institutional Presets
        # -----------------------------
        preset_frame = ctk.CTkFrame(feed_frame, fg_color=theme.BG_CARD, corner_radius=8)
        preset_frame.pack(fill="x", padx=20, pady=(0, 10))

        lbl_preset = ctk.CTkLabel(
            preset_frame,
            text="One-Click Presets:",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        )
        lbl_preset.pack(anchor="w", padx=10, pady=(6, 2))

        btn_row = ctk.CTkFrame(preset_frame, fg_color="transparent")
        btn_row.pack(fill="x", padx=10, pady=(0, 8))
        btn_row.grid_columnconfigure(0, weight=1)
        btn_row.grid_columnconfigure(1, weight=1)

        self.btn_preset_gold = ctk.CTkButton(
            btn_row,
            text="🪙 Gold (XAUUSD / PAXG)",
            fg_color="#D97706",
            hover_color="#B45309",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=12, weight="bold"),
            height=32,
            command=self._apply_gold_preset,
        )
        self.btn_preset_gold.grid(row=0, column=0, padx=(0, 4), sticky="ew")

        self.btn_preset_btc = ctk.CTkButton(
            btn_row,
            text="₿ Bitcoin (BTCUSD)",
            fg_color="#2563EB",
            hover_color="#1D4ED8",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=12, weight="bold"),
            height=32,
            command=self._apply_btc_preset,
        )
        self.btn_preset_btc.grid(row=0, column=1, padx=(4, 0), sticky="ew")

        # Strategy Selector
        lbl_strat = ctk.CTkLabel(
            feed_frame,
            text="Active Algorithmic Strategy:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_strat.pack(anchor="w", padx=20, pady=(5, 0))
        self.combo_strategy = ctk.CTkComboBox(
            feed_frame,
            values=[
                "Auto-Detect (Gold / BTC)",
                "Gold Order Flow (Top-Class Imbalance & Walls)",
                "Whale Order Flow (Crypto / BTC)",
            ],
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            dropdown_fg_color=theme.BG_PANEL,
            dropdown_text_color=theme.TEXT_PRIMARY,
            button_color=theme.ACCENT_CYAN,
            height=35,
        )
        self.combo_strategy.pack(fill="x", padx=20, pady=(2, 8))

        # Exchange Selector
        lbl_exch = ctk.CTkLabel(
            feed_frame,
            text="Crypto Exchange Feed:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_exch.pack(anchor="w", padx=20, pady=(5, 0))
        self.combo_exchange = ctk.CTkComboBox(
            feed_frame,
            values=["All (Binance + Bybit + Coinbase)", "Binance", "Bybit", "Coinbase"],
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            dropdown_fg_color=theme.BG_PANEL,
            dropdown_text_color=theme.TEXT_PRIMARY,
            button_color=theme.ACCENT_CYAN,
            height=35,
        )
        self.combo_exchange.pack(fill="x", padx=20, pady=(2, 8))

        # Market Type
        lbl_mkt = ctk.CTkLabel(
            feed_frame,
            text="Market Type:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_mkt.pack(anchor="w", padx=20, pady=(5, 0))
        self.combo_mkt = ctk.CTkComboBox(
            feed_frame,
            values=["Linear Futures (USDT)", "Spot"],
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            dropdown_fg_color=theme.BG_PANEL,
            dropdown_text_color=theme.TEXT_PRIMARY,
            button_color=theme.ACCENT_CYAN,
            height=35,
        )
        self.combo_mkt.pack(fill="x", padx=20, pady=(2, 8))


        # Symbol Mapping
        lbl_sym_crypto = ctk.CTkLabel(
            feed_frame,
            text="Source Crypto Symbol (Sensor):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_sym_crypto.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_crypto_symbol = ctk.CTkEntry(
            feed_frame,
            placeholder_text="BTCUSDT",
            placeholder_text_color=theme.TEXT_MUTED,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=35,
        )
        self.entry_crypto_symbol.pack(fill="x", padx=20, pady=(2, 8))

        lbl_sym_mt5 = ctk.CTkLabel(
            feed_frame,
            text="Target MT5 Symbol (Execution Hand):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_sym_mt5.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_mt5_symbol = ctk.CTkEntry(
            feed_frame,
            placeholder_text="BTCUSD or BTCUSDm",
            placeholder_text_color=theme.TEXT_MUTED,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=35,
        )
        self.entry_mt5_symbol.pack(fill="x", padx=20, pady=(2, 8))

        # Optional Exchange API Key
        lbl_apikey = ctk.CTkLabel(
            feed_frame,
            text="Exchange API Key (Optional for Public Order Book):",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        lbl_apikey.pack(anchor="w", padx=20, pady=(5, 0))
        self.entry_api_key = ctk.CTkEntry(
            feed_frame,
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
            height=35,
        )
        self.entry_api_key.pack(fill="x", padx=20, pady=(2, 12))

        # Save Settings Button
        self.btn_save = ctk.CTkButton(
            feed_frame,
            text="💾 Save Configuration",
            fg_color=theme.ACCENT_CYAN,
            hover_color=theme.ACCENT_CYAN_HOVER,
            text_color="#000000",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            height=40,
            command=self._on_save_clicked,
        )
        self.btn_save.pack(fill="x", padx=20, pady=(10, 5))

        self.lbl_save_status = ctk.CTkLabel(
            feed_frame,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=theme.ACCENT_GREEN,
        )
        self.lbl_save_status.pack(padx=20, pady=(0, 10))

        # =============================================================
        # ROW 1 (Full Width): Pluggable Chart AI Engine (Muse.ai & Custom AI)
        # =============================================================
        ai_frame = ctk.CTkFrame(
            self._scroll,
            fg_color=theme.BG_CARD,
            corner_radius=12,
            border_width=1,
            border_color="#7C3AED",
        )
        ai_frame.grid(row=1, column=0, columnspan=2, padx=15, pady=(0, 15), sticky="ew")
        ai_frame.grid_columnconfigure(0, weight=1)
        ai_frame.grid_columnconfigure(1, weight=1)

        ai_hdr = ctk.CTkFrame(ai_frame, fg_color="transparent")
        ai_hdr.grid(row=0, column=0, columnspan=2, sticky="ew", padx=20, pady=(14, 6))
        ctk.CTkLabel(
            ai_hdr,
            text="🤖 Pluggable AI Engine — Muse AI (muse.ai) & Any Custom AI",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=16, weight="bold"),
            text_color="#C084FC",
        ).pack(side="left")

        ctk.CTkLabel(
            ai_hdr,
            text="Plug in Muse AI, Gemini, OpenAI, Claude, OpenRouter, Ollama or Custom Endpoint",
            font=ctk.CTkFont(size=11),
            text_color=theme.TEXT_SECONDARY,
        ).pack(side="right")

        # Left column of AI card: Profile select, Provider type, Name, Format
        ai_left = ctk.CTkFrame(ai_frame, fg_color="transparent")
        ai_left.grid(row=1, column=0, sticky="nsew", padx=(20, 10), pady=4)

        ctk.CTkLabel(ai_left, text="Active Saved AI Profile:", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w")
        self.combo_ai_profile = ctk.CTkOptionMenu(
            ai_left,
            values=[p.name for p in self.settings.ai.profiles] or ["Muse AI (muse.ai)"],
            fg_color=theme.BG_INPUT,
            button_color="#7C3AED",
            button_hover_color="#6D28D9",
            command=self._on_select_ai_profile,
        )
        self.combo_ai_profile.pack(fill="x", pady=(2, 8))

        ctk.CTkLabel(ai_left, text="Provider Preset (Auto-fills URL/Model):", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w")
        self.combo_ai_type = ctk.CTkOptionMenu(
            ai_left,
            values=list(PROVIDER_SPECS.keys()),
            fg_color=theme.BG_INPUT,
            button_color=theme.BG_PANEL,
            command=self._on_ai_preset_type_changed,
        )
        self.combo_ai_type.pack(fill="x", pady=(2, 8))

        ctk.CTkLabel(ai_left, text="Profile Name (Edit to add a new custom slot):", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w")
        self.entry_ai_name = ctk.CTkEntry(ai_left, fg_color=theme.BG_INPUT, text_color=theme.TEXT_PRIMARY, border_color=theme.BORDER_COLOR, height=34)
        self.entry_ai_name.pack(fill="x", pady=(2, 8))

        ctk.CTkLabel(ai_left, text="Protocol Dialect:", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w")
        self.combo_ai_format = ctk.CTkOptionMenu(
            ai_left,
            values=["openai_chat", "openai_responses", "gemini_native", "anthropic"],
            fg_color=theme.BG_INPUT,
            button_color=theme.BG_PANEL,
        )
        self.combo_ai_format.pack(fill="x", pady=(2, 8))

        # Right column of AI card: Base URL, Model, API Key, Auto Interval & Gate
        ai_right = ctk.CTkFrame(ai_frame, fg_color="transparent")
        ai_right.grid(row=1, column=1, sticky="nsew", padx=(10, 20), pady=4)

        ctk.CTkLabel(ai_right, text="API Base URL (Muse AI = https://api.meta.ai/v1):", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w")
        self.entry_ai_url = ctk.CTkEntry(ai_right, fg_color=theme.BG_INPUT, text_color=theme.TEXT_PRIMARY, border_color=theme.BORDER_COLOR, height=34)
        self.entry_ai_url.pack(fill="x", pady=(2, 8))

        ctk.CTkLabel(ai_right, text="Model Name (e.g. muse-spark-1.3, gemini-3.5-flash-lite):", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w")
        self.entry_ai_model = ctk.CTkEntry(ai_right, fg_color=theme.BG_INPUT, text_color=theme.TEXT_PRIMARY, border_color=theme.BORDER_COLOR, height=34)
        self.entry_ai_model.pack(fill="x", pady=(2, 8))

        ctk.CTkLabel(ai_right, text="API Key (or leave blank to use env MODEL_API_KEY / META_API_KEY):", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(anchor="w")
        self.entry_ai_key = ctk.CTkEntry(ai_right, show="*", fg_color=theme.BG_INPUT, text_color=theme.TEXT_PRIMARY, border_color=theme.BORDER_COLOR, height=34)
        self.entry_ai_key.pack(fill="x", pady=(2, 8))

        opt_row = ctk.CTkFrame(ai_right, fg_color="transparent")
        opt_row.pack(fill="x", pady=(2, 6))
        ctk.CTkLabel(opt_row, text="Auto-Scan:", font=ctk.CTkFont(size=12, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(side="left", padx=(0, 6))
        self.combo_ai_interval = ctk.CTkOptionMenu(
            opt_row,
            values=["Manual (Off)", "60s", "180s", "300s"],
            width=125,
            fg_color=theme.BG_INPUT,
            button_color=theme.BG_PANEL,
        )
        self.combo_ai_interval.pack(side="left", padx=(0, 14))

        self.switch_ai_gate = ctk.CTkSwitch(
            opt_row,
            text="Block Trades Opposing AI",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=theme.ACCENT_AMBER,
            progress_color="#7C3AED",
        )
        self.switch_ai_gate.pack(side="left")

        # AI Action Buttons & Live Status
        ai_btn_row = ctk.CTkFrame(ai_frame, fg_color="transparent")
        ai_btn_row.grid(row=2, column=0, columnspan=2, sticky="ew", padx=20, pady=(8, 6))
        ai_btn_row.grid_columnconfigure(0, weight=1)
        ai_btn_row.grid_columnconfigure(1, weight=1)

        self.btn_add_save_ai = ctk.CTkButton(
            ai_btn_row,
            text="➕ Save / Add AI Profile",
            fg_color="#7C3AED",
            hover_color="#6D28D9",
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            height=36,
            command=self._on_save_ai_profile,
        )
        self.btn_add_save_ai.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        self.btn_test_ai = ctk.CTkButton(
            ai_btn_row,
            text="⚡ Test AI Connection",
            fg_color=theme.BG_INPUT,
            hover_color=theme.HOVER_COLOR,
            border_width=1,
            border_color="#C084FC",
            text_color="#E9D5FF",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            height=36,
            command=self._on_test_ai_clicked,
        )
        self.btn_test_ai.grid(row=0, column=1, padx=(6, 0), sticky="ew")

        self.lbl_ai_test_status = ctk.CTkLabel(
            ai_frame,
            text="Ready — Select Muse AI or add any custom AI provider and click Test AI Connection.",
            font=ctk.CTkFont(size=11),
            text_color=theme.TEXT_SECONDARY,
        )
        self.lbl_ai_test_status.grid(row=3, column=0, columnspan=2, sticky="w", padx=20, pady=(2, 14))

    def get_current_mt5_config(self) -> Dict[str, Any]:
        """Collect the current values from the MT5 input fields."""
        try:
            login_id = int(self.entry_mt5_login.get().strip()) if self.entry_mt5_login.get().strip() else 0
        except ValueError:
            login_id = 0

        return {
            "login": login_id,
            "password": self.entry_mt5_pwd.get().strip(),
            "server": self.entry_mt5_server.get().strip(),
            "path": self.entry_mt5_path.get().strip(),
            "simulation_mode": bool(self.switch_sim.get()),
        }

    def _on_test_mt5_clicked(self) -> None:
        """Trigger test connection with currently typed credentials."""
        mt5_data = self.get_current_mt5_config()
        self.settings.mt5.login = mt5_data["login"]
        self.settings.mt5.password = mt5_data["password"]
        self.settings.mt5.server = mt5_data["server"]
        self.settings.mt5.path = mt5_data["path"]
        self.settings.mt5.simulation_mode = mt5_data["simulation_mode"]

        # Update UI feedback immediately
        self.btn_test_mt5.configure(text="⏳ Testing Connection...", state="disabled")
        self.lbl_status_header.configure(
            text="● Testing Connection to Broker...",
            text_color=theme.ACCENT_AMBER,
        )
        self.lbl_status_detail.configure(
            text=f"Connecting to Server '{self.settings.mt5.server}' for Account #{self.settings.mt5.login}...",
            text_color=theme.TEXT_PRIMARY,
        )

        if self.on_test_mt5:
            self.on_test_mt5(mt5_data)

    def display_test_result(self, result: Dict[str, Any]) -> None:
        """Called on main thread when test connection completes."""
        self.btn_test_mt5.configure(text="⚡ Test MT5 Connection", state="normal")

        success = result.get("success", False)
        is_native = result.get("is_native", False)
        login = result.get("login", 0)
        server = result.get("server", "")
        balance = result.get("balance", 0.0)
        currency = result.get("currency", "USD")
        message = result.get("message", "")
        error = result.get("error", "")

        if success:
            if is_native:
                if login > 0 and not self.entry_mt5_login.get().strip():
                    self.entry_mt5_login.insert(0, str(login))
                if server and not self.entry_mt5_server.get().strip():
                    self.entry_mt5_server.insert(0, server)
                self.lbl_status_header.configure(
                    text=f"● CONNECTED: Live MT5 Terminal (Account #{login})",
                    text_color=theme.ACCENT_GREEN,
                )
                self.lbl_status_detail.configure(
                    text=f"Server: {server} | Balance: ${balance:,.2f} {currency}\nStatus: Direct IPC Connection Active (Zero-Disconnect Bypass Enabled).",
                    text_color=theme.TEXT_PRIMARY,
                )
            else:
                self.lbl_status_header.configure(
                    text=f"● ACTIVE: Simulation Bridge (Account #{login or 'Demo'})",
                    text_color=theme.ACCENT_CYAN,
                )
                self.lbl_status_detail.configure(
                    text=f"{message}\nVirtual Account Balance: ${balance:,.2f} {currency}",
                    text_color=theme.TEXT_PRIMARY,
                )
        else:
            self.lbl_status_header.configure(
                text="● CONNECTION FAILED",
                text_color=theme.ACCENT_RED,
            )
            self.lbl_status_detail.configure(
                text=f"{error}\nTroubleshooting: Ensure MT5 terminal is open and verify Login/Password/Server.",
                text_color="#FCA5A5",
            )

    def _apply_gold_preset(self) -> None:
        """One-click setup for Gold (XAUUSDm / PAXGUSDT)."""
        self.settings.apply_preset("gold")
        self.settings.exchange.exchange = "all"
        self.combo_exchange.set("All (Binance + Bybit + Coinbase)")
        self.combo_mkt.set("Spot")
        self.combo_strategy.set("Gold Order Flow (Top-Class Imbalance & Walls)")
        self.entry_crypto_symbol.delete(0, tk.END)
        self.entry_crypto_symbol.insert(0, "PAXGUSDT")
        self.entry_mt5_symbol.delete(0, tk.END)
        self.entry_mt5_symbol.insert(0, "XAUUSDm")
        self._commit_ai_fields_to_settings()
        self.settings.save_to_file()
        if self.on_save:
            self.on_save(self.settings)
        self.lbl_save_status.configure(
            text="🪙 Gold Preset applied (Binance Spot PAXGUSDT -> XAUUSDm)! Parameters loaded.",
            text_color="#F59E0B"
        )

    def _apply_btc_preset(self) -> None:
        """One-click setup for Bitcoin (BTCUSDm / BTCUSDT)."""
        self.settings.apply_preset("btc")
        self.settings.exchange.exchange = "all"
        self.combo_exchange.set("All (Binance + Bybit + Coinbase)")
        self.combo_mkt.set("Linear Futures (USDT)")
        self.combo_strategy.set("Whale Order Flow (Crypto / BTC)")
        self.entry_crypto_symbol.delete(0, tk.END)
        self.entry_crypto_symbol.insert(0, "BTCUSDT")
        self.entry_mt5_symbol.delete(0, tk.END)
        self.entry_mt5_symbol.insert(0, "BTCUSDm")
        self._commit_ai_fields_to_settings()
        self.settings.save_to_file()
        if self.on_save:
            self.on_save(self.settings)
        self.lbl_save_status.configure(
            text="₿ Bitcoin Preset applied (BTCUSDm)! Parameters loaded.",
            text_color="#60A5FA"
        )

    def _on_save_clicked(self) -> None:
        mt5_data = self.get_current_mt5_config()
        self.settings.mt5.login = mt5_data["login"]
        self.settings.mt5.password = mt5_data["password"]
        self.settings.mt5.server = mt5_data["server"]
        self.settings.mt5.path = mt5_data["path"]
        self.settings.mt5.simulation_mode = mt5_data["simulation_mode"]

        ex_choice = self.combo_exchange.get().lower()
        if "all" in ex_choice:
            self.settings.exchange.exchange = "all"
        elif "bybit" in ex_choice:
            self.settings.exchange.exchange = "bybit"
        elif "coinbase" in ex_choice:
            self.settings.exchange.exchange = "coinbase"
        else:
            self.settings.exchange.exchange = "binance"
        self.settings.exchange.market_type = "linear" if "Linear" in self.combo_mkt.get() else "spot"
        self.settings.exchange.crypto_symbol = self.entry_crypto_symbol.get().strip().upper() or "BTCUSDT"
        self.settings.exchange.mt5_symbol = self.entry_mt5_symbol.get().strip() or "BTCUSD"
        self.settings.exchange.api_key = self.entry_api_key.get().strip()

        # Strategy selection
        strat_choice = self.combo_strategy.get().lower()
        if "gold" in strat_choice:
            self.settings.active_strategy = "gold"
        elif "whale" in strat_choice:
            self.settings.active_strategy = "whale"
        else:
            self.settings.active_strategy = "auto"

        self._commit_ai_fields_to_settings()
        self.settings.save_to_file()

        self.lbl_save_status.configure(text="✓ Configuration saved to user_settings.json", text_color=theme.ACCENT_GREEN)
        self.after(4000, lambda: self.lbl_save_status.configure(text=""))

        if self.on_save:
            self.on_save(self.settings)

    def load_from_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        self.entry_mt5_login.delete(0, tk.END)
        if settings.mt5.login > 0:
            self.entry_mt5_login.insert(0, str(settings.mt5.login))

        self.entry_mt5_pwd.delete(0, tk.END)
        self.entry_mt5_pwd.insert(0, settings.mt5.password)

        self.entry_mt5_server.delete(0, tk.END)
        self.entry_mt5_server.insert(0, settings.mt5.server)

        self.entry_mt5_path.delete(0, tk.END)
        if settings.mt5.path:
            self.entry_mt5_path.insert(0, settings.mt5.path)

        if settings.mt5.simulation_mode:
            self.switch_sim.select()
        else:
            self.switch_sim.deselect()

        # Strategy combo
        if settings.active_strategy == "gold":
            self.combo_strategy.set("Gold Order Flow (Top-Class Imbalance & Walls)")
        elif settings.active_strategy == "whale":
            self.combo_strategy.set("Whale Order Flow (Crypto / BTC)")
        else:
            self.combo_strategy.set("Auto-Detect (Gold / BTC)")

        ex_val = settings.exchange.exchange.lower()
        if ex_val in ("all", "multi", "tri-exchange"):
            self.combo_exchange.set("All (Binance + Bybit + Coinbase)")
        elif ex_val == "bybit":
            self.combo_exchange.set("Bybit")
        elif ex_val == "coinbase":
            self.combo_exchange.set("Coinbase")
        else:
            self.combo_exchange.set("Binance")

        if settings.exchange.market_type == "spot":
            self.combo_mkt.set("Spot")
        else:
            self.combo_mkt.set("Linear Futures (USDT)")

        self.entry_crypto_symbol.delete(0, tk.END)
        self.entry_crypto_symbol.insert(0, settings.exchange.crypto_symbol)

        self.entry_mt5_symbol.delete(0, tk.END)
        self.entry_mt5_symbol.insert(0, settings.exchange.mt5_symbol)

        self.entry_api_key.delete(0, tk.END)
        self.entry_api_key.insert(0, settings.exchange.api_key)

        self._load_ai_fields(settings.ai.get_active_profile())

    def _collect_ai_profile_from_fields(self) -> AIProviderProfile:
        return AIProviderProfile(
            name=self.entry_ai_name.get().strip() or "Custom AI",
            provider_type=self.combo_ai_type.get().strip().lower() or "custom",
            base_url=self.entry_ai_url.get().strip() or "https://api.meta.ai/v1",
            model=self.entry_ai_model.get().strip() or "muse-spark-1.3",
            api_key=self.entry_ai_key.get().strip(),
            api_format=self.combo_ai_format.get().strip() or "openai_chat",
            enabled=True,
        )

    def _commit_ai_fields_to_settings(self) -> AIProviderProfile:
        prof = self._collect_ai_profile_from_fields()
        self.settings.ai.upsert_profile(prof)
        self.settings.ai.active_profile = prof.name
        iv_txt = self.combo_ai_interval.get().strip()
        if iv_txt.endswith("s") and iv_txt[:-1].isdigit():
            self.settings.ai.auto_analyze_interval_sec = float(int(iv_txt[:-1]))
        else:
            self.settings.ai.auto_analyze_interval_sec = 0.0
        self.settings.ai.require_ai_alignment_for_auto_trade = bool(self.switch_ai_gate.get())
        names = [p.name for p in self.settings.ai.profiles]
        self.combo_ai_profile.configure(values=names)
        self.combo_ai_profile.set(prof.name)
        return prof

    def _load_ai_fields(self, prof: AIProviderProfile) -> None:
        names = [p.name for p in self.settings.ai.profiles] or [prof.name]
        self.combo_ai_profile.configure(values=names)
        self.combo_ai_profile.set(prof.name if prof.name in names else names[0])
        self.combo_ai_type.set(prof.provider_type if prof.provider_type in PROVIDER_SPECS else "custom")
        self.entry_ai_name.delete(0, tk.END)
        self.entry_ai_name.insert(0, prof.name)
        self.combo_ai_format.set(prof.api_format)
        self.entry_ai_url.delete(0, tk.END)
        self.entry_ai_url.insert(0, prof.base_url)
        self.entry_ai_model.delete(0, tk.END)
        self.entry_ai_model.insert(0, prof.model)
        self.entry_ai_key.delete(0, tk.END)
        self.entry_ai_key.insert(0, prof.api_key)

        sec = int(round(float(getattr(self.settings.ai, "auto_analyze_interval_sec", 0.0) or 0.0)))
        self.combo_ai_interval.set(f"{sec}s" if f"{sec}s" in ("60s", "180s", "300s") else "Manual (Off)")
        if getattr(self.settings.ai, "require_ai_alignment_for_auto_trade", False):
            self.switch_ai_gate.select()
        else:
            self.switch_ai_gate.deselect()

    def _on_select_ai_profile(self, profile_name: str) -> None:
        prof = self.settings.ai.get_active_profile(profile_name)
        self.settings.ai.active_profile = prof.name
        self._load_ai_fields(prof)

    def _on_ai_preset_type_changed(self, ptype: str) -> None:
        spec = PROVIDER_SPECS.get(ptype.lower(), PROVIDER_SPECS["custom"])
        self.entry_ai_name.delete(0, tk.END)
        self.entry_ai_name.insert(0, spec["label"])
        self.entry_ai_url.delete(0, tk.END)
        self.entry_ai_url.insert(0, spec["base_url"])
        self.entry_ai_model.delete(0, tk.END)
        self.entry_ai_model.insert(0, spec["model"])
        self.combo_ai_format.set(spec["api_format"])

    def _on_save_ai_profile(self) -> None:
        prof = self._commit_ai_fields_to_settings()
        self.settings.save_to_file()
        self.lbl_ai_test_status.configure(
            text=f"✓ Saved AI Profile '{prof.name}' ({prof.model}) and set active on chart.",
            text_color=theme.ACCENT_GREEN,
        )
        if self.on_save:
            self.on_save(self.settings)

    def _on_test_ai_clicked(self) -> None:
        if self._is_testing_ai:
            return
        prof = self._collect_ai_profile_from_fields()
        self._is_testing_ai = True
        self.btn_test_ai.configure(text="⏳ Testing AI...", state="disabled")
        self.lbl_ai_test_status.configure(text=f"Connecting to {prof.name} ({prof.base_url})...", text_color=theme.ACCENT_AMBER)

        def _worker() -> None:
            advisor = MultiAIAdvisor(settings=self.settings)
            self._pending_ai_test = advisor.test_connection(prof)

        try:
            self.after(200, self._poll_ai_test_result)
        except Exception:
            pass
        threading.Thread(target=_worker, daemon=True).start()

    def _poll_ai_test_result(self) -> None:
        if self._pending_ai_test is None:
            if self._is_testing_ai:
                try:
                    if self.winfo_exists():
                        self.after(200, self._poll_ai_test_result)
                except Exception:
                    pass
            return
        res = self._pending_ai_test
        self._pending_ai_test = None
        self._is_testing_ai = False
        self.btn_test_ai.configure(text="⚡ Test AI Connection", state="normal")
        if res.get("success"):
            self.lbl_ai_test_status.configure(
                text=f"● CONNECTED: {res.get('provider')} ({res.get('model')}) in {res.get('latency_ms')}ms",
                text_color=theme.ACCENT_GREEN,
            )
        else:
            self.lbl_ai_test_status.configure(
                text=f"● FAILED ({res.get('provider')}): {res.get('error')}",
                text_color=theme.ACCENT_RED,
            )

