"""
Terminal & Execution Logs Tab with Real-time Account Status and Live Positions.
Features high-contrast colorized console streams and broker telemetry.
"""

from __future__ import annotations
import tkinter as tk
import time
from typing import Dict, List, Any, Optional, Callable
import customtkinter as ctk

from config.settings import AppSettings
import gui.theme as theme


class TerminalTab(ctk.CTkFrame):
    """
    Console terminal displaying broker telemetry, live position executions,
    and scrolling colorized system logs.
    """

    def __init__(
        self,
        parent,
        settings: AppSettings,
        on_emergency_close: Optional[Callable[[], None]] = None,
        on_brain_audit: Optional[Callable[[], None]] = None,
        **kwargs,
    ):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.settings = settings
        self.on_emergency_close = on_emergency_close
        self.on_brain_audit = on_brain_audit
        self._build_ui()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # -----------------------------
        # Row 0: Broker Account Ribbon
        # -----------------------------
        ribbon = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=12,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        ribbon.grid(row=0, column=0, padx=15, pady=(15, 10), sticky="ew")
        for i in range(5):
            ribbon.grid_columnconfigure(i, weight=1)

        # Account Balance
        f1 = ctk.CTkFrame(ribbon, fg_color="transparent")
        f1.grid(row=0, column=0, padx=12, pady=10)
        ctk.CTkLabel(
            f1,
            text="ACCOUNT BALANCE",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        ).pack(anchor="w")
        self.lbl_acc_balance = ctk.CTkLabel(
            f1,
            text="$10,000.00",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=18, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_acc_balance.pack(anchor="w")

        # Equity
        f2 = ctk.CTkFrame(ribbon, fg_color="transparent")
        f2.grid(row=0, column=1, padx=12, pady=10)
        ctk.CTkLabel(
            f2,
            text="EQUITY",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        ).pack(anchor="w")
        self.lbl_acc_equity = ctk.CTkLabel(
            f2,
            text="$10,000.00",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=18, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        )
        self.lbl_acc_equity.pack(anchor="w")

        # Margin
        f3 = ctk.CTkFrame(ribbon, fg_color="transparent")
        f3.grid(row=0, column=2, padx=12, pady=10)
        ctk.CTkLabel(
            f3,
            text="USED MARGIN",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        ).pack(anchor="w")
        self.lbl_acc_margin = ctk.CTkLabel(
            f3,
            text="$0.00",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=18, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_acc_margin.pack(anchor="w")

        # Floating PnL
        f4 = ctk.CTkFrame(ribbon, fg_color="transparent")
        f4.grid(row=0, column=3, padx=12, pady=10)
        ctk.CTkLabel(
            f4,
            text="FLOATING PnL",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        ).pack(anchor="w")
        self.lbl_acc_pnl = ctk.CTkLabel(
            f4,
            text="$+0.00",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=18, weight="bold"),
            text_color=theme.ACCENT_GREEN,
        )
        self.lbl_acc_pnl.pack(anchor="w")

        # Emergency Close All Button
        self.btn_close_all = ctk.CTkButton(
            ribbon,
            text="🚨 PANIC: Close All",
            fg_color="#DC2626",
            hover_color="#B91C1C",
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            height=34,
            command=self._on_emergency_close_clicked,
        )
        self.btn_close_all.grid(row=0, column=4, padx=15, pady=10, sticky="e")

        # -----------------------------
        # Row 1: Active Positions View
        # -----------------------------
        pos_frame = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=12,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        pos_frame.grid(row=1, column=0, padx=15, pady=(0, 10), sticky="ew")

        ctk.CTkLabel(
            pos_frame,
            text="Active Broker Positions (MetaTrader 5)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        ).pack(anchor="w", padx=15, pady=(10, 5))

        self.box_positions = ctk.CTkTextbox(
            pos_frame,
            height=95,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=12),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        self.box_positions.pack(fill="x", padx=12, pady=(0, 10))
        self.box_positions.insert(tk.END, "No open MT5 positions currently active.\n")

        # -----------------------------
        # Row 2: Live Log Terminal
        # -----------------------------
        term_frame = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=12,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        term_frame.grid(row=2, column=0, padx=15, pady=(0, 15), sticky="nsew")

        term_top = ctk.CTkFrame(term_frame, fg_color="transparent")
        term_top.pack(fill="x", padx=15, pady=(10, 6))

        ctk.CTkLabel(
            term_top,
            text="Autonomous Institutional Terminal Log Feed",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        ).pack(side="left")

        btn_clear = ctk.CTkButton(
            term_top,
            text="Clear Console",
            width=100,
            height=28,
            fg_color=theme.HOVER_COLOR,
            hover_color=theme.BORDER_HIGHLIGHT,
            text_color=theme.TEXT_SECONDARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.clear_logs,
        )
        btn_clear.pack(side="right")

        self.btn_brain_audit = ctk.CTkButton(
            term_top,
            text="🧠 Brain Audit",
            width=110,
            height=28,
            fg_color=theme.ACCENT_CYAN,
            hover_color=theme.ACCENT_CYAN_HOVER,
            text_color="#000000",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_brain_audit_clicked,
        )
        self.btn_brain_audit.pack(side="right", padx=(0, 8))

        self.box_logs = ctk.CTkTextbox(
            term_frame,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            activate_scrollbars=True,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        self.box_logs.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        # Setup color tags
        try:
            raw_text = self.box_logs._textbox
            raw_text.tag_config("TIMESTAMP", foreground="#64748B")
            raw_text.tag_config("INFO", foreground="#38BDF8")
            raw_text.tag_config("TRADE", foreground="#10B981")
            raw_text.tag_config("WARN", foreground="#F59E0B")
            raw_text.tag_config("ERROR", foreground="#EF4444")
        except Exception:
            pass

    def _on_emergency_close_clicked(self) -> None:
        if self.on_emergency_close:
            self.on_emergency_close()

    def _on_brain_audit_clicked(self) -> None:
        if self.on_brain_audit:
            self.on_brain_audit()

    def update_account(self, acc: Dict[str, Any]) -> None:
        """Update account ribbon with latest figures."""
        balance = float(acc.get("balance", 0.0))
        equity = float(acc.get("equity", balance))
        margin = float(acc.get("margin", 0.0))
        floating_pnl = equity - balance

        self.lbl_acc_balance.configure(text=f"${balance:,.2f}")
        self.lbl_acc_equity.configure(text=f"${equity:,.2f}")
        self.lbl_acc_margin.configure(text=f"${margin:,.2f}")

        pnl_text = f"${floating_pnl:+,.2f}"
        pnl_color = theme.ACCENT_GREEN if floating_pnl >= 0 else theme.ACCENT_RED
        self.lbl_acc_pnl.configure(text=pnl_text, text_color=pnl_color)

    def update_positions(self, positions: List[Dict[str, Any]]) -> None:
        """Update positions text box."""
        self.box_positions.delete("1.0", tk.END)
        if not positions:
            self.box_positions.insert(tk.END, "No open MT5 positions currently active.\n")
            return

        header = f"{'TICKET':<10} {'SYMBOL':<10} {'TYPE':<6} {'LOTS':<8} {'OPEN':<12} {'SL':<12} {'TP':<12} {'PROFIT':<12}\n"
        header += "-" * 82 + "\n"
        self.box_positions.insert(tk.END, header)

        for p in positions:
            t_type = "BUY" if p.get("type", 0) == 0 else "SELL"
            pnl = p.get("profit", 0.0)
            row = (
                f"#{p.get('ticket', 0):<9} "
                f"{p.get('symbol', ''):<10} "
                f"{t_type:<6} "
                f"{p.get('volume', 0.0):<8.2f} "
                f"${p.get('price_open', 0.0):<11.2f} "
                f"${p.get('sl', 0.0):<11.2f} "
                f"${p.get('tp', 0.0):<11.2f} "
                f"${pnl:+,.2f}\n"
            )
            self.box_positions.insert(tk.END, row)

    def append_log(self, level: str, message: str) -> None:
        """Append log line to console with color badges."""
        ts = time.strftime("%H:%M:%S")
        try:
            raw_text = self.box_logs._textbox
            raw_text.insert(tk.END, f"{ts} ", "TIMESTAMP")
            if "ERROR" in level or "CRITICAL" in level:
                raw_text.insert(tk.END, "[ERROR] ", "ERROR")
            elif "WARN" in level:
                raw_text.insert(tk.END, "[WARN]  ", "WARN")
            elif "TRADE" in level or "ORDER" in level:
                raw_text.insert(tk.END, "[TRADE] ", "TRADE")
            else:
                raw_text.insert(tk.END, "[INFO]  ", "INFO")

            raw_text.insert(tk.END, f"{message}\n")
            raw_text.see(tk.END)
        except Exception:
            self.box_logs.insert(tk.END, f"{ts} [{level}] {message}\n")
            self.box_logs.see(tk.END)

    def clear_logs(self) -> None:
        self.box_logs.delete("1.0", tk.END)
