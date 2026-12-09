"""
Day Trader Desk Tab — Integrates all 11 Day-Trader Skills (A-to-Z) directly
into the VetegaBot GUI with:
1. Gold (GC=F -> XAUUSD) & Bitcoin (BTC-USD -> BTCUSD) Quick Presets
2. Graphical Visual Probability & Plan Dashboard (Target%, Stop%, Neither%, Entry/SL/TP)
3. Direct MetaTrader 5 Order Execution from approved skill plans.
"""

from __future__ import annotations
import asyncio
import json
import shlex
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from typing import Dict, List, Tuple, Optional, Any
import customtkinter as ctk

import gui.theme as theme
from algorithms.whale_strategy import TradeSignal
from algorithms.day_trader_data import MultiSourceCandleProvider, canonical_asset, resolve_mt5_symbol
from algorithms.day_trader_skills import DayTraderSkillSuite


class DayTraderTab(ctk.CTkFrame):
    """
    Interactive Day-Trader Desk exposing all 11 modular skills + Visual Dashboard + MT5 Bridge.
    """

    SKILLS_DIR = Path(__file__).resolve().parents[2] / ".agents" / "skills"
    TRADER_DIR = Path(__file__).resolve().parents[2] / "trader"

    SKILL_DEFS: List[Tuple[str, str, str, str]] = [
        ("scanner", "1. Scanner (Setups)", "trader-scanner/scan.py", "daily --symbols {symbol},GC=F,BTC-USD,SPY,QQQ,TSLA,NVDA,AAPL --show 20"),
        ("news", "2. News (Headlines/8-K)", "trader-news/news.py", "--tickers {symbol}"),
        ("entry", "3. Entry Timer (ORB)", "trader-entry/entry.py", "check {symbol} --write"),
        ("exit", "4. Exit Planner (SL/TP)", "trader-exit/exit.py", "plan --symbol {symbol} --write"),
        ("timemachine", "5. Time Machine (Sim)", "trader-timemachine/timemachine.py", "run --plan trader/plan.json --replays 2000 --write"),
        ("budget", "6. Budget Sizer", "trader-budget/size.py", "--plan trader/plan.json --write"),
        ("risk", "7. Risk Check (PASS/BLOCK)", "trader-risk/check.py", "--orders trader/orders.json"),
        ("broker", "8. Broker Ticket", "trader-broker/ticket.py", "show"),
        ("alerts", "9. Alerts & NYSE Clock", "trader-alerts/alerts.py", "clock"),
        ("analyst", "10. SEC Earnings Analyst", "trader-analyst/facts.py", "{symbol}"),
        ("pelosi", "11. Pelosi / Congress PTR", "trader-pelosi/ptr.py", "index --limit 15"),
    ]

    def __init__(self, parent, engine: Optional[Any] = None, **kwargs):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.engine = engine
        self._is_running = False
        self._local_provider = MultiSourceCandleProvider(
            bridge=self.engine.execution.bridge if self.engine else None
        )
        self._local_suite = DayTraderSkillSuite(provider=self._local_provider)
        self._ensure_trader_defaults()
        self._build_ui()
        self._refresh_visual_cards()

    def _get_skill_suite(self) -> DayTraderSkillSuite:
        if self.engine and hasattr(self.engine, "day_trader") and hasattr(self.engine.day_trader, "skill_suite"):
            return self.engine.day_trader.skill_suite
        return self._local_suite

    def _ensure_trader_defaults(self) -> None:
        trader_dir = self.TRADER_DIR
        trader_dir.mkdir(parents=True, exist_ok=True)
        cfg_path = trader_dir / "config.json"
        if not cfg_path.exists():
            cfg_path.write_text(json.dumps({
                "budget": 500.0,
                "max_loss_per_trade": 10.0,
                "daily_loss_limit": 30.0,
                "max_trades_per_day": 5,
                "max_position_pct": 100.0,
                "max_order_usd": 500.0,
                "cash_buffer_pct": 10.0,
                "min_rr": 1.5,
                "no_entries_after": "15:30",
                "flat_by": "15:55",
            }, indent=2), encoding="utf-8")
        port_path = trader_dir / "portfolio.json"
        if not port_path.exists():
            port_path.write_text(json.dumps({"cash": 500.0, "positions": []}, indent=2), encoding="utf-8")

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        # -------------------------------------------------------------
        # Row 0: Market Presets + Skill Ticker + MT5 Symbol + Execute
        # -------------------------------------------------------------
        top_card = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=10,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        top_card.grid(row=0, column=0, padx=14, pady=(10, 6), sticky="ew")

        hdr_row = ctk.CTkFrame(top_card, fg_color="transparent")
        hdr_row.pack(fill="x", padx=14, pady=(8, 4))

        ctk.CTkLabel(
            hdr_row,
            text="DAY TRADER DESK (11 SKILLS A-TO-Z) + MT5 BRIDGE",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        ).pack(side="left")

        self.switch_day_auto = ctk.CTkSwitch(
            hdr_row,
            text="Auto Day-Trade",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
            progress_color="#7C3AED",
            command=self._on_toggle_engines,
        )
        self.switch_day_auto.pack(side="left", padx=(16, 8))

        self.switch_brain_on = ctk.CTkSwitch(
            hdr_row,
            text="Brain System",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
            progress_color=theme.ACCENT_CYAN,
            command=self._on_toggle_engines,
        )
        self.switch_brain_on.pack(side="left", padx=(4, 8))

        if self.engine and getattr(self.engine.settings.risk, "enable_day_trader_auto", True):
            self.switch_day_auto.select()
        elif not self.engine:
            self.switch_day_auto.select()

        if self.engine and getattr(self.engine.settings.risk, "enable_trading_brain", True):
            self.switch_brain_on.select()
        elif not self.engine:
            self.switch_brain_on.select()

        ctk.CTkButton(
            hdr_row,
            text="🥇 Gold (GC=F → XAUUSD)",
            width=165,
            height=26,
            fg_color="#D97706",
            hover_color="#B45309",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._set_market("GC=F", "XAUUSD"),
        ).pack(side="right", padx=(6, 0))

        ctk.CTkButton(
            hdr_row,
            text="₿ Bitcoin (BTC-USD → BTCUSD)",
            width=185,
            height=26,
            fg_color="#2563EB",
            hover_color="#1D4ED8",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._set_market("BTC-USD", "BTCUSD"),
        ).pack(side="right", padx=(6, 0))

        input_row = ctk.CTkFrame(top_card, fg_color="transparent")
        input_row.pack(fill="x", padx=14, pady=(2, 10))

        ctk.CTkLabel(input_row, text="Yahoo Ticker:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(side="left", padx=(0, 4))
        self.entry_symbol = ctk.CTkEntry(input_row, width=85, fg_color=theme.BG_INPUT, text_color=theme.TEXT_PRIMARY, border_color=theme.BORDER_COLOR)
        self.entry_symbol.insert(0, "GC=F")
        self.entry_symbol.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(input_row, text="MT5 Symbol:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(side="left", padx=(0, 4))
        self.entry_mt5_symbol = ctk.CTkEntry(input_row, width=85, fg_color=theme.BG_INPUT, text_color=theme.ACCENT_AMBER, border_color=theme.BORDER_COLOR)
        self.entry_mt5_symbol.insert(0, "XAUUSD")
        self.entry_mt5_symbol.pack(side="left", padx=(0, 10))

        ctk.CTkLabel(input_row, text="Extra Args:", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.TEXT_PRIMARY).pack(side="left", padx=(0, 4))
        self.entry_args = ctk.CTkEntry(
            input_row,
            width=180,
            placeholder_text="e.g. --entry 3750 --stop 3745",
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_color=theme.BORDER_COLOR,
        )
        self.entry_args.pack(side="left", padx=(0, 10), fill="x", expand=True)

        self.btn_exec_mt5 = ctk.CTkButton(
            input_row,
            text="🚀 Execute Plan on MT5",
            width=160,
            height=30,
            fg_color=theme.ACCENT_GREEN,
            hover_color="#059669",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_execute_plan_mt5,
        )
        self.btn_exec_mt5.pack(side="right", padx=(8, 0))

        self.btn_auto_plan = ctk.CTkButton(
            input_row,
            text="🤖 Auto-Plan (11 Skills)",
            width=145,
            height=30,
            fg_color="#7C3AED",
            hover_color="#6D28D9",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_generate_auto_plan,
        )
        self.btn_auto_plan.pack(side="right", padx=(8, 0))

        self.btn_run_all_skills = ctk.CTkButton(
            input_row,
            text="⚡ Run All 11",
            width=105,
            height=30,
            fg_color=theme.ACCENT_CYAN,
            hover_color=theme.ACCENT_CYAN_HOVER,
            text_color="#000000",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_run_all_skills,
        )
        self.btn_run_all_skills.pack(side="right", padx=(8, 0))

        self.btn_clear = ctk.CTkButton(
            input_row,
            text="Clear",
            width=70,
            height=30,
            fg_color=theme.HOVER_COLOR,
            hover_color=theme.BORDER_HIGHLIGHT,
            text_color=theme.TEXT_SECONDARY,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.clear_output,
        )
        self.btn_clear.pack(side="right")

        # -------------------------------------------------------------
        # Row 1: Graphical Visual Dashboard (Plan + Time Machine Bars)
        # -------------------------------------------------------------
        vis_card = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=10,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        vis_card.grid(row=1, column=0, padx=14, pady=(0, 6), sticky="ew")
        for col in range(4):
            vis_card.grid_columnconfigure(col, weight=1)

        # Card 0: Plan Summary
        c_plan = ctk.CTkFrame(vis_card, fg_color=theme.BG_CARD, corner_radius=8)
        c_plan.grid(row=0, column=0, padx=6, pady=6, sticky="ew")
        ctk.CTkLabel(c_plan, text="ACTIVE SKILL PLAN", font=ctk.CTkFont(size=10, weight="bold"), text_color=theme.TEXT_SECONDARY).pack(anchor="w", padx=10, pady=(6, 0))
        self.lbl_vis_plan = ctk.CTkLabel(c_plan, text="No plan yet (Run Exit Planner)", font=ctk.CTkFont(family=theme.MONO_FONT, size=12, weight="bold"), text_color=theme.TEXT_PRIMARY)
        self.lbl_vis_plan.pack(anchor="w", padx=10, pady=(2, 6))

        # Card 1: Target Hit %
        c_tgt = ctk.CTkFrame(vis_card, fg_color=theme.BG_CARD, corner_radius=8)
        c_tgt.grid(row=0, column=1, padx=6, pady=6, sticky="ew")
        self.lbl_vis_target = ctk.CTkLabel(c_tgt, text="TARGET HIT: 0.0%", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.ACCENT_GREEN)
        self.lbl_vis_target.pack(anchor="w", padx=10, pady=(6, 2))
        self.bar_target = ctk.CTkProgressBar(c_tgt, height=8, progress_color=theme.ACCENT_GREEN, fg_color=theme.BG_INPUT)
        self.bar_target.set(0.0)
        self.bar_target.pack(fill="x", padx=10, pady=(0, 8))

        # Card 2: Stop Hit %
        c_stp = ctk.CTkFrame(vis_card, fg_color=theme.BG_CARD, corner_radius=8)
        c_stp.grid(row=0, column=2, padx=6, pady=6, sticky="ew")
        self.lbl_vis_stop = ctk.CTkLabel(c_stp, text="STOP HIT: 0.0%", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.ACCENT_RED)
        self.lbl_vis_stop.pack(anchor="w", padx=10, pady=(6, 2))
        self.bar_stop = ctk.CTkProgressBar(c_stp, height=8, progress_color=theme.ACCENT_RED, fg_color=theme.BG_INPUT)
        self.bar_stop.set(0.0)
        self.bar_stop.pack(fill="x", padx=10, pady=(0, 8))

        # Card 3: Neither / Close %
        c_nei = ctk.CTkFrame(vis_card, fg_color=theme.BG_CARD, corner_radius=8)
        c_nei.grid(row=0, column=3, padx=6, pady=6, sticky="ew")
        self.lbl_vis_neither = ctk.CTkLabel(c_nei, text="OPEN AT CLOSE: 0.0%", font=ctk.CTkFont(size=11, weight="bold"), text_color=theme.ACCENT_AMBER)
        self.lbl_vis_neither.pack(anchor="w", padx=10, pady=(6, 2))
        self.bar_neither = ctk.CTkProgressBar(c_nei, height=8, progress_color=theme.ACCENT_AMBER, fg_color=theme.BG_INPUT)
        self.bar_neither.set(0.0)
        self.bar_neither.pack(fill="x", padx=10, pady=(0, 8))

        # -------------------------------------------------------------
        # Row 2: All 11 Skill Launch Buttons (Grid 4x3)
        # -------------------------------------------------------------
        grid_card = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=10,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        grid_card.grid(row=2, column=0, padx=14, pady=(0, 6), sticky="ew")
        for col in range(4):
            grid_card.grid_columnconfigure(col, weight=1)

        self.skill_buttons: Dict[str, ctk.CTkButton] = {}
        for idx, (key, label, rel_path, default_args) in enumerate(self.SKILL_DEFS):
            r, c = divmod(idx, 4)
            btn = ctk.CTkButton(
                grid_card,
                text=label,
                height=32,
                corner_radius=6,
                font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
                fg_color=theme.BG_CARD,
                hover_color=theme.HOVER_COLOR,
                border_width=1,
                border_color=theme.ACCENT_CYAN if idx < 8 else theme.BORDER_HIGHLIGHT,
                text_color=theme.TEXT_PRIMARY,
                command=lambda k=key, lb=label, rp=rel_path, da=default_args: self._run_skill(k, lb, rp, da),
            )
            btn.grid(row=r, column=c, padx=5, pady=5, sticky="ew")
            self.skill_buttons[key] = btn

        btn_quote = ctk.CTkButton(
            grid_card,
            text="⚡ Live Quote (Ticker)",
            height=32,
            corner_radius=6,
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=11, weight="bold"),
            fg_color=theme.ACCENT_CYAN,
            hover_color=theme.ACCENT_CYAN_HOVER,
            text_color="#000000",
            command=lambda: self._run_skill("quote", "Live Quote", "trader-alerts/alerts.py", "quote {symbol}"),
        )
        btn_quote.grid(row=2, column=3, padx=5, pady=5, sticky="ew")

        # -------------------------------------------------------------
        # Row 3: Live Skill Output Console
        # -------------------------------------------------------------
        out_card = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=10,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        out_card.grid(row=3, column=0, padx=14, pady=(0, 10), sticky="nsew")
        out_card.grid_rowconfigure(1, weight=1)
        out_card.grid_columnconfigure(0, weight=1)

        self.lbl_status = ctk.CTkLabel(
            out_card,
            text="Ready — Select Gold/Bitcoin above, run 3→4→5→6→7, then click 🚀 Execute Plan on MT5.",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        )
        self.lbl_status.grid(row=0, column=0, padx=14, pady=(8, 4), sticky="w")

        self.box_output = ctk.CTkTextbox(
            out_card,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=12),
            fg_color=theme.BG_INPUT,
            text_color=theme.TEXT_PRIMARY,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        self.box_output.grid(row=1, column=0, padx=12, pady=(0, 10), sticky="nsew")

    def _on_toggle_engines(self) -> None:
        """Instantly enable/disable TradingBrain and/or Auto Day-Trader Engine."""
        day_on = bool(self.switch_day_auto.get())
        brain_on = bool(self.switch_brain_on.get())
        if self.engine:
            self.engine.settings.risk.enable_day_trader_auto = day_on
            self.engine.settings.risk.enable_trading_brain = brain_on
            self.engine.settings.save_to_file()
        self._append_output(f"\n[SYSTEM TOGGLE] Auto Day-Trade={'ON' if day_on else 'OFF'} | Brain System={'ON' if brain_on else 'OFF'}\n")

    def _set_market(self, yahoo_sym: str, mt5_sym: str) -> None:
        self.entry_symbol.delete(0, tk.END)
        self.entry_symbol.insert(0, yahoo_sym)
        self.entry_mt5_symbol.delete(0, tk.END)
        self.entry_mt5_symbol.insert(0, mt5_sym)
        self._append_output(f"\n[MARKET SELECTED] Yahoo={yahoo_sym} → MT5={mt5_sym}\n")

    def _refresh_visual_cards(self) -> None:
        """Update graphical plan & Time Machine probability bars from trader/*.json."""
        plan_path = self.TRADER_DIR / "plan.json"
        if plan_path.exists():
            try:
                p = json.loads(plan_path.read_text(encoding="utf-8"))
                side = str(p.get("side", "BUY")).upper()
                sym = p.get("symbol", "")
                en = float(p.get("entry", 0.0) or 0.0)
                st = float(p.get("stop", 0.0) or 0.0)
                tg = float(p.get("target", 0.0) or 0.0)
                self.lbl_vis_plan.configure(
                    text=f"{sym} {side} | E:{en:.2f} SL:{st:.2f} TP:{tg:.2f}",
                    text_color=theme.ACCENT_GREEN if side == "BUY" else theme.ACCENT_RED,
                )
            except Exception:
                pass

        tm_path = self.TRADER_DIR / "timemachine.json"
        if tm_path.exists():
            try:
                tm = json.loads(tm_path.read_text(encoding="utf-8"))
                mc = tm.get("monte_carlo", tm)
                pt = float(mc.get("p_target", 0.0) or 0.0)
                ps = float(mc.get("p_stop", 0.0) or 0.0)
                pn = float(mc.get("p_neither", 0.0) or 0.0)
                self.lbl_vis_target.configure(text=f"TARGET HIT: {pt*100:.1f}%")
                self.bar_target.set(max(0.0, min(1.0, pt)))
                self.lbl_vis_stop.configure(text=f"STOP HIT: {ps*100:.1f}%")
                self.bar_stop.set(max(0.0, min(1.0, ps)))
                self.lbl_vis_neither.configure(text=f"OPEN AT CLOSE: {pn*100:.1f}%")
                self.bar_neither.set(max(0.0, min(1.0, pn)))
            except Exception:
                pass

    def clear_output(self) -> None:
        self.box_output.delete("1.0", tk.END)

    def _append_output(self, text: str) -> None:
        self.box_output.insert(tk.END, text)
        self.box_output.see(tk.END)

    def update_skill_report(self, report: Dict[str, Any]) -> None:
        """Update per-skill border status badges and active source readout from live 11-skill report."""
        skills = report.get("skills") or {}
        src = report.get("source", "NONE")
        sym = report.get("symbol", "")
        status_colors = {
            "PASS": theme.ACCENT_GREEN,
            "TRIGGERED": theme.ACCENT_CYAN,
            "WAITING": theme.ACCENT_AMBER,
            "CAUTION": theme.ACCENT_AMBER,
            "BLOCK": theme.ACCENT_RED,
            "NO_DATA": theme.ACCENT_RED,
        }
        for key, btn in self.skill_buttons.items():
            sk = skills.get(key)
            if sk:
                st = str(sk.get("status", "")).upper()
                btn.configure(border_color=status_colors.get(st, theme.BORDER_HIGHLIGHT))
        if sym and not self._is_running:
            self.lbl_status.configure(
                text=f"11-Skill Isolated Feed [{sym}] Source: {src} | Active & Separated from Main Strategy",
                text_color=theme.ACCENT_CYAN if src != "NONE" else theme.ACCENT_AMBER,
            )

    def _run_skill(self, key: str, label: str, rel_path: str, default_args: str) -> None:
        if self._is_running:
            self._append_output("\n[BUSY] Another skill is currently running. Please wait...\n")
            return

        self._ensure_trader_defaults()
        symbol = self.entry_symbol.get().strip().upper() or "GC=F"
        mt5_sym = self.entry_mt5_symbol.get().strip().upper() or "XAUUSD"
        extra = self.entry_args.get().strip()

        # Use the isolated Gold/BTC 24/7 Multi-Source Skill Suite when running Gold/BTC (or live quote)
        is_gold_or_btc = canonical_asset(symbol) in ("GOLD", "BTC") or canonical_asset(mt5_sym) in ("GOLD", "BTC")
        if is_gold_or_btc and not extra and key in (
            "scanner", "news", "entry", "exit", "timemachine",
            "budget", "risk", "broker", "alerts", "analyst", "pelosi", "quote",
        ):
            suite_key = "alerts" if key == "quote" else key
            target_sym = mt5_sym if canonical_asset(mt5_sym) in ("GOLD", "BTC") else symbol
            self._is_running = True
            self.lbl_status.configure(text=f"Running Isolated Skill: {label} ({target_sym})...", text_color=theme.ACCENT_AMBER)
            self._append_output(f"\n=== [{label}] Isolated 11-Skill Runner ({target_sym}) ===\n")

            def _run_isolated():
                try:
                    res = self._get_skill_suite().run_single(suite_key, target_sym)
                    out = (
                        f"Status : {res.status}\n"
                        f"Source : {res.source}\n"
                        f"Summary: {res.summary}\n"
                        f"Details: {json.dumps(res.data, indent=2)}\n"
                    )
                    ok = res.status not in ("BLOCK", "NO_DATA")
                    self.after(0, lambda: self._on_skill_done(label, out, ok))
                except Exception as e:
                    self.after(0, lambda err=str(e): self._on_skill_done(label, f"[ERROR] {err}\n", False))

            threading.Thread(target=_run_isolated, daemon=True).start()
            return

        script_path = self.SKILLS_DIR / rel_path
        if not script_path.exists():
            self._append_output(f"\n[ERROR] Skill script not found: {script_path}\n")
            return

        if key == "timemachine" and not (self.TRADER_DIR / "plan.json").exists():
            default_args = "run --symbol {symbol} --replays 2000 --write"

        formatted_args = default_args.format(symbol=symbol) if default_args else ""
        cmd_args = shlex.split(formatted_args) if formatted_args else []
        if extra:
            cmd_args.extend(shlex.split(extra))

        self._is_running = True
        self.lbl_status.configure(text=f"Running: {label} ({symbol})...", text_color=theme.ACCENT_AMBER)
        self._append_output(f"\n=== [{label}] python {script_path.name} {' '.join(cmd_args)} ===\n")

        def _worker():
            try:
                proc = subprocess.run(
                    [sys.executable, str(script_path), *cmd_args],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    cwd=str(self.TRADER_DIR.parent),
                )
                out = (proc.stdout or "") + ("\n[STDERR]\n" + proc.stderr if proc.stderr else "")
                if not out.strip():
                    out = f"(Exited with code {proc.returncode})\n"
                self.after(0, lambda: self._on_skill_done(label, out, proc.returncode == 0))
            except Exception as e:
                self.after(0, lambda err=str(e): self._on_skill_done(label, f"[ERROR] {err}\n", False))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_run_all_skills(self) -> None:
        """Run all 11 separated Day-Trader skills with multi-source fallback and display full report."""
        if self._is_running:
            self._append_output("\n[BUSY] Another skill is currently running. Please wait...\n")
            return

        mt5_sym = self.entry_mt5_symbol.get().strip().upper() or "XAUUSD"
        self._is_running = True
        self.lbl_status.configure(text=f"Running all 11 separated skills ({mt5_sym})...", text_color=theme.ACCENT_AMBER)
        self._append_output(f"\n=== [ALL 11 SKILLS AUDIT] {mt5_sym} (MT5 -> Bybit -> Coinbase -> Binance -> Yahoo -> Stooq) ===\n")

        def _worker():
            try:
                suite = self._get_skill_suite()
                candles_res = suite.provider.fetch_candles(mt5_sym, timeframe="15m", count=55, force_refresh=True)
                if not candles_res.ok:
                    msg = f"[NO DATA] Attempts: {', '.join(candles_res.attempts)}\n"
                    self.after(0, lambda: self._on_skill_done("All 11 Skills", msg, False))
                    return
                report = suite.evaluate_pipeline(
                    symbol=mt5_sym,
                    candles_res=candles_res,
                    replays=1000,
                    write_files=True,
                    run_news_check=True,
                )
                report["attempts"] = candles_res.attempts
                lines = [f"Data Source: {report['source']} (Attempts: {', '.join(candles_res.attempts)})"]
                for sk in report["skills"].values():
                    lines.append(f"  [{sk['status']:9s}] {sk['name']:28s} -> {sk['summary']}")
                out = "\n".join(lines) + "\n"
                self.after(0, lambda: (self.update_skill_report(report), self._on_skill_done("All 11 Skills", out, True)))
            except Exception as e:
                self.after(0, lambda err=str(e): self._on_skill_done("All 11 Skills", f"[ERROR] {err}\n", False))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_skill_done(self, label: str, output: str, ok: bool) -> None:
        self._is_running = False
        self._append_output(output + "\n")
        self._refresh_visual_cards()
        if ok:
            self.lbl_status.configure(text=f"Completed: {label}", text_color=theme.ACCENT_GREEN)
        else:
            self.lbl_status.configure(text=f"Finished with warnings/errors: {label}", text_color=theme.ACCENT_RED)

    def _on_generate_auto_plan(self) -> None:
        """Generate an immediate Gold/BTC 11-Skill ORB Plan using resilient multi-source candles."""
        if not self.engine:
            self._append_output("\n[AUTO-PLAN] Engine not connected.\n")
            return
        mt5_sym = self.entry_mt5_symbol.get().strip().upper() or "XAUUSD"
        crypto_sym = "PAXGUSDT" if "XAU" in mt5_sym else "BTCUSDT"
        self._append_output(f"\n🤖 [AUTO-PLAN 11-SKILLS] Scanning {mt5_sym} (MT5 / Tri-Exchange / Yahoo / Stooq)...\n")

        def _scan():
            try:
                # Reset consumed session for manual scan preview
                self.engine.day_trader._consumed_sessions.pop(mt5_sym, None)
                sig, report, _ = self.engine.day_trader.evaluate_with_11_skills(
                    crypto_symbol=crypto_sym,
                    mt5_symbol=mt5_sym,
                    write_plan=True,
                    run_news_check=True,
                    consume_session=False,
                )
                src = report.get("source", "NONE")
                if sig:
                    self.after(0, lambda: (
                        self.update_skill_report(report),
                        self._refresh_visual_cards(),
                        self._append_output(f"✅ [{src}] {sig.reason}\n"),
                    ))
                else:
                    entry_summary = (report.get("skills", {}).get("entry") or {}).get("summary", "Inside Opening Range")
                    self.after(0, lambda: (
                        self.update_skill_report(report),
                        self._append_output(f"⏳ [{src}] {entry_summary}\n"),
                    ))
            except Exception as e:
                self.after(0, lambda err=str(e): self._append_output(f"[AUTO-PLAN ERROR] {err}\n"))

        threading.Thread(target=_scan, daemon=True).start()

    def _on_execute_plan_mt5(self) -> None:
        """Read trader/plan.json and dispatch through the isolated 11-Skill validation gate -> MT5."""
        if not self.engine:
            self._append_output("\n[MT5 ERROR] Engine reference not available.\n")
            return

        plan_path = self.TRADER_DIR / "plan.json"
        if not plan_path.exists():
            self._append_output("\n[MT5] No trader/plan.json found! Run '4. Exit Planner (SL/TP)' first.\n")
            return

        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except Exception as e:
            self._append_output(f"\n[MT5 ERROR] Failed to read plan.json: {e}\n")
            return

        side = str(plan.get("side", "buy")).upper()
        action = "BUY" if side in ("BUY", "LONG") else "SELL"
        entry = float(plan.get("entry", 0.0) or 0.0)
        stop = float(plan.get("stop", 0.0) or 0.0)
        target = float(plan.get("target", 0.0) or 0.0)
        mt5_sym = self.entry_mt5_symbol.get().strip().upper() or "XAUUSD"
        plan_sym = str(plan.get("symbol", "")).strip()
        if plan_sym and resolve_mt5_symbol(plan_sym) != resolve_mt5_symbol(mt5_sym):
            self._append_output(
                f"\n[MT5 BLOCKED] trader/plan.json is for {plan_sym}, but MT5 Symbol is {mt5_sym}. "
                f"Select the matching market preset or click 'Auto-Plan (11 Skills)' first.\n"
            )
            return

        if entry <= 0 or stop <= 0:
            self._append_output(f"\n[MT5 ERROR] Invalid entry ({entry}) or stop ({stop}) in plan.json.\n")
            return

        atr_est = max(abs(entry - stop), 1.0)
        sig = TradeSignal(
            signal_type=action,
            symbol="PAXGUSDT" if "XAU" in mt5_sym else "BTCUSDT",
            mt5_symbol=mt5_sym,
            price=entry,
            atr=atr_est,
            wall_price=stop,
            wall_volume=0.0,
            wall_notional=0.0,
            wall_type="BID" if action == "BUY" else "ASK",
            imbalance_ratio=3.0,
            normalized_imbalance=0.5 if action == "BUY" else -0.5,
            reason=f"[11-SKILL PLAN] {mt5_sym} Entry={entry} SL={stop} TP={target}",
            confidence=0.90,
            model="DAY_TRADER_SKILL",
            move_scale=1.4,
            target_reach_price=target,
        )

        self._append_output(f"\n🚀 [11-SKILL MT5 DISPATCH] Validating & sending {action} {mt5_sym} | E={entry} | SL={stop} | TP={target}...\n")

        def _send():
            try:
                if self.engine.is_running and self.engine.loop:
                    dispatched = self.engine._on_day_trader_signal(sig)
                    msg = "[11-SKILL GATE] Signal validated & queued for MT5 execution." if dispatched else "[11-SKILL GATE] Blocked by symbol trend/safety filter."
                    self.after(0, lambda m=msg: self._append_output(m + "\n"))
                    return

                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                if not self.engine.execution.is_running:
                    loop.run_until_complete(self.engine.execution.start())
                res = loop.run_until_complete(self.engine.execution.process_signal(sig))
                loop.close()
                self.after(0, lambda: self._append_output(f"[MT5 RESULT] {res}\n"))
            except Exception as e:
                self.after(0, lambda err=str(e): self._append_output(f"[MT5 ERROR] {err}\n"))

        threading.Thread(target=_send, daemon=True).start()
