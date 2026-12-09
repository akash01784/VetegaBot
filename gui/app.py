"""
Main Application Window for VetegaBot.
Institutional dark design with asynchronous background event loop and responsive tabs.
"""

from __future__ import annotations
import asyncio
import logging
import math
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from queue import Queue, Empty
from typing import Optional, Dict, Any
import customtkinter as ctk

from config.settings import AppSettings
from core_engine import CoreTradingEngine
from gui.tabs.chart_tab import ChartTab
from gui.tabs.market_tab import MarketTab
from gui.tabs.risk_tab import RiskTab
from gui.tabs.config_tab import ConfigTab
from gui.tabs.terminal_tab import TerminalTab
from gui.tabs.day_trader_tab import DayTraderTab
from gui.tabs.tabula_tab import TimeTabulaTab
import gui.theme as theme
from gui.log_handler import QueueLogHandler

logger = logging.getLogger("SecretTrading.App")


def _hex_color(r: float, g: float, b: float) -> str:
    return f"#{int(max(0, min(255, r))):02x}{int(max(0, min(255, g))):02x}{int(max(0, min(255, b))):02x}"


def _interpolate_palette(palette: list, t: float) -> str:
    """Smooth cyclic interpolation across RGB color grading stops."""
    t = t % 1.0
    n = len(palette)
    idx = int(t * n)
    next_idx = (idx + 1) % n
    frac = (t * n) - idx
    c1 = palette[idx]
    c2 = palette[next_idx]
    r = c1[0] + (c2[0] - c1[0]) * frac
    g = c1[1] + (c2[1] - c1[1]) * frac
    b = c1[2] + (c2[2] - c1[2]) * frac
    return _hex_color(r, g, b)


class AnimatedSecretTradingLogo(ctk.CTkFrame):
    """
    High-End Dynamic Animated Branding Header for 'SECRET TRADING'.
    Features:
    - Multi-stop cinematic color grading:
      * 'SECRET': Luxury Radiant Gold -> Fiery Amber -> Sunset Rose
      * 'TRADING': High-Voltage Laser Cyan -> Sky Blue -> Neon Indigo -> Diamond Ice
      * '//': Cyber Emerald accent spark
    - Dual-phase liquid wave motion (each word bobs with a fluid phase offset).
    - Glowing neon shadow backdrop for each word.
    - Pulsing breathing tech underline.
    """

    # Luxury warm fire/gold palette for SECRET
    SECRET_PALETTE = [
        (255, 215, 0),    # Radiant Gold
        (245, 158, 11),    # Amber
        (255, 87, 34),     # Coral Flame
        (236, 72, 153),    # Sunset Pink
        (251, 191, 36),    # Sunburst Gold
    ]

    # Futuristic institutional cyber cyan/diamond palette for TRADING
    TRADING_PALETTE = [
        (0, 229, 255),     # Laser Electric Cyan
        (56, 189, 248),    # Sky Blue
        (129, 140, 248),   # Neon Indigo
        (52, 211, 153),    # Emerald Mint
        (165, 243, 252),   # Diamond Ice
    ]

    def __init__(self, parent, **kwargs):
        super().__init__(parent, fg_color="transparent", **kwargs)
        self.canvas_w = 295
        self.canvas_h = 48
        self.phase = 0.0
        self.amplitude = 3.6  # Smooth vertical float excursion
        self.base_y = 23.0

        self.canvas = tk.Canvas(
            self,
            width=self.canvas_w,
            height=self.canvas_h,
            bg=theme.BG_PANEL,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(side="left", fill="both", expand=True)

        # 1. Glowing Shadow Layers
        self.shadow_secret = self.canvas.create_text(
            68, self.base_y + 1.5,
            text="SECRET",
            font=(theme.FONT_FAMILY, 20, "bold"),
            fill="#451A03",  # Deep ember shadow
            anchor="center",
        )
        self.shadow_divider = self.canvas.create_text(
            138, self.base_y + 1.2,
            text="//",
            font=(theme.FONT_FAMILY, 15, "bold"),
            fill="#064E3B",
            anchor="center",
        )
        self.shadow_trading = self.canvas.create_text(
            214, self.base_y + 1.5,
            text="TRADING",
            font=(theme.FONT_FAMILY, 20, "bold"),
            fill="#042F2E",  # Deep teal shadow
            anchor="center",
        )

        # 2. Main High-Definition Text Elements
        self.text_secret = self.canvas.create_text(
            68, self.base_y,
            text="SECRET",
            font=(theme.FONT_FAMILY, 20, "bold"),
            fill="#FFD700",
            anchor="center",
        )
        self.text_divider = self.canvas.create_text(
            138, self.base_y,
            text="//",
            font=(theme.FONT_FAMILY, 15, "bold"),
            fill="#10B981",
            anchor="center",
        )
        self.text_trading = self.canvas.create_text(
            214, self.base_y,
            text="TRADING",
            font=(theme.FONT_FAMILY, 20, "bold"),
            fill="#00E5FF",
            anchor="center",
        )

        # 3. Dynamic Animated Gradient Accent Underline
        self.line_accent = self.canvas.create_line(
            24, self.base_y + 17, 276, self.base_y + 17,
            fill="#00E5FF",
            width=2,
            capstyle="round",
        )

        self._animate()

    def _animate(self) -> None:
        try:
            self.phase += 0.06
            two_pi = 2.0 * math.pi

            # Dual-Phase Fluid Wave Physics:
            # Word 1 (SECRET) leads the wave
            y_secret = self.base_y + (math.sin(self.phase) * self.amplitude)
            # Divider follows slightly
            y_div = self.base_y + (math.sin(self.phase + 0.40) * (self.amplitude * 0.7))
            # Word 2 (TRADING) trails in a liquid undulating motion
            y_trading = self.base_y + (math.sin(self.phase + 0.80) * self.amplitude)

            # Update coordinates (both shadow and text)
            self.canvas.coords(self.text_secret, 68, y_secret)
            self.canvas.coords(self.shadow_secret, 68, y_secret + 1.5)

            self.canvas.coords(self.text_divider, 138, y_div)
            self.canvas.coords(self.shadow_divider, 138, y_div + 1.2)

            self.canvas.coords(self.text_trading, 214, y_trading)
            self.canvas.coords(self.shadow_trading, 214, y_trading + 1.5)

            # Continuous Cinematic Color Grading Cycles:
            t_secret = (self.phase / two_pi) % 1.0
            t_trading = ((self.phase / two_pi) + 0.35) % 1.0
            col_secret = _interpolate_palette(self.SECRET_PALETTE, t_secret)
            col_trading = _interpolate_palette(self.TRADING_PALETTE, t_trading)

            self.canvas.itemconfig(self.text_secret, fill=col_secret)
            self.canvas.itemconfig(self.text_trading, fill=col_trading)

            # Divider glow pulse
            div_pulse = (math.sin(self.phase * 2.0) + 1.0) / 2.0
            div_col = "#34D399" if div_pulse > 0.5 else "#059669"
            self.canvas.itemconfig(self.text_divider, fill=div_col)

            # Dynamic breathing underline
            line_pulse = (math.sin(self.phase * 1.5) + 1.0) / 2.0
            line_w = 230 + (line_pulse * 26.0)
            mid_x = 142.0
            x1 = mid_x - (line_w / 2.0)
            x2 = mid_x + (line_w / 2.0)
            self.canvas.coords(self.line_accent, x1, self.base_y + 17, x2, self.base_y + 17)
            self.canvas.itemconfig(self.line_accent, fill=col_trading)

        except Exception:
            pass

        self.after(30, self._animate)


class SecretTradingApp(ctk.CTk):
    """
    Standalone Windows/Desktop GUI for Autonomous Institutional Order Flow Trading.
    Branded as Secret Trading.
    """

    def __init__(self, settings_path: Optional[str] = None):
        super().__init__()

        # Appearance configuration
        ctk.set_appearance_mode("Dark")
        ctk.set_default_color_theme("blue")

        self.title("Secret Trading - Autonomous Institutional Order Flow Terminal")
        self.geometry("1280x820")
        self.resizable(True, True)
        self.minsize(600, 400)
        self.configure(fg_color=theme.BG_DARK)
        self._is_chart_expanded = False
        self.after(80, self._maximize_on_launch)

        # Settings
        self.settings = AppSettings.load_from_file(settings_path)

        # Event Queue for communication between background asyncio loop and GUI thread
        self.ui_queue: Queue = Queue()

        # Connect logger to GUI queue
        self._setup_logging()

        # Core Trading Engine (with persistent Brain memory in config/brain_memory.json)
        brain_mem_path = Path(__file__).resolve().parent.parent / "config" / "brain_memory.json"
        self.engine = CoreTradingEngine(
            settings=self.settings,
            ui_event_queue=self.ui_queue,
            brain_memory_path=brain_mem_path,
        )

        # Background asyncio thread & loop
        self.bg_thread: Optional[threading.Thread] = None
        self.bg_loop: Optional[asyncio.AbstractEventLoop] = None
        self.is_trading_active = False

        # Build UI layout
        self._build_header()
        self._build_kpi_bar()
        self._build_tabs()
        self._build_footer()

        # Intercept window close
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Schedule recurring event drain on main GUI thread
        self.after(50, self._process_event_queue)
        self.after(500, self._poll_dashboard_stats)

    def _setup_logging(self) -> None:
        handler = QueueLogHandler(self.ui_queue)
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S")
        handler.setFormatter(formatter)
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        root_logger.addHandler(handler)

    def _maximize_on_launch(self) -> None:
        try:
            if self.winfo_exists():
                self.state("zoomed")
        except Exception:
            pass

    def toggle_chart_fullscreen(self, expand: Optional[bool] = None) -> bool:
        """Collapse/restore top header, KPI ribbon, and footer to maximize Live Chart workspace."""
        target = (not self._is_chart_expanded) if expand is None else bool(expand)
        self._is_chart_expanded = target
        try:
            if target:
                self._header_frame.pack_forget()
                self._kpi_frame.pack_forget()
                self._footer_frame.pack_forget()
            else:
                self._tabview_ref_pack_reset()
        except Exception:
            pass
        return self._is_chart_expanded

    def _tabview_ref_pack_reset(self) -> None:
        self.tabview.pack_forget()
        self._header_frame.pack(fill="x", side="top")
        self._kpi_frame.pack(fill="x", side="top", padx=8, pady=(3, 0))
        self._footer_frame.pack(fill="x", side="bottom")
        self.tabview.pack(fill="both", expand=True, padx=6, pady=(2, 2))

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=0, height=40)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)
        self._header_frame = header

        # Left Branding with Animated Up-Down Floating Text
        brand_frame = ctk.CTkFrame(header, fg_color="transparent")
        brand_frame.pack(side="left", padx=10, pady=2)

        self.logo_anim = AnimatedSecretTradingLogo(brand_frame)
        self.logo_anim.pack(side="left")

        lbl_tag = ctk.CTkLabel(
            brand_frame,
            text="INSTITUTIONAL L2 TERMINAL",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=10, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        )
        lbl_tag.pack(side="left", padx=(6, 0), pady=(1, 0))

        # Right Status & Start/Stop Controls
        controls_frame = ctk.CTkFrame(header, fg_color="transparent")
        controls_frame.pack(side="right", padx=10, pady=4)

        # Connection Status Pill
        self.lbl_status_pill = ctk.CTkLabel(
            controls_frame,
            text="\u25cf OFFLINE",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11, weight="bold"),
            text_color=theme.ACCENT_RED,
        )
        self.lbl_status_pill.pack(side="left", padx=(0, 12))

        # Master Start / Stop Button
        self.btn_master_toggle = ctk.CTkButton(
            controls_frame,
            text="START AUTONOMOUS TRADING",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color=theme.ACCENT_GREEN,
            hover_color="#059669",
            text_color="#FFFFFF",
            height=28,
            width=210,
            command=self._on_toggle_trading,
        )
        self.btn_master_toggle.pack(side="left")

        # Restart Bot Button (reloads updated settings/code cleanly into a new GUI process)
        self.btn_restart_bot = ctk.CTkButton(
            controls_frame,
            text="↻ Restart",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color=theme.BG_INPUT,
            hover_color=theme.HOVER_COLOR,
            border_width=1,
            border_color=theme.ACCENT_AMBER,
            text_color=theme.ACCENT_AMBER,
            height=28,
            width=78,
            command=self._on_restart_bot,
        )
        self.btn_restart_bot.pack(side="left", padx=(8, 0))

    def _build_kpi_bar(self) -> None:
        """Top-level live Account & Performance KPI bar visible across all tabs."""
        kpi_bar = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=6,
            border_width=1,
            border_color=theme.BORDER_COLOR,
            height=36,
        )
        kpi_bar.pack(fill="x", side="top", padx=6, pady=(2, 0))
        kpi_bar.pack_propagate(False)
        self._kpi_frame = kpi_bar
        for i in range(5):
            kpi_bar.grid_columnconfigure(i, weight=1)

        def _make_kpi_cell(col: int, title: str, initial_val: str, color: str):
            cell = ctk.CTkFrame(kpi_bar, fg_color="transparent")
            cell.grid(row=0, column=col, padx=8, pady=1, sticky="w")
            ctk.CTkLabel(
                cell,
                text=title,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=8, weight="bold"),
                text_color=theme.TEXT_SECONDARY,
            ).pack(anchor="w")
            lbl_val = ctk.CTkLabel(
                cell,
                text=initial_val,
                font=ctk.CTkFont(family=theme.MONO_FONT, size=12, weight="bold"),
                text_color=color,
            )
            lbl_val.pack(anchor="w")
            return lbl_val

        self.lbl_kpi_balance = _make_kpi_cell(0, "MAIN BALANCE", "$0.00", theme.TEXT_PRIMARY)
        self.lbl_kpi_daily_pnl = _make_kpi_cell(1, "DAILY PROFIT / LOSS", "$+0.00", theme.ACCENT_GREEN)
        self.lbl_kpi_total_pnl = _make_kpi_cell(2, "TOTAL PROFIT / LOSS", "$+0.00", theme.ACCENT_GREEN)
        self.lbl_kpi_profit_ratio = _make_kpi_cell(3, "PROFIT RATIO", "0.0% (0W/0L) | PF 0.00", theme.ACCENT_CYAN)
        self.lbl_kpi_active_loss = _make_kpi_cell(4, "ACTIVE LOSS AMOUNT", "$0.00", theme.TEXT_SECONDARY)

    def _update_kpi_bar(self, data: Dict[str, Any]) -> None:
        """Update dashboard KPI ribbon with live balance, daily/total P&L, profit ratio, and active loss."""
        if not hasattr(self, "lbl_kpi_balance"):
            return

        balance = float(data.get("balance", 0.0))
        self.lbl_kpi_balance.configure(text=f"${balance:,.2f}")

        if "daily_pnl" in data:
            daily_pnl = float(data.get("daily_pnl", 0.0))
            daily_color = theme.ACCENT_GREEN if daily_pnl >= 0 else theme.ACCENT_RED
            self.lbl_kpi_daily_pnl.configure(text=f"${daily_pnl:+,.2f}", text_color=daily_color)

        if "total_pnl" in data:
            total_pnl = float(data.get("total_pnl", 0.0))
            total_color = theme.ACCENT_GREEN if total_pnl >= 0 else theme.ACCENT_RED
            self.lbl_kpi_total_pnl.configure(text=f"${total_pnl:+,.2f}", text_color=total_color)

        if "win_rate" in data:
            win_rate = float(data.get("win_rate", 0.0))
            wins = int(data.get("win_count", 0))
            losses = int(data.get("loss_count", 0))
            pf = float(data.get("profit_factor", 0.0))
            ratio_color = theme.ACCENT_GREEN if win_rate >= 50.0 else (theme.ACCENT_AMBER if win_rate > 0 else theme.ACCENT_CYAN)
            self.lbl_kpi_profit_ratio.configure(
                text=f"{win_rate:.1f}% ({wins}W/{losses}L) | PF {pf:.2f}",
                text_color=ratio_color,
            )

        if "active_loss" in data:
            active_loss = float(data.get("active_loss", 0.0))
            loss_color = theme.ACCENT_RED if active_loss < 0 else theme.TEXT_SECONDARY
            self.lbl_kpi_active_loss.configure(text=f"${active_loss:,.2f}", text_color=loss_color)

    def _poll_dashboard_stats(self) -> None:
        """Background poll for MT5 dashboard metrics even before trading is started."""
        if not self.is_trading_active:
            def _fetch():
                try:
                    stats = self.engine.execution.bridge._sync_get_performance_stats()
                    if stats.get("connected") or self.engine.execution.bridge.use_mock:
                        positions = self.engine.execution.bridge._sync_get_open_positions()
                        stats["positions"] = positions
                        self.ui_queue.put({"type": "ACCOUNT_UPDATE", "data": stats})
                except Exception:
                    pass
            threading.Thread(target=_fetch, daemon=True).start()
        self.after(3000, self._poll_dashboard_stats)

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
        self.tabview.pack(fill="both", expand=True, padx=4, pady=(1, 1))

        # Create Tab Pages
        tab_chart = self.tabview.add("📊 Live Chart")
        tab_market = self.tabview.add("Order Flow Map")
        tab_risk = self.tabview.add("Risk Settings")
        tab_config = self.tabview.add("Configuration")
        tab_terminal = self.tabview.add("Terminal / Logs")
        tab_daytrader = self.tabview.add("Day Trader (11 Skills)")
        tab_tabula = self.tabview.add("🧭 Time Tabula")

        # Configure tab button typography
        try:
            self.tabview._segmented_button.configure(
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
                height=25,
            )
        except Exception:
            pass

        # Instantiate Tabs
        self.chart_tab = ChartTab(
            tab_chart,
            settings=self.settings,
            engine=self.engine,
            on_symbol_changed=self._on_settings_saved,
            on_toggle_expand=self.toggle_chart_fullscreen,
            on_ai_changed=self._on_ai_settings_saved,
        )
        self.chart_tab.pack(fill="both", expand=True)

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
            on_brain_audit=self._on_brain_audit,
        )
        self.terminal_tab.pack(fill="both", expand=True)

        self.day_trader_tab = DayTraderTab(tab_daytrader, engine=self.engine)
        self.day_trader_tab.pack(fill="both", expand=True)

        self.tabula_tab = TimeTabulaTab(tab_tabula, settings=self.settings, engine=self.engine)
        self.tabula_tab.pack(fill="both", expand=True)

        self.tabview.set("📊 Live Chart")

    def _build_footer(self) -> None:
        footer = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=0, height=20)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        self._footer_frame = footer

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

    def _on_ai_settings_saved(self, new_settings: AppSettings) -> None:
        """Sync updated AI profiles/keys without reloading active trading strategy."""
        self.settings = new_settings
        if hasattr(self.engine, "ai_advisor"):
            self.engine.ai_advisor.update_settings(new_settings)
        if hasattr(self, "config_tab"):
            self.config_tab.load_from_settings(new_settings)
        prof = new_settings.ai.get_active_profile()
        self.terminal_tab.append_log("INFO", f"AI Config updated: {prof.name} ({prof.model})")

    def _on_settings_saved(self, new_settings: AppSettings) -> None:
        self.settings = new_settings
        self.engine.reload_strategy(new_settings)
        if hasattr(self, "risk_tab"):
            self.risk_tab.load_from_settings(new_settings)
        if hasattr(self, "config_tab"):
            self.config_tab.load_from_settings(new_settings)
        if hasattr(self, "chart_tab") and hasattr(self.chart_tab, "refresh_ai_profiles"):
            self.chart_tab.refresh_ai_profiles(new_settings)
        strat_name = "GOLD Institutional Order Flow" if new_settings.is_gold_active() else "WHALE Order Flow"
        self.terminal_tab.append_log("INFO", f"Settings applied. Active Strategy: {strat_name} ({new_settings.exchange.crypto_symbol} -> {new_settings.exchange.mt5_symbol})")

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

    def _on_brain_audit(self) -> None:
        """Run on-demand MT5 & Strategy forensic audit from TradingBrain."""
        self.terminal_tab.append_log("INFO", "Running TradingBrain MT5 & Strategy Forensic Audit...")
        def _run():
            try:
                deals = self.engine.execution.bridge._sync_get_recent_deals(days=7)
                audit = self.engine.brain.audit_mt5_deals(deals)
                live = self.engine.brain.get_diagnostic_report()
                self.ui_queue.put({
                    "type": "ORDER_EVENT",
                    "data": {"type": "BRAIN_DIAGNOSIS", "audit": audit, "live": live},
                })
            except Exception as e:
                self.ui_queue.put({"type": "LOG_ENTRY", "level": "ERROR", "message": f"Brain audit error: {e}"})
        threading.Thread(target=_run, daemon=True).start()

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
        self.lbl_status_pill.configure(text="\u25cf ONLINE", text_color=theme.ACCENT_GREEN)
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
        self.lbl_status_pill.configure(text="\u25cf STOPPED", text_color=theme.ACCENT_RED)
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
            self.chart_tab.update_market_data(data)
            self.market_tab.update_market_data(data)

        elif e_type == "CANDLE_TICK":
            self.chart_tab.update_candle_tick(data)

        elif e_type == "SIGNAL_GENERATED":
            self.chart_tab.add_signal(data)
            self.market_tab.display_signal(data)
            self.terminal_tab.append_log("TRADE", f"SIGNAL GENERATED: {data.get('signal_type')} @ ${data.get('price'):,.2f} | {data.get('reason')}")

        elif e_type == "FEED_STATUS":
            status = data.get("status", "")
            detail = data.get("detail", "")
            if status == "CONNECTED":
                self.lbl_status_pill.configure(text="\u25cf ONLINE", text_color=theme.ACCENT_GREEN)
            elif status == "RECONNECTING":
                self.lbl_status_pill.configure(text="\u25cf RECONNECTING", text_color=theme.ACCENT_AMBER)
            elif status == "DISCONNECTED":
                self.lbl_status_pill.configure(text="\u25cf OFFLINE", text_color=theme.ACCENT_RED)
            self.lbl_footer_status.configure(text=f"Feed: {detail}")

        elif e_type == "MT5_TEST_RESULT":
            # Update Configuration Tab live feedback card
            self.config_tab.display_test_result(data)
            success = data.get("success", False)
            if success:
                self._update_kpi_bar(data)
                self.terminal_tab.update_account(data)
                self.terminal_tab.append_log(
                    "INFO",
                    f"MT5 Verification Passed: Account #{data.get('login')} on {data.get('server')} (Balance: ${data.get('balance', 0):,.2f})"
                )
            else:
                self.terminal_tab.append_log("ERROR", f"MT5 Verification Failed: {data.get('error')}")

        elif e_type == "ACCOUNT_UPDATE":
            self._update_kpi_bar(data)
            self.terminal_tab.update_account(data)
            if "positions" in data:
                self.terminal_tab.update_positions(data["positions"])

        elif e_type == "DAY_TRADER_PLAN":
            if hasattr(self, "day_trader_tab"):
                self.day_trader_tab._refresh_visual_cards()

        elif e_type == "DAY_TRADER_SKILLS_UPDATE":
            if hasattr(self, "day_trader_tab"):
                self.day_trader_tab.update_skill_report(data)

        elif e_type == "TABULA_UPDATE":
            if hasattr(self, "tabula_tab"):
                self.tabula_tab.update_tabula(data)
            if hasattr(self, "chart_tab"):
                self.chart_tab.update_tabula(data)

        elif e_type == "LIQUIDATION_EVENT":
            self.market_tab.display_liquidation(data)
            self.terminal_tab.append_log("WARN", f"LIQUIDATION INTERCEPTED: {data.get('side')} {data.get('volume')} {data.get('symbol')} @ ${data.get('price'):,.2f} (${data.get('notional_usd'):,.0f})")

        elif e_type == "ORDER_EVENT":
            ev_type = data.get("type", "")
            if ev_type == "BRAIN_DIAGNOSIS":
                audit = data.get("audit", {})
                live = data.get("live", {})
                playbooks = live.get("market_playbooks", {})
                self.terminal_tab.append_log(
                    "INFO",
                    f"🧠 BRAIN AUDIT: {audit.get('analyzed_trades', 0)} trades | "
                    f"Win Rate: {audit.get('win_rate', 0)}% | Net: ${audit.get('net_pnl', 0):+.2f} | "
                    f"Causes: {audit.get('failure_breakdown', {})} | "
                    f"Countermeasures: {audit.get('active_countermeasures', [])}"
                )
                for sym, pb in playbooks.items():
                    self.terminal_tab.append_log(
                        "INFO",
                        f"📋 BRAIN PLAYBOOK [{sym}]: Dir={pb.get('direction')} (Streak {pb.get('consistency_streak')}) | "
                        f"CB Largest Bid=${pb.get('cb_largest_bid_usd'):,.0f}@{pb.get('cb_largest_bid_price')} | "
                        f"CB Largest Ask=${pb.get('cb_largest_ask_usd'):,.0f}@{pb.get('cb_largest_ask_price')} | "
                        f"Plan={pb.get('action_plan')} | Ready={pb.get('ready_to_deploy')}"
                    )
            else:
                ticket = data.get("ticket", "")
                sym = data.get("symbol", "")
                self.terminal_tab.append_log("TRADE", f"ORDER EVENT: {ev_type} Ticket #{ticket} {sym} - {data}")

        elif e_type == "LOG_ENTRY":
            level = event.get("level", "INFO")
            msg = event.get("message", "")
            self.terminal_tab.append_log(level, msg)

    def _on_restart_bot(self) -> None:
        """Cleanly launch a fresh VetegaBot instance and close the current window."""
        project_root = Path(__file__).resolve().parent.parent
        run_script = project_root / "run.py"
        if hasattr(self, "terminal_tab"):
            self.terminal_tab.append_log("INFO", "Restarting VetegaBot terminal...")
        try:
            subprocess.Popen([sys.executable, str(run_script)], cwd=str(project_root))
        except Exception as exc:
            logger.error(f"Failed to relaunch VetegaBot: {exc}")
            if hasattr(self, "terminal_tab"):
                self.terminal_tab.append_log("ERROR", f"Restart failed: {exc}")
            return
        self.after(150, self._on_close)

    def _on_close(self) -> None:
        """Clean shutdown when application window is closed."""
        if self.is_trading_active:
            self._stop_trading()
        self.destroy()


# Backward compatibility alias
VetegaBotApp = SecretTradingApp

