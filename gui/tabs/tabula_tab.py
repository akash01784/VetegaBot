"""
Time Tabula Tab — Interactive Market Roadmap & Post-Entry Behavior Watchdog.

Displays:
1. Pre-Planned Buy Zones (Support / Below Market) & Sell Zones (Resistance / Above Market)
   constructed from Coinbase Resting Big Orders, Chart Swing Levels, Liquidation Clusters,
   and Historical Zone Recall Memory.
2. Explicit Behavioral Rules per Zone:
   - What behaviors confirm entry in OUR favor (EXECUTE)
   - What adverse behaviors abort entry / warn of breakout (ABORT)
3. Continuous Post-Entry Watchdog HUD for open positions (Why moving WITH vs AGAINST us,
   plus live Thesis Score and Defensive Actions).
4. Historical Zone Recall Ledger (how market behaved on previous visits to each zone).
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
import tkinter as tk
import urllib.request
from typing import Any, Dict, List, Optional
import customtkinter as ctk

import gui.theme as theme
from config.settings import AppSettings
from data.order_book import OrderBook
from algorithms.day_trader_data import MultiSourceCandleProvider
from algorithms.order_flow_mapper import OrderFlowMapper
from algorithms.time_tabula import _asset_family


class TimeTabulaTab(ctk.CTkFrame):
    """Pre-Planned Roadmap + Post-Entry Behavior Monitor Desk."""

    def __init__(self, parent, settings: AppSettings, engine: Optional[Any] = None, **kwargs):
        super().__init__(parent, fg_color=theme.BG_DARK, **kwargs)
        self.settings = settings
        self.engine = engine
        self._selected_asset: str = _asset_family(settings.exchange.mt5_symbol or "BTCUSD")
        if self._selected_asset not in ("GOLD", "BTC"):
            self._selected_asset = "BTC"
        self._roadmaps: Dict[str, Dict[str, Any]] = {}
        self._is_scanning = False
        self._provider = MultiSourceCandleProvider(
            bridge=self.engine.execution.bridge if self.engine else None
        )
        self._build_ui()
        # Populate immediately if Brain already has cached zone memory or roadmaps
        self._sync_from_brain_memory()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=3)
        self.grid_rowconfigure(3, weight=2)

        # ------------------------------------------------------------------
        # Row 0: Header Controls (Asset Switch, Scan Roadmap Now, Status)
        # ------------------------------------------------------------------
        hdr_card = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=10,
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        hdr_card.grid(row=0, column=0, padx=14, pady=(10, 6), sticky="ew")

        hdr_row = ctk.CTkFrame(hdr_card, fg_color="transparent")
        hdr_row.pack(fill="x", padx=14, pady=10)

        ctk.CTkLabel(
            hdr_row,
            text="TIME TABULA — PRE-PLANNED ROADMAP & POST-ENTRY WATCHDOG",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=14, weight="bold"),
            text_color=theme.ACCENT_CYAN,
        ).pack(side="left")

        self.lbl_meta = ctk.CTkLabel(
            hdr_row,
            text="Price: --- | ATR: --- | Trend: ---",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=12, weight="bold"),
            text_color=theme.TEXT_PRIMARY,
        )
        self.lbl_meta.pack(side="left", padx=(18, 8))

        self.btn_scan = ctk.CTkButton(
            hdr_row,
            text="⟳ Scan Live Roadmap",
            width=155,
            height=28,
            fg_color=theme.ACCENT_CYAN,
            hover_color=theme.ACCENT_CYAN_HOVER,
            text_color="#000000",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self.scan_live_roadmap,
        )
        self.btn_scan.pack(side="right", padx=(8, 0))

        self.btn_btc = ctk.CTkButton(
            hdr_row,
            text="₿ BTCUSD",
            width=95,
            height=28,
            fg_color="#2563EB" if self._selected_asset == "BTC" else theme.BG_CARD,
            hover_color="#1D4ED8",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._select_asset("BTC"),
        )
        self.btn_btc.pack(side="right", padx=(6, 0))

        self.btn_gold = ctk.CTkButton(
            hdr_row,
            text="🥇 XAUUSD",
            width=95,
            height=28,
            fg_color="#D97706" if self._selected_asset == "GOLD" else theme.BG_CARD,
            hover_color="#B45309",
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._select_asset("GOLD"),
        )
        self.btn_gold.pack(side="right", padx=(6, 0))

        # ------------------------------------------------------------------
        # Row 1: Post-Entry Continuous Movement Watchdog HUD
        # ------------------------------------------------------------------
        post_card = ctk.CTkFrame(
            self,
            fg_color=theme.BG_PANEL,
            corner_radius=10,
            border_width=1,
            border_color=theme.BORDER_HIGHLIGHT,
        )
        post_card.grid(row=1, column=0, padx=14, pady=(0, 6), sticky="ew")
        post_card.grid_columnconfigure(0, weight=1)
        post_card.grid_columnconfigure(1, weight=1)

        post_hdr = ctk.CTkFrame(post_card, fg_color="transparent")
        post_hdr.grid(row=0, column=0, columnspan=2, padx=12, pady=(8, 4), sticky="ew")

        ctk.CTkLabel(
            post_hdr,
            text="POST-ENTRY MOVEMENT MONITOR (LIVE THESIS GUARD)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.ACCENT_AMBER,
        ).pack(side="left")

        self.lbl_post_badge = ctk.CTkLabel(
            post_hdr,
            text="NO ACTIVE TRADE — ROADMAP ARMED & WAITING",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11, weight="bold"),
            text_color=theme.TEXT_SECONDARY,
        )
        self.lbl_post_badge.pack(side="right")

        self.box_post_favor = ctk.CTkTextbox(
            post_card,
            height=78,
            fg_color=theme.BG_DARK,
            text_color=theme.ACCENT_GREEN,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        self.box_post_favor.grid(row=1, column=0, padx=(12, 6), pady=(0, 8), sticky="ew")

        self.box_post_adverse = ctk.CTkTextbox(
            post_card,
            height=78,
            fg_color=theme.BG_DARK,
            text_color="#FB7185",
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            border_width=1,
            border_color=theme.BORDER_COLOR,
        )
        self.box_post_adverse.grid(row=1, column=1, padx=(6, 12), pady=(0, 8), sticky="ew")

        # ------------------------------------------------------------------
        # Row 2: Pre-Planned BUY Zones vs Pre-Planned SELL Zones
        # ------------------------------------------------------------------
        roadmap_split = ctk.CTkFrame(self, fg_color="transparent")
        roadmap_split.grid(row=2, column=0, padx=14, pady=(0, 6), sticky="nsew")
        roadmap_split.grid_columnconfigure(0, weight=1)
        roadmap_split.grid_columnconfigure(1, weight=1)
        roadmap_split.grid_rowconfigure(0, weight=1)

        # Left: BUY ZONES
        buy_panel = ctk.CTkFrame(roadmap_split, fg_color=theme.BG_PANEL, corner_radius=10, border_width=1, border_color=theme.BORDER_COLOR)
        buy_panel.grid(row=0, column=0, padx=(0, 6), sticky="nsew")
        buy_panel.grid_rowconfigure(1, weight=1)
        buy_panel.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            buy_panel,
            text="▲ PLANNED BUY ZONES (SUPPORT / WHERE WE WILL BUY)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.ACCENT_GREEN,
        ).grid(row=0, column=0, padx=12, pady=(8, 4), sticky="w")

        self.box_buy_zones = ctk.CTkTextbox(
            buy_panel,
            fg_color=theme.BG_DARK,
            text_color=theme.TEXT_PRIMARY,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            border_width=0,
        )
        self.box_buy_zones.grid(row=1, column=0, padx=10, pady=(0, 10), sticky="nsew")

        # Right: SELL ZONES
        sell_panel = ctk.CTkFrame(roadmap_split, fg_color=theme.BG_PANEL, corner_radius=10, border_width=1, border_color=theme.BORDER_COLOR)
        sell_panel.grid(row=0, column=1, padx=(6, 0), sticky="nsew")
        sell_panel.grid_rowconfigure(1, weight=1)
        sell_panel.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            sell_panel,
            text="▼ PLANNED SELL ZONES (RESISTANCE / WHERE WE WILL SELL)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color="#FB7185",
        ).grid(row=0, column=0, padx=12, pady=(8, 4), sticky="w")

        self.box_sell_zones = ctk.CTkTextbox(
            sell_panel,
            fg_color=theme.BG_DARK,
            text_color=theme.TEXT_PRIMARY,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            border_width=0,
        )
        self.box_sell_zones.grid(row=1, column=0, padx=10, pady=(0, 10), sticky="nsew")

        # ------------------------------------------------------------------
        # Row 3: Historical Zone Recall Memory
        # ------------------------------------------------------------------
        mem_panel = ctk.CTkFrame(self, fg_color=theme.BG_PANEL, corner_radius=10, border_width=1, border_color=theme.BORDER_COLOR)
        mem_panel.grid(row=3, column=0, padx=14, pady=(0, 10), sticky="nsew")
        mem_panel.grid_rowconfigure(1, weight=1)
        mem_panel.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            mem_panel,
            text="HISTORICAL ZONE RECALL MEMORY (PAST REACTIONS AT EACH LEVEL)",
            font=ctk.CTkFont(family=theme.FONT_FAMILY, size=12, weight="bold"),
            text_color=theme.ACCENT_PURPLE,
        ).grid(row=0, column=0, padx=12, pady=(8, 4), sticky="w")

        self.box_memory = ctk.CTkTextbox(
            mem_panel,
            fg_color=theme.BG_DARK,
            text_color=theme.TEXT_SECONDARY,
            font=ctk.CTkFont(family=theme.MONO_FONT, size=11),
            border_width=0,
        )
        self.box_memory.grid(row=1, column=0, padx=10, pady=(0, 10), sticky="nsew")

    # ------------------------------------------------------------------
    # Actions & Telemetry Updates
    # ------------------------------------------------------------------
    def _select_asset(self, asset: str) -> None:
        self._selected_asset = asset
        self.btn_gold.configure(fg_color="#D97706" if asset == "GOLD" else theme.BG_CARD)
        self.btn_btc.configure(fg_color="#2563EB" if asset == "BTC" else theme.BG_CARD)
        self._render_active_asset()

    def _sync_from_brain_memory(self) -> None:
        if not self.engine or not hasattr(self.engine, "brain"):
            self._render_active_asset()
            return
        tabula = getattr(self.engine.brain, "time_tabula", None)
        if tabula:
            for k, rm in tabula.roadmaps.items():
                self._roadmaps[k] = rm.to_dict()
        self._render_active_asset()

    def update_tabula(self, roadmap_data: Dict[str, Any]) -> None:
        if not isinstance(roadmap_data, dict):
            return
        asset = str(roadmap_data.get("asset", "") or "").upper()
        if not asset:
            return
        self._roadmaps[asset] = roadmap_data
        if asset == self._selected_asset or self._selected_asset not in self._roadmaps:
            if self._selected_asset not in self._roadmaps:
                self._selected_asset = asset
            self._render_active_asset()

    def scan_live_roadmap(self) -> None:
        """Pull live MT5/Web candles & Coinbase L2 depth on demand to populate Time Tabula."""
        if self._is_scanning:
            return
        self._is_scanning = True
        self.btn_scan.configure(state="disabled", text="Scanning...")
        asset = self._selected_asset

        def _worker():
            try:
                mt5_sym = "XAUUSD" if asset == "GOLD" else "BTCUSD"
                crypto_sym = "PAXGUSDT" if asset == "GOLD" else "BTCUSDT"
                cb_product = "PAXG-USD" if asset == "GOLD" else "BTC-USD"

                res = self._provider.fetch_candles(mt5_sym, "15m", 100, force_refresh=True)
                candles = res.candles
                if not candles:
                    return
                mid = float(candles[-1]["close"])
                trs = [abs(float(c["high"]) - float(c["low"])) for c in candles[-14:]]
                atr = max(sum(trs) / len(trs), 1.50 if asset == "GOLD" else mid * 0.002)

                # Live Coinbase L2 book (reuse engine book if fresh, else quick REST L2)
                cb_book: Optional[OrderBook] = None
                if self.engine and hasattr(self.engine, "feed"):
                    existing_cb = self.engine.feed.get_source_book("coinbase")
                    if existing_cb and existing_cb.mid_price > 0 and _asset_family(existing_cb.symbol) == asset:
                        cb_book = existing_cb

                if cb_book is None:
                    try:
                        req = urllib.request.Request(
                            f"https://api.exchange.coinbase.com/products/{cb_product}/book?level=2",
                            headers={"User-Agent": "VetegaBot-Tabula/1.0"},
                        )
                        with urllib.request.urlopen(req, timeout=5.0) as resp:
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
                    trend = self.engine._compute_trend_direction(mt5_sym, candles)
                    liq_zones = [dataclasses.asdict(lz) for lz in OrderFlowMapper().map_liquidation_zones(mid, atr)]
                    rm = self.engine.brain.time_tabula.build_roadmap(
                        symbol=crypto_sym,
                        mt5_symbol=mt5_sym,
                        mid=mid,
                        atr=atr,
                        coinbase_book=cb_book,
                        candles=candles,
                        flow_map={"liquidation_zones": liq_zones},
                        trend_direction=trend,
                        sl_atr_mult=self.settings.risk.sl_atr_mult,
                        tp_atr_mult=self.settings.risk.tp_atr_mult,
                    )
                    payload = rm.to_dict()
                    self.after(0, lambda p=payload: self.update_tabula(p))
            finally:
                self.after(0, self._finish_scan)

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_scan(self) -> None:
        self._is_scanning = False
        self.btn_scan.configure(state="normal", text="⟳ Scan Live Roadmap")

    def _render_active_asset(self) -> None:
        rm = self._roadmaps.get(self._selected_asset)
        if rm:
            vwap_s = f" | VWAP: ${rm.get('vwap', 0.0):,.2f}" if rm.get("vwap", 0.0) else ""
            self.lbl_meta.configure(
                text=f"{rm.get('mt5_symbol', '')} Mid: ${rm.get('mid_price', 0.0):,.2f} | ATR: ${rm.get('atr', 0.0):.2f}{vwap_s} | Trend: {rm.get('trend_direction', 'NEUTRAL')}"
            )
            self._render_post_entry(rm.get("post_entry"))
            self._render_zone_list(self.box_buy_zones, rm.get("buy_zones", []), "BUY")
            self._render_zone_list(self.box_sell_zones, rm.get("sell_zones", []), "SELL")
        else:
            self.lbl_meta.configure(text=f"{self._selected_asset}: Press 'Scan Live Roadmap' or Start Trading")
            self._render_post_entry(None)
            self._render_zone_list(self.box_buy_zones, [], "BUY")
            self._render_zone_list(self.box_sell_zones, [], "SELL")

        self._render_zone_memory()

    def _render_post_entry(self, post: Optional[Dict[str, Any]]) -> None:
        self.box_post_favor.delete("1.0", tk.END)
        self.box_post_adverse.delete("1.0", tk.END)

        if not post:
            self.lbl_post_badge.configure(
                text="NO ACTIVE TRADE — MONITORING PRE-PLANNED ZONES",
                text_color=theme.TEXT_SECONDARY,
            )
            self.box_post_favor.insert(tk.END, "Waiting for trade entry...\nWhen a position opens, favorable flow confirmations appear here.")
            self.box_post_adverse.insert(tk.END, "Waiting for trade entry...\nOpposing warnings (absorption / spoof / OFI flip) appear here.")
            return

        rec = str(post.get("recommended_action", "MONITOR_NEUTRAL"))
        badge_col = theme.ACCENT_GREEN if rec == "HOLD_FAVORABLE" else (
            theme.ACCENT_AMBER if rec in ("LOCK_TIGHT_DEFENSE", "SHIFT_SL_WAIT") else (
                theme.ACCENT_RED if rec == "EARLY_DEFENSIVE_EXIT" else theme.ACCENT_CYAN
            )
        )
        self.lbl_post_badge.configure(
            text=(
                f"#{post.get('ticket')} {post.get('action')} {post.get('symbol')} @ ${post.get('entry_price', 0):,.2f} | "
                f"PnL: {post.get('pnl_atr', 0):+.2f}x ATR | Thesis: {post.get('thesis_score', 0):+.2f} -> {rec}"
            ),
            text_color=badge_col,
        )

        fav_lines = "\n".join(f"  + {r}" for r in post.get("in_favor_reasons", [])) or "  (No strong favor flow yet)"
        adv_lines = "\n".join(f"  ! {r}" for r in post.get("against_us_reasons", [])) or "  (No adverse warning signals detected)"
        self.box_post_favor.insert(tk.END, f"IN OUR FAVOR (Action: {rec}):\n{fav_lines}")
        self.box_post_adverse.insert(tk.END, f"AGAINST US / RISKS (Streak: {post.get('adverse_streak', 0)}):\n{adv_lines}")

    @staticmethod
    def _render_zone_list(box: ctk.CTkTextbox, zones: List[Dict[str, Any]], side: str) -> None:
        box.delete("1.0", tk.END)
        if not zones:
            box.insert(tk.END, f"No {side} zones mapped yet. Click 'Scan Live Roadmap' to analyze live Coinbase + MT5 chart.")
            return

        lines: List[str] = []
        for idx, z in enumerate(zones, start=1):
            src_txt = ", ".join(z.get("sources", [])[:2])
            status = z.get("status", "WAITING")
            verdict = z.get("arrival_verdict", "WAITING")
            hist_str = f"Chart {z.get('chart_touches', 0)}t ({z.get('chart_bounce_rate', 0.5)*100:.0f}%) | Mem {z.get('memory_visits', 0)}t ({z.get('memory_favor_prob', 0.5)*100:.0f}%)"
            ev_r = float(z.get("expected_r", (z.get("combined_confidence", 0.5) * z.get("planned_rr", 0.0)) - (1.0 - z.get("combined_confidence", 0.5))) or 0.0)
            lines.append(
                f"[{idx}] ${z['target_price']:,.2f} ({z.get('zone_low', z['target_price']):,.2f}-${z.get('zone_high', z['target_price']):,.2f} | {z['distance_atr']:.2f}x ATR) | {status} ({verdict})\n"
                f"    Plan: {side} ZONE ${z['target_price']:,.2f} | SL ${z['planned_sl']:,.2f} | TP ${z['planned_tp']:,.2f} (1:{z['planned_rr']:.1f}R) | P={z['combined_confidence']*100:.0f}% EV={ev_r:+.2f}R\n"
                f"    Sources: {src_txt} | {hist_str}"
            )
            fav_r = "; ".join(z.get("in_favor_rules", [])[:2])
            adv_r = "; ".join(z.get("against_us_rules", [])[:2])
            lines.append(f"    + Go With Us IF: {fav_r}")
            lines.append(f"    ! Against Us IF: {adv_r}")
            if z.get("matched_favor") or z.get("matched_adverse"):
                lines.append(f"    Live Arrival Check -> Score {z.get('behavior_score', 0):+.2f} | +{len(z.get('matched_favor', []))} / -{len(z.get('matched_adverse', []))}")
            lines.append("")

        box.insert(tk.END, "\n".join(lines))

    def _render_zone_memory(self) -> None:
        self.box_memory.delete("1.0", tk.END)
        if not self.engine or not hasattr(self.engine, "brain"):
            self.box_memory.insert(tk.END, "Zone recall memory active when engine connects.")
            return
        zm = self.engine.brain.time_tabula.zone_memory
        if not zm:
            self.box_memory.insert(tk.END, "No recorded price-zone visits yet. Time Tabula records outcomes from live trades and trapped fakeouts.")
            return

        records = [r for r in zm.values() if r.asset == self._selected_asset or not self._selected_asset]
        if not records:
            records = list(zm.values())
        records.sort(key=lambda r: r.last_visit_ts, reverse=True)

        header = f"{'ZONE':<16} {'VISITS':<7} {'BUY(W/L)':<10} {'SELL(W/L)':<10} {'LAST':<18} {'WINNING vs FAILING BEHAVIORS'}\n"
        sep = "-" * 105 + "\n"
        rows = [header + sep]
        for r in records[:15]:
            win_t = ",".join(r.top_winning_tags(2)) or "-"
            fail_t = ",".join(r.top_failing_tags(2)) or "-"
            rows.append(
                f"{r.zone_key:<16} {r.visit_count:<7} {r.buy_wins}W/{r.buy_losses}L{'':<4} {r.sell_wins}W/{r.sell_losses}L{'':<4} "
                f"{(r.last_outcome or '-')[:17]:<18} +[{win_t}] / -[{fail_t}]\n"
            )
        self.box_memory.insert(tk.END, "".join(rows))
