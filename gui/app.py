"""
Main Application Window for VetegaBot.
Institutional dark design with asynchronous background event loop and responsive tabs.
"""

from __future__ import annotations
import asyncio
import logging
import threading
import time
from queue import Queue, Empty
from typing import Optional, Dict, Any
import customtkinter as ctk

from config.settings import AppSettings
from core_engine import CoreTradingEngine
from gui.tabs.market_tab import MarketTab
from gui.tabs.risk_tab import RiskTab
from gui.tabs.config_tab import ConfigTab
from gui.tabs.terminal_tab import TerminalTab
import gui.theme as theme
from gui.log_handler import QueueLogHandler

logger = logging.getLogger("VetegaBot.App")


class VetegaBotApp(ctk.CTk):
    """
    Standalone Windows/Desktop GUI for Autonomous Institutional Order Flow Trading.
    """

    def __init__(self, settings_path: Optional[str] = None):
        super().__init__()

        # Appearance configuration
        ctk.set_appearance_mode("Dark")
        ctk.set_default_color_theme("blue")

        self.title("VetegaBot — Autonomous Institutional Order Flow Trading Terminal")
        self.geometry("1260x840")
        self.minsize(1080, 720)
        self.configure(fg_color=theme.BG_DARK)

        # Settings
        self.settings = AppSettings.load_from_file(settings_path)

        # Event Queue for communication between background asyncio loop and GUI thread
        self.ui_queue: Queue = Queue()

        # Connect logger to GUI queue
        self._setup_logging()

        # Core Trading Engine
        self.engine = CoreTradingEngine(settings=self.settings, ui_event_queue=self.ui_queue)

        # Background asyncio thread & loop
        self.bg_thread: Optional[threading.Thread] = None
        self.bg_loop: Optional[asyncio.AbstractEventLoop] = None
        self.is_trading_active = False

        # Build UI layout
        self._build_header()
        self._build_tabs()
        self._build_footer()

        # Intercept window close
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Schedule recurring event drain on main GUI thread
        self.after(50, self._process_event_queue)

    def _setup_logging(self) -> None:
        handler = QueueLogHandler(self.ui_queue)
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S")
        handler.setFormatter(formatter)
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        root_logger.addHandler(handler)

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=0, height=68)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        # Left Branding
        brand_frame = ctk.CTkFrame(header, fg_color="transparent")
        brand_frame.pack(side="left", padx=20, pady=12)

        lbl_logo = ctk.CTkLabel(
            brand_frame,
            text="VETEGABOT",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=22, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        lbl_logo.pack(side="left")

        lbl_tag = ctk.CTkLabel(
            brand_frame,
            text="INSTITUTIONAL L2 TERMINAL",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        )
        lbl_tag.pack(side="left", padx=(10, 0), pady=(4, 0))

        # Right Status & Start/Stop Controls
        controls_frame = ctk.CTkFrame(header, fg_color="transparent")
        controls_frame.pack(side="right", padx=20, pady=12)

        # Connection Status Pill
        self.lbl_status_pill = ctk.CTkLabel(
            controls_frame,
            text="● OFFLINE",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=12, weight="bold"),
            text_color=theme.ACCENT_RED,
        )
        self.lbl_status_pill.pack(side="left", padx=(0, 20))

        # Master Start / Stop Button
        self.btn_master_toggle = ctk.CTkButton(
            controls_frame,
            text="START AUTONOMOUS TRADING",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
            fg_color=theme.ACCENT_GREEN,
            hover_color="#059669",
            text_color="#FFFFFF",
            height=38,
            width=240,
            command=self._on_toggle_trading,
        )
        self.btn_master_toggle.pack(side="left")

    def _build_tabs(self) -> None:
        self.tabview = ctk.CTkTabview(
            self,
            fg_color=theme.BG_DARK,
            segmented_button_fg_color=theme.BG_PANEL,
            segmented_button_selected_color=theme.ACCENT_CYAN,
            segmented_button_selected_hover_color=theme.ACCENT_CYAN_HOVER,
            segmented_button_unselected_color=theme.BG_CARD,
            segmented_button_unselected_hover_color=theme.HOVER_COLOR,
            text_color=theme.TEXT_PRIMARY,  # High-contrast crisp white tab text!
        )
        self.tabview.pack(fill="both", expand=True, padx=12, pady=6)

        # Create Tab Pages
        tab_market = self.tabview.add("Live Market")
        tab_risk = self.tabview.add("Risk Settings")
        tab_config = self.tabview.add("Configuration")
        tab_terminal = self.tabview.add("Terminal / Logs")

        # Configure tab button typography
        try:
            self.tabview._segmented_button.configure(
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=13, weight="bold"),
                height=36,
            )
        except Exception:
            pass

        # Instantiate Tabs
        self.market_tab = MarketTab(tab_market, settings=self.settings)
        self.market_tab.pack(fill="both", expand=True)

        self.risk_tab = RiskTab(
            tab_risk,
            settings=self.settings,
            on_save=self._on_settings_saved,
        )
        self.risk_tab.pack(fill="both", expand=True)

        self.config_tab = ConfigTab(
            tab_config,
            settings=self.settings,
            on_save=self._on_settings_saved,
            on_test_mt5=self._on_test_mt5_connection,
        )
        self.config_tab.pack(fill="both", expand=True)

        self.terminal_tab = TerminalTab(
            tab_terminal,
            settings=self.settings,
            on_emergency_close=self._on_emergency_close,
        )
        self.terminal_tab.pack(fill="both", expand=True)

        self.tabview.set("Live Market")

    def _build_footer(self) -> None:
        footer = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=0, height=32)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)

        self.lbl_footer_status = ctk.CTkLabel(
            footer,
            text="Ready. Configure MT5 & Risk parameters, then press Start Autonomous Trading.",
            font=ctk.CTkFont(size=11),
            text_color=theme.TEXT_SECONDARY,
        )
        self.lbl_footer_status.pack(side="left", padx=15)

        lbl_version = ctk.CTkLabel(
            footer,
            text="v1.0.0 Institutional Release | Standalone Edition",
            font=ctk.CTkFont(size=10),
            text_color=theme.TEXT_MUTED,
        )
        lbl_version.pack(side="right", padx=15)

    def _on_settings_saved(self, new_settings: AppSettings) -> None:
        self.settings = new_settings
        self.terminal_tab.append_log("INFO", "Settings successfully saved to user configuration.")

    def _on_test_mt5_connection(self, mt5_data: Optional[Dict[str, Any]] = None) -> None:
        """Test MT5 connection with live diagnostics and feedback."""
        from config.settings import MT5Config
        if mt5_data:
            test_config = MT5Config(**mt5_data)
        else:
            test_config = self.settings.mt5

        self.terminal_tab.append_log(
            "INFO",
            f"Testing connection to MT5 (Server: {test_config.server}, Login: {test_config.login})..."
        )

        def _test():
            from execution.mt5_bridge import MT5ExecutionBridge
            bridge = MT5ExecutionBridge(test_config)
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                result = loop.run_until_complete(bridge.test_connection())
            finally:
                loop.close()

            # Push result to UI queue for main-thread rendering
            self.ui_queue.put({
                "type": "MT5_TEST_RESULT",
                "data": result,
            })

        threading.Thread(target=_test, daemon=True).start()

    def _on_emergency_close(self) -> None:
        self.terminal_tab.append_log("WARN", "EMERGENCY: User clicked panic close all positions!")
        if self.bg_loop and self.engine.is_running:
            async def _close():
                positions = await self.engine.execution.bridge.get_open_positions()
                for p in positions:
                    await self.engine.execution.bridge.close_position(p["ticket"])
            asyncio.run_coroutine_threadsafe(_close(), self.bg_loop)

    def _on_toggle_trading(self) -> None:
        if not self.is_trading_active:
            self._start_trading()
        else:
            self._stop_trading()

    def _start_trading(self) -> None:
        self.is_trading_active = True
        self.btn_master_toggle.configure(
            text="STOP TRADING",
            fg_color=theme.ACCENT_RED,
            hover_color="#DC2626",
            text_color="#FFFFFF",
        )
        self.lbl_status_pill.configure(text="● ONLINE", text_color=theme.ACCENT_GREEN)
        self.lbl_footer_status.configure(text=f"Autonomous trading ACTIVE on {self.settings.exchange.crypto_symbol} -> {self.settings.exchange.mt5_symbol}")
        self.terminal_tab.append_log("INFO", "Starting background institutional trading engine...")

        # Start Asyncio worker thread
        self.bg_thread = threading.Thread(target=self._run_async_worker, daemon=True)
        self.bg_thread.start()

    def _stop_trading(self) -> None:
        self.is_trading_active = False
        self.btn_master_toggle.configure(
            text="START AUTONOMOUS TRADING",
            fg_color=theme.ACCENT_GREEN,
            hover_color="#059669",
            text_color="#FFFFFF",
        )
        self.lbl_status_pill.configure(text="● STOPPED", text_color=theme.ACCENT_RED)
        self.lbl_footer_status.configure(text="Trading stopped.")
        self.terminal_tab.append_log("INFO", "Stopping background trading engine...")

        if self.bg_loop:
            asyncio.run_coroutine_threadsafe(self.engine.stop(), self.bg_loop)

    def _run_async_worker(self) -> None:
        """Background thread executing the asyncio event loop."""
        self.bg_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.bg_loop)
        try:
            self.bg_loop.run_until_complete(self.engine.start())
            self.bg_loop.run_forever()
        except Exception as e:
            logger.error(f"Background worker loop exception: {e}")
        finally:
            self.bg_loop.close()

    def _process_event_queue(self) -> None:
        """Drain events posted to ui_queue from background engine."""
        drained_count = 0
        while drained_count < 100:  # Prevent UI starvation
            try:
                event = self.ui_queue.get_nowait()
                drained_count += 1
                self._dispatch_ui_event(event)
            except Empty:
                break

        # Re-schedule
        self.after(50, self._process_event_queue)

    def _dispatch_ui_event(self, event: Dict[str, Any]) -> None:
        e_type = event.get("type", "")
        data = event.get("data", {})

        if e_type == "MARKET_DATA":
            self.market_tab.update_market_data(data)

        elif e_type == "SIGNAL_GENERATED":
            self.market_tab.display_signal(data)
            self.terminal_tab.append_log("TRADE", f"SIGNAL GENERATED: {data.get('signal_type')} @ ${data.get('price'):,.2f} | {data.get('reason')}")

        elif e_type == "FEED_STATUS":
            status = data.get("status", "")
            detail = data.get("detail", "")
            if status == "CONNECTED":
                self.lbl_status_pill.configure(text="● ONLINE", text_color=theme.ACCENT_GREEN)
            elif status == "RECONNECTING":
                self.lbl_status_pill.configure(text="● RECONNECTING", text_color=theme.ACCENT_AMBER)
            elif status == "DISCONNECTED":
                self.lbl_status_pill.configure(text="● OFFLINE", text_color=theme.ACCENT_RED)
            self.lbl_footer_status.configure(text=f"Feed: {detail}")

        elif e_type == "MT5_TEST_RESULT":
            # Update Configuration Tab live feedback card
            self.config_tab.display_test_result(data)
            success = data.get("success", False)
            if success:
                self.terminal_tab.update_account(data)
                self.terminal_tab.append_log(
                    "INFO",
                    f"MT5 Verification Passed: Account #{data.get('login')} on {data.get('server')} (Balance: ${data.get('balance', 0):,.2f})"
                )
            else:
                self.terminal_tab.append_log("ERROR", f"MT5 Verification Failed: {data.get('error')}")

        elif e_type == "ACCOUNT_UPDATE":
            self.terminal_tab.update_account(data)

        elif e_type == "ORDER_EVENT":
            ev_type = data.get("type", "")
            ticket = data.get("ticket", "")
            sym = data.get("symbol", "")
            self.terminal_tab.append_log("TRADE", f"ORDER EVENT: {ev_type} Ticket #{ticket} {sym} - {data}")

        elif e_type == "LOG_ENTRY":
            level = event.get("level", "INFO")
            msg = event.get("message", "")
            self.terminal_tab.append_log(level, msg)

    def _on_close(self) -> None:
        """Clean shutdown when application window is closed."""
        if self.is_trading_active:
            self._stop_trading()
        self.destroy()
