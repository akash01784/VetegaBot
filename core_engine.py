"""
Core Trading Engine orchestrating Data Feeds, Whale Analysis,
Institutional Order Flow / Liquidation Mapping, Risk Management, and Execution.
"""

from __future__ import annotations
import asyncio
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional, Any, Callable, Union
from queue import Queue

from config.settings import AppSettings
from data.order_book import OrderBook
from data.feed_manager import FeedManager
from algorithms.whale_strategy import WhaleOrderFlowStrategy, TradeSignal
from algorithms.gold_strategy import GoldOrderFlowStrategy
from algorithms.liquidity_walls import LiquidityWall
from algorithms.order_flow_mapper import OrderFlowMapper
from algorithms.trading_brain import TradingBrain
from algorithms.time_tabula import rebase_roadmap_payload
from algorithms.ai_advisor import MultiAIAdvisor
from algorithms.trend_analyzer import TrendAnalyzer
from algorithms.day_trader_engine import DayTraderAutoEngine
from risk.risk_manager import RiskManager
from execution.execution_manager import ExecutionManager

logger = logging.getLogger("SecretTrading.CoreEngine")


class CoreTradingEngine:
    """
    Main engine unifying data streaming, quantitative analytics, risk safeguards,
    institutional order flow / liquidation mapping, and broker execution into an asyncio event loop.
    Communicates with GUI thread via a thread-safe Queue.
    """

    def __init__(
        self,
        settings: AppSettings,
        ui_event_queue: Optional[Queue] = None,
        brain_memory_path: Optional[Union[str, Path]] = None,
    ):
        self.settings = settings
        self.ui_event_queue = ui_event_queue or Queue()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.is_running = False

        # Instantiate modules
        self.risk_manager = RiskManager(settings=self.settings)
        self.order_flow_mapper = OrderFlowMapper()
        self.brain = TradingBrain(settings=self.settings, memory_path=brain_memory_path)
        self.ai_advisor = MultiAIAdvisor(settings=self.settings)
        self.day_trader = DayTraderAutoEngine(settings=self.settings)
        self._last_day_trader_poll: float = 0.0
        self._day_trader_task: Optional[asyncio.Task] = None
        self._no_sl_exit_task: Optional[asyncio.Task] = None
        self._feed_failover_task: Optional[asyncio.Task] = None

        # Strategy selection: Gold Strategy vs Whale Strategy
        self.strategy = self._create_strategy()

        self.execution = ExecutionManager(
            settings=self.settings,
            risk_manager=self.risk_manager,
            on_order_event=self._on_order_event,
            on_account_update=self._on_account_update,
            brain=self.brain,
        )
        self.day_trader.attach_bridge(self.execution.bridge)

        self.feed = FeedManager(
            settings=self.settings,
            on_order_book_update=self._on_order_book_update,
            on_trade=self._on_trade,
            on_liquidation=self._on_liquidation,
            on_status_change=self._on_feed_status,
        )

        # Performance and telemetry
        self.last_price: float = 0.0
        self.tick_count: int = 0
        self.last_book_update_time: float = 0.0
        self._last_counter_flow_signal_time: float = 0.0
        self._last_signal_ts_by_asset: Dict[str, float] = {}
        self._latest_flow_map: Dict[str, Any] = {}
        self._latest_hyper_math: Dict[str, Any] = {}
        self._latest_imbalance: Dict[str, Any] = {}
        self._latest_top_imbalance: Dict[str, Any] = {}
        self._latest_trend_dir: str = "NEUTRAL"
        self._mt5_trend_dir: str = "NEUTRAL"
        self._mt5_live_mid: float = 0.0
        self._last_mt5_mid_poll: float = 0.0
        self._last_mt5_trend_poll: float = 0.0
        self._latest_tabula_roadmap: Dict[str, Any] = {}
        self._last_tabula_push_time: float = 0.0

    def _create_strategy(self):
        """Create specialized strategy based on active settings and symbol."""
        if self.settings.is_gold_active():
            logger.info("Initializing dedicated GOLD ORDER FLOW STRATEGY (Top-Class Imbalance & Gold Walls)...")
            return GoldOrderFlowStrategy(
                settings=self.settings,
                on_signal=self._on_strategy_signal,
                on_wall_pulled=self._on_wall_pulled,
            )
        else:
            logger.info("Initializing WHALE ORDER FLOW STRATEGY (Crypto / BTC)...")
            return WhaleOrderFlowStrategy(
                settings=self.settings,
                on_signal=self._on_strategy_signal,
                on_wall_pulled=self._on_wall_pulled,
                warmup_seconds=2.0,
                min_wall_persistence_s=0.5,
                min_book_updates=2,
            )

    def reload_strategy(self, new_settings: Optional[AppSettings] = None) -> None:
        """Reload or switch active algorithmic strategy."""
        if new_settings:
            self.settings = new_settings
            self.risk_manager.settings = new_settings
            self.execution.settings = new_settings
            self.feed.settings = new_settings
        self._mt5_live_mid = 0.0
        self._last_mt5_mid_poll = 0.0
        self.ai_advisor.update_settings(self.settings)
        self.strategy = self._create_strategy()


    def push_ui_event(self, event_type: str, data: Any) -> None:
        """Post an event to the GUI queue."""
        if self.ui_event_queue is not None:
            self.ui_event_queue.put({"type": event_type, "data": data, "time": time.time()})

    def get_exness_rates(self, symbol: Optional[str] = None, timeframe: str = "1m", count: int = 80) -> List[Dict[str, Any]]:
        """Fetch live candles directly from Exness MT5 terminal."""
        target_symbol = symbol or self.settings.exchange.mt5_symbol
        return self.execution.bridge._sync_get_rates(target_symbol, timeframe, count)

    def get_exness_live_tick(self, symbol: Optional[str] = None) -> Dict[str, Any]:
        """Fetch live bid, ask, and spread directly from Exness MT5."""
        target_symbol = symbol or self.settings.exchange.mt5_symbol
        return self.execution.bridge.get_live_tick(target_symbol)

    def _on_feed_status(self, status: str, detail: str) -> None:
        self.push_ui_event("FEED_STATUS", {"status": status, "detail": detail})

    def _on_liquidation(self, liq_data: Dict[str, Any]) -> None:
        event = self.order_flow_mapper.add_liquidation(
            symbol=liq_data.get("symbol", self.settings.exchange.crypto_symbol),
            side=liq_data.get("side", "SELL"),
            price=float(liq_data.get("price", 0.0)),
            volume=float(liq_data.get("volume", 0.0)),
            timestamp=float(liq_data.get("timestamp", time.time())),
        )
        self.push_ui_event("LIQUIDATION_EVENT", event.to_dict())

        # Feed liquidation data into strategy for signal scoring
        if hasattr(self.strategy, "on_liquidation_event"):
            try:
                self.strategy.on_liquidation_event(event.to_dict())
            except Exception as e:
                logger.error(f"Error feeding liquidation to strategy: {e}")

    def _on_order_book_update(self, book: OrderBook) -> None:
        self.last_book_update_time = time.time()
        # Evaluate order book in Whale Strategy
        signal = self.strategy.on_order_book_update(book)

        # Send telemetry to UI
        mid = book.mid_price
        if mid > 0:
            self.last_price = mid
            # Dynamically update forming candle and ATR with live order book mid price
            self.strategy.atr_calc.update_tick(price=mid, volume=0.0)

        imbalance = self.strategy.latest_imbalance
        top_imbalance = getattr(self.strategy, "latest_top_imbalance", {})
        bid_walls = [w.to_dict() for w in self.strategy.active_bid_walls[:5]]
        ask_walls = [w.to_dict() for w in self.strategy.active_ask_walls[:5]]
        current_atr = self.strategy.atr_calc.get_atr(mid)
        is_gold = self.settings.is_gold_active()
        min_notional = self.settings.gold.min_wall_notional_usd if is_gold else self.settings.whale.min_wall_notional_usd

        # Institutional pre-mapping of Big Orders, Imbalances, and Liquidation Pools
        flow_map = self.order_flow_mapper.generate_full_map(
            book=book,
            atr=current_atr,
            min_notional_usd=min_notional,
        )
        self._latest_flow_map = flow_map

        # Real-time large counter-order flow check for active positions
        if self.risk_manager.has_open_positions and getattr(self.settings.risk, "auto_flip_on_counter_flow", True):
            self._check_adverse_counter_flow(mid, current_atr, imbalance, top_imbalance, min_notional)

        # Refresh actual Exness MT5 broker trend every 10s so crypto sensor never trades against real MT5 chart
        now_t = time.time()
        if (now_t - self._last_mt5_trend_poll) >= 10.0 and not self.execution.bridge.use_mock:
            self._last_mt5_trend_poll = now_t
            self._refresh_mt5_broker_trend()

        # Update Brain's Hyper-Math Models, Institutional Absorption, and Top-Class Rejection Detector
        tape_tracker = getattr(self.strategy, "tape_tracker", None)
        delta_ratio = float(tape_tracker.delta_ratio) if tape_tracker is not None else 0.5
        vpin_val = float(getattr(tape_tracker, "vpin", 0.0) or 0.0) if tape_tracker is not None else 0.0
        interval_vol = (
            float(tape_tracker.rolling_buy_volume + tape_tracker.rolling_sell_volume)
            if tape_tracker is not None else 0.0
        )
        candles_list = self.strategy.atr_calc.get_candles()
        buy_lvls = [float(w.get("price", 0.0) or 0.0) for w in bid_walls]
        sell_lvls = [float(w.get("price", 0.0) or 0.0) for w in ask_walls]
        if isinstance(self._latest_tabula_roadmap, dict) and self._latest_tabula_roadmap:
            buy_lvls.extend(
                float(z.get("target_price", 0.0) or 0.0)
                for z in (self._latest_tabula_roadmap.get("buy_zones") or [])[:2]
            )
            sell_lvls.extend(
                float(z.get("target_price", 0.0) or 0.0)
                for z in (self._latest_tabula_roadmap.get("sell_zones") or [])[:2]
            )
        self._latest_imbalance = imbalance
        self._latest_top_imbalance = top_imbalance
        self._latest_trend_dir = TrendAnalyzer.analyze(candles_list, mid, current_atr).direction
        self._latest_hyper_math = self.brain.compute_hyper_math_and_absorption(
            symbol=book.symbol,
            mid=mid,
            atr=current_atr,
            top_imbalance=top_imbalance,
            macro_imbalance=imbalance,
            delta_ratio=delta_ratio,
            vpin=vpin_val,
            candles=candles_list,
            interval_volume=interval_vol,
            best_bid=book.best_bid[0] if book.best_bid else 0.0,
            best_ask=book.best_ask[0] if book.best_ask else 0.0,
            buy_levels=buy_lvls,
            sell_levels=sell_lvls,
        )

        cb_book = self.feed.get_source_book("coinbase")
        composite_score = float(top_imbalance.get("composite_score", imbalance.get("normalized_imbalance", 0.0)))
        self.brain.arm_coinbase_sniper_zones(
            symbol=book.symbol,
            mid=mid,
            atr=current_atr,
            coinbase_book=cb_book,
            global_book=book,
        )
        self.brain.update_market_playbook(
            symbol=book.symbol,
            mt5_symbol=self.settings.exchange.mt5_symbol,
            mid=mid,
            atr=current_atr,
            coinbase_book=cb_book,
            global_book=book,
            composite_score=composite_score,
        )
        v3_res = self.brain.evaluate_v3_entry(
            symbol=book.symbol,
            book=book,
            candles=candles_list,
            atr=current_atr,
            min_whale_usd=min_notional,
        )

        brain_enabled = getattr(self.settings.risk, "enable_trading_brain", True)
        tabula_enabled = brain_enabled and getattr(self.settings.risk, "enable_time_tabula", True)
        tabula_roadmap = None
        if tabula_enabled and mid > 0 and current_atr > 0:
            active_post_state = None
            book_family = self.risk_manager._asset_family(book.symbol)
            for trade in list(self.risk_manager.active_trades.values()):
                if self.risk_manager._asset_family(trade.symbol) != book_family:
                    continue
                eval_entry = trade.sensor_entry_price if getattr(trade, "sensor_entry_price", 0.0) > 0 else trade.entry_price
                active_post_state = self.brain.time_tabula.evaluate_post_entry_behavior(
                    ticket=trade.ticket,
                    symbol=trade.symbol,
                    action=trade.action,
                    entry_price=eval_entry,
                    current_price=mid,
                    current_sl=trade.current_sl,
                    atr=trade.atr if trade.atr > 0 else current_atr,
                    open_time=trade.open_time,
                    min_hold_seconds=getattr(self.settings.risk, "min_trade_hold_seconds", 45.0),
                    anchored_wall_price=trade.anchored_wall_price,
                    top_imbalance=top_imbalance,
                    macro_imbalance=imbalance,
                    delta_ratio=delta_ratio,
                    hyper_math=self._latest_hyper_math,
                    vpin=vpin_val,
                    candles=candles_list,
                    order_book=book,
                    no_sl_no_tp_mode=getattr(self.settings.risk, "no_sl_no_tp_mode", False),
                )
                if (
                    getattr(self.settings.risk, "enable_tabula_post_entry_guard", True)
                    and self.loop
                    and self.is_running
                    and active_post_state.recommended_action in ("LOCK_TIGHT_DEFENSE", "SHIFT_SL_WAIT", "EARLY_DEFENSIVE_EXIT")
                ):
                    asyncio.run_coroutine_threadsafe(
                        self.execution.apply_tabula_defense(active_post_state), self.loop
                    )

            tabula_roadmap = self.brain.time_tabula.build_roadmap(
                symbol=book.symbol,
                mt5_symbol=self.settings.exchange.mt5_symbol,
                mid=mid,
                atr=current_atr,
                coinbase_book=cb_book,
                global_book=book,
                candles=candles_list,
                flow_map=flow_map,
                trend_direction=self._latest_trend_dir,
                sl_atr_mult=self.settings.risk.sl_atr_mult,
                tp_atr_mult=self.settings.risk.tp_atr_mult,
                active_post_entry=active_post_state,
            )

        tabula_exec = None
        if tabula_roadmap is not None:
            if not self.risk_manager.has_open_positions and self.is_running:
                tabula_exec = self.brain.time_tabula.evaluate_arrival_and_behavior(
                    roadmap=tabula_roadmap,
                    top_imbalance=top_imbalance,
                    macro_imbalance=imbalance,
                    delta_ratio=delta_ratio,
                    hyper_math=self._latest_hyper_math,
                    vpin=vpin_val,
                    candles=candles_list,
                    coinbase_book=cb_book,
                    global_book=book,
                )
            self._refresh_mt5_live_mid()
            ui_roadmap = rebase_roadmap_payload(tabula_roadmap.to_dict(), self._mt5_live_mid)
            self._latest_tabula_roadmap = ui_roadmap
            if (now_t - self._last_tabula_push_time) >= 1.0:
                self._last_tabula_push_time = now_t
                self.push_ui_event("TABULA_UPDATE", self._latest_tabula_roadmap)

        if not self.risk_manager.has_open_positions and self.is_running:
            if brain_enabled and v3_res.all_confirmed and v3_res.action in ("BUY", "SELL"):
                v3_sig = TradeSignal(
                    signal_type=v3_res.action,
                    symbol=book.symbol,
                    mt5_symbol=self.settings.exchange.mt5_symbol,
                    price=mid,
                    atr=current_atr,
                    wall_price=v3_res.c2_big_order_price if v3_res.c2_big_order_price > 0 else mid,
                    wall_volume=v3_res.c2_big_order_usd / max(mid, 1.0),
                    wall_notional=v3_res.c2_big_order_usd,
                    wall_type="BID" if v3_res.action == "BUY" else "ASK",
                    imbalance_ratio=float(imbalance.get("imbalance_ratio", 1.0)),
                    normalized_imbalance=float(imbalance.get("normalized_imbalance", 0.0)),
                    reason=(
                        f"[V3 3-CONF] C1 Stack={v3_res.c1_stack_count} | C2 Z={v3_res.c2_z_score:.2f} | "
                        f"C3 Abs={v3_res.c3_absorption_pct:.0f}% (Wick={v3_res.c3_wick_ratio:.2f})"
                    ),
                    confidence=0.95,
                    model="V3_3CONF_ABSORPTION",
                    move_scale=1.85,
                    absorption_extreme_price=v3_res.c3_absorption_extreme,
                )
                if self._on_strategy_signal(v3_sig):
                    self.brain.mark_zone_consumed(book.symbol, mid, current_atr)
            elif tabula_exec is not None and not self.brain.is_zone_consumed(book.symbol, mid, current_atr):
                zone_wall = tabula_exec.zone_low if tabula_exec.side == "BUY" else tabula_exec.zone_high
                t_sig = TradeSignal(
                    signal_type=tabula_exec.side,
                    symbol=book.symbol,
                    mt5_symbol=self.settings.exchange.mt5_symbol,
                    price=mid,
                    atr=current_atr,
                    wall_price=zone_wall,
                    wall_volume=(tabula_exec.coinbase_order_usd / max(mid, 1.0)) if tabula_exec.coinbase_order_usd > 0 else 0.0,
                    wall_notional=tabula_exec.coinbase_order_usd,
                    wall_type="BID" if tabula_exec.side == "BUY" else "ASK",
                    imbalance_ratio=float(imbalance.get("imbalance_ratio", 1.0)),
                    normalized_imbalance=float(imbalance.get("normalized_imbalance", 0.0)),
                    reason=f"[TIME TABULA] {tabula_exec.side} @ ${tabula_exec.target_price:,.2f} | {', '.join(tabula_exec.matched_favor[:2])}",
                    confidence=tabula_exec.combined_confidence,
                    model="TIME_TABULA_ROADMAP",
                    move_scale=1.60,
                    target_reach_price=tabula_exec.planned_tp,
                    reach_reason=f"Tabula Roadmap Zone ({tabula_exec.zone_id})",
                )
                if self._on_strategy_signal(t_sig):
                    self.brain.mark_zone_consumed(book.symbol, mid, current_atr)
            elif (
                brain_enabled
                and isinstance(self._latest_hyper_math.get("rejection_point"), dict)
                and float(self._latest_hyper_math["rejection_point"].get("score", 0.0) or 0.0) >= 0.74
                and not self.brain.is_zone_consumed(book.symbol, mid, current_atr)
            ):
                rej_pt = self._latest_hyper_math["rejection_point"]
                r_side = str(rej_pt.get("action", "SELL")).upper()
                r_ext = float(rej_pt.get("absorption_zone_price", mid) or mid)
                r_sig = TradeSignal(
                    signal_type=r_side,
                    symbol=book.symbol,
                    mt5_symbol=self.settings.exchange.mt5_symbol,
                    price=mid,
                    atr=current_atr,
                    wall_price=r_ext,
                    wall_volume=interval_vol,
                    wall_notional=float(top_imbalance.get("top5_ask_usd" if r_side == "SELL" else "top5_bid_usd", 0.0)),
                    wall_type="ASK" if r_side == "SELL" else "BID",
                    imbalance_ratio=float(imbalance.get("imbalance_ratio", 1.0)),
                    normalized_imbalance=float(imbalance.get("normalized_imbalance", 0.0)),
                    reason=str(rej_pt.get("reason", f"[TOP-CLASS {r_side} REJECTION]")),
                    confidence=min(0.96, float(rej_pt.get("score", 0.74)) + 0.12),
                    model="TOP_CLASS_ABSORPTION_REJECTION",
                    move_scale=1.65,
                    absorption_extreme_price=r_ext,
                )
                if self._on_strategy_signal(r_sig):
                    self.brain.mark_zone_consumed(book.symbol, mid, current_atr)
            else:
                triggered_zone = self.brain.evaluate_sniper_zone_trigger(
                    symbol=book.symbol,
                    mid=mid,
                    atr=current_atr,
                    top_imbalance=top_imbalance,
                    macro_imbalance=imbalance,
                    flow_map=flow_map,
                    delta_ratio=delta_ratio,
                    candles=candles_list,
                    imbalance_level=3.0,
                ) if brain_enabled else None
                if triggered_zone:
                    z_action = "BUY" if triggered_zone.side == "BUY_ZONE" else "SELL"
                    z_sig = TradeSignal(
                        signal_type=z_action,
                        symbol=book.symbol,
                        mt5_symbol=self.settings.exchange.mt5_symbol,
                        price=mid,
                        atr=current_atr,
                        wall_price=triggered_zone.price,
                        wall_volume=triggered_zone.notional_usd / max(triggered_zone.price, 1.0),
                        wall_notional=triggered_zone.notional_usd,
                        wall_type="BID" if z_action == "BUY" else "ASK",
                        imbalance_ratio=float(imbalance.get("imbalance_ratio", 1.0)),
                        normalized_imbalance=float(imbalance.get("normalized_imbalance", 0.0)),
                        reason=f"[BRAIN SNIPER ZONE] Coinbase Big Order ${triggered_zone.notional_usd:,.0f} @ {triggered_zone.price:.2f} (Z={triggered_zone.z_score:.1f})",
                        confidence=0.92,
                        model="BRAIN_SNIPER_ZONE",
                        move_scale=1.75,
                    )
                    self._on_strategy_signal(z_sig)
                else:
                    ready_plan = self.brain.should_deploy_plan(book.symbol, cooldown_seconds=300.0) if brain_enabled else None
                    if ready_plan:
                        wall_tuple = ready_plan.coinbase_largest_bid if ready_plan.direction == "BUY" else ready_plan.coinbase_largest_ask
                        plan_sig = TradeSignal(
                            signal_type=ready_plan.direction,
                            symbol=ready_plan.symbol,
                            mt5_symbol=ready_plan.mt5_symbol,
                            price=mid,
                            atr=current_atr,
                            wall_price=wall_tuple[0] if wall_tuple[0] > 0 else (mid - current_atr if ready_plan.direction == "BUY" else mid + current_atr),
                            wall_volume=wall_tuple[1],
                            wall_notional=wall_tuple[2],
                            wall_type="BID" if ready_plan.direction == "BUY" else "ASK",
                            imbalance_ratio=float(imbalance.get("imbalance_ratio", 1.0)),
                            normalized_imbalance=float(imbalance.get("normalized_imbalance", 0.0)),
                            reason=f"[BRAIN PLAYBOOK] {ready_plan.action_plan} (Streak: {ready_plan.consistency_streak})",
                            confidence=0.85,
                            model="BRAIN_PLAYBOOK_PLAN",
                            move_scale=1.35,
                            target_reach_price=ready_plan.planned_tp,
                            reach_reason=f"Coinbase Largest Order Plan ({ready_plan.action_plan})",
                        )
                        self._on_strategy_signal(plan_sig)

        self.push_ui_event("MARKET_DATA", {
            "symbol": book.symbol,
            "mid_price": mid,
            "best_bid": book.best_bid,
            "best_ask": book.best_ask,
            "spread": book.spread,
            "imbalance": imbalance,
            "top_imbalance": top_imbalance,
            "is_gold": is_gold,
            "bid_walls": bid_walls,
            "ask_walls": ask_walls,
            "atr": current_atr,
            "order_flow_map": flow_map,
            "candles": self.strategy.atr_calc.get_candles(),
            "v3_status": v3_res.to_dict(),
            "hyper_math": self._latest_hyper_math,
            "rejection_point": self._latest_hyper_math.get("rejection_point"),
            "time_tabula": self._latest_tabula_roadmap,
        })


    def _on_trade(self, trade_data: Dict[str, Any]) -> None:
        self.tick_count += 1
        price = float(trade_data.get("price", 0.0))
        if price > 0:
            self.last_price = price
            # Inform strategy & V3 Footprint Delta/CVD engine
            self.strategy.on_trade(trade_data)
            cur_c = self.strategy.atr_calc.current_candle
            bar_ts = float(cur_c.timestamp) if cur_c is not None else 0.0
            # Normalize side <-> is_buyer_maker consistently across Binance, Bybit, and Coinbase
            if "is_buyer_maker" in trade_data:
                is_maker_buy = bool(trade_data.get("is_buyer_maker"))
            else:
                is_maker_buy = str(trade_data.get("side", "BUY")).upper() == "SELL"
            self.brain.v3_math.record_trade(
                volume=float(trade_data.get("volume", 0.0)),
                is_buyer_maker=is_maker_buy,
                bar_timestamp=bar_ts,
            )

            # Inform execution manager for trailing / BE updates
            if self.loop and self.is_running:
                asyncio.run_coroutine_threadsafe(
                    self.execution.on_market_tick(price, symbol=self.settings.exchange.mt5_symbol), self.loop
                )

            # O(1) Ultra-fast incremental bar update for ChartTab
            cur_c = self.strategy.atr_calc.current_candle
            if cur_c is not None:
                self.push_ui_event("CANDLE_TICK", {
                    "symbol": self.settings.exchange.crypto_symbol,
                    "price": price,
                    "candle": {
                        "open": cur_c.open,
                        "high": cur_c.high,
                        "low": cur_c.low,
                        "close": cur_c.close,
                        "volume": cur_c.volume,
                        "timestamp": cur_c.timestamp,
                    },
                    "is_new_bar": False,
                })

        self.push_ui_event("TRADE_TICK", trade_data)

    def _check_adverse_counter_flow(
        self,
        mid: float,
        current_atr: float,
        imbalance: Dict[str, Any],
        top_imbalance: Dict[str, Any],
        min_notional: float,
    ) -> None:
        """
        Detect large opposing institutional orders when price moves against an active entry.
        Emits a COUNTER_FLOW_REVERSAL signal so ExecutionManager closes the adverse trade
        and immediately opens a new position in the market's actual direction.
        """
        now = time.time()
        if (now - self._last_counter_flow_signal_time) < 10.0 or mid <= 0 or current_atr <= 0:
            return

        adverse_mult = getattr(self.settings.risk, "flip_adverse_atr_mult", 1.5)
        min_hold = getattr(self.settings.risk, "min_trade_hold_seconds", 45.0)
        top5_ratio = float(top_imbalance.get("top5_ratio", 1.0))
        composite_score = float(top_imbalance.get("composite_score", 0.0))
        macro_ratio = float(imbalance.get("imbalance_ratio", 1.0))
        norm_imb = float(imbalance.get("normalized_imbalance", 0.0))
        tape_tracker = getattr(self.strategy, "tape_tracker", None)
        delta_ratio = float(tape_tracker.delta_ratio) if tape_tracker is not None else 0.5

        for trade in list(self.risk_manager.active_trades.values()):
            if (now - trade.open_time) < min_hold:
                continue
            ref_entry = trade.sensor_entry_price if getattr(trade, "sensor_entry_price", 0.0) > 0 else trade.entry_price
            adverse_dist = (ref_entry - mid) if trade.action == "BUY" else (mid - ref_entry)
            if adverse_dist < (adverse_mult * current_atr):
                continue

            if trade.action == "BUY":
                ask_walls = getattr(self.strategy, "active_ask_walls", [])
                has_big_ask_wall = bool(ask_walls and ask_walls[0].notional >= min_notional)
                bearish_flow = (
                    (has_big_ask_wall and (top5_ratio <= 0.72 or composite_score <= -0.20 or delta_ratio <= 0.38))
                    or (composite_score <= -0.35 and delta_ratio <= 0.35)
                )
                if bearish_flow:
                    wall = ask_walls[0] if ask_walls else None
                    sig = TradeSignal(
                        signal_type="SELL",
                        symbol=self.settings.exchange.crypto_symbol,
                        mt5_symbol=self.settings.exchange.mt5_symbol,
                        price=mid,
                        atr=current_atr,
                        wall_price=wall.price if wall else (mid + current_atr),
                        wall_volume=wall.volume if wall else 0.0,
                        wall_notional=wall.notional if wall else 0.0,
                        wall_type="ASK",
                        imbalance_ratio=macro_ratio,
                        normalized_imbalance=norm_imb,
                        reason=f"Large Counter-Flow Reversal (BUY->SELL): Adverse {adverse_dist:.2f} | Score {composite_score:+.2f} | Delta {delta_ratio:.2f}",
                        anchored_wall_id=f"ASK_{wall.price}" if wall else "",
                        confidence=0.85,
                        model="COUNTER_FLOW_REVERSAL",
                    )
                    self._last_counter_flow_signal_time = now
                    self._on_strategy_signal(sig)
                    return

            elif trade.action == "SELL":
                bid_walls = getattr(self.strategy, "active_bid_walls", [])
                has_big_bid_wall = bool(bid_walls and bid_walls[0].notional >= min_notional)
                bullish_flow = (
                    (has_big_bid_wall and (top5_ratio >= 1.38 or composite_score >= 0.20 or delta_ratio >= 0.62))
                    or (composite_score >= 0.35 and delta_ratio >= 0.65)
                )
                if bullish_flow:
                    wall = bid_walls[0] if bid_walls else None
                    sig = TradeSignal(
                        signal_type="BUY",
                        symbol=self.settings.exchange.crypto_symbol,
                        mt5_symbol=self.settings.exchange.mt5_symbol,
                        price=mid,
                        atr=current_atr,
                        wall_price=wall.price if wall else (mid - current_atr),
                        wall_volume=wall.volume if wall else 0.0,
                        wall_notional=wall.notional if wall else 0.0,
                        wall_type="BID",
                        imbalance_ratio=macro_ratio,
                        normalized_imbalance=norm_imb,
                        reason=f"Large Counter-Flow Reversal (SELL->BUY): Adverse {adverse_dist:.2f} | Score {composite_score:+.2f} | Delta {delta_ratio:.2f}",
                        anchored_wall_id=f"BID_{wall.price}" if wall else "",
                        confidence=0.85,
                        model="COUNTER_FLOW_REVERSAL",
                    )
                    self._last_counter_flow_signal_time = now
                    self._on_strategy_signal(sig)
                    return

        return

    def evaluate_no_sl_trend_exit(
        self,
        trade: Any,
        current_price: float = 0.0,
        candles: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[str]:
        """
        Evaluate EMA9/21 cross or TrendAnalyzer reversal exit when no_sl_no_tp_mode is enabled.
        Returns exit reason string if the open position should be closed, else None.
        """
        if not getattr(self.settings.risk, "no_sl_no_tp_mode", False):
            return None

        bars = candles
        if not bars:
            if not self.execution.bridge.use_mock:
                bars = self.execution.bridge._sync_get_rates(trade.symbol, timeframe="15m", count=35)
            if not bars:
                fetched = self.day_trader.provider.fetch_candles(trade.symbol, timeframe="15m", count=35)
                bars = fetched.candles
            if not bars:
                bars = self.strategy.atr_calc.get_candles()

        if not bars or len(bars) < 22:
            return None

        closes = [float(b.get("close", 0.0)) for b in bars if float(b.get("close", 0.0)) > 0]
        if len(closes) < 22:
            return None

        eval_price = current_price if current_price > 0 else closes[-1]
        series = closes + ([eval_price] if current_price > 0 else [])

        def _ema(vals: List[float], period: int) -> float:
            alpha = 2.0 / (period + 1)
            e = vals[0]
            for v in vals[1:]:
                e = v * alpha + e * (1.0 - alpha)
            return e

        ema9 = _ema(series, 9)
        ema21 = _ema(series, 21)
        atr = max(float(getattr(trade, "atr", 0.0) or 0.0), 1.50 if "XAU" in trade.symbol.upper() else eval_price * 0.002)
        trend = TrendAnalyzer.analyze(bars[:-1], current_price=eval_price, atr=atr)

        if trade.action == "BUY":
            if ema9 < ema21 and eval_price < ema21:
                return f"EMA9/21 bearish cross ({ema9:.2f} < {ema21:.2f}, px={eval_price:.2f})"
            if trend.direction == "DOWN":
                return f"Trend reversal DOWN ({trend.reason})"
        elif trade.action == "SELL":
            if ema9 > ema21 and eval_price > ema21:
                return f"EMA9/21 bullish cross ({ema9:.2f} > {ema21:.2f}, px={eval_price:.2f})"
            if trend.direction == "UP":
                return f"Trend reversal UP ({trend.reason})"
        return None

    async def _no_sl_exit_loop(self) -> None:
        """Monitor open positions in No-SL/No-TP/No-BE mode and exit on EMA9/21 cross or reversal."""
        await asyncio.sleep(5.0)
        while self.is_running:
            try:
                if getattr(self.settings.risk, "no_sl_no_tp_mode", False) and self.risk_manager.has_open_positions:
                    min_hold = max(60.0, float(getattr(self.settings.risk, "min_trade_hold_seconds", 60.0) or 60.0))
                    now = time.time()
                    for ticket, trade in list(self.risk_manager.active_trades.items()):
                        if (now - trade.open_time) < min_hold:
                            continue
                        eval_px = self.last_price
                        if not self.execution.bridge.use_mock:
                            bid, ask = await self.execution.bridge.get_symbol_price(trade.symbol)
                            if bid > 0 and ask > 0:
                                eval_px = bid if trade.action == "BUY" else ask

                        exit_reason = await asyncio.to_thread(self.evaluate_no_sl_trend_exit, trade, eval_px)
                        if exit_reason:
                            logger.info(f"[NO-SL/TP TREND EXIT #{ticket}] {trade.action} {trade.symbol}: {exit_reason}")
                            res = await self.execution.bridge.close_position(ticket)
                            if res.get("retcode") == 10009 or self.execution.bridge.use_mock:
                                self.risk_manager.remove_trade(ticket)
                                self.execution.record_trade_closed(trade.symbol)
                                self.brain.diagnose_closed_trade(
                                    ticket=ticket,
                                    exit_price=eval_px,
                                    net_profit=float(res.get("profit", 0.0)),
                                    close_reason=f"NO_SL_TREND_EXIT: {exit_reason}",
                                )
                                self.push_ui_event("ORDER_EVENT", {
                                    "type": "ORDER_CLOSED_TREND_EXIT",
                                    "ticket": ticket,
                                    "symbol": trade.symbol,
                                    "reason": exit_reason,
                                    "time": time.time(),
                                })
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in No-SL/No-TP trend exit loop: {e}")
            await asyncio.sleep(10.0)

    async def _day_trader_loop(self) -> None:
        """
        Independent background loop for the separated 11-Skill Day-Trader System.
        Runs off the Main Strategy's order-book thread so multi-source fallback REST calls
        never delay Whale/Gold Order Flow execution, and continues working even if one
        data feed is blocked.
        """
        await asyncio.sleep(3.0)
        while self.is_running:
            try:
                if getattr(self.settings.risk, "enable_day_trader_auto", True):
                    fallback_candles = self.strategy.atr_calc.get_candles()
                    fallback_atr = self.strategy.atr_calc.get_atr(self.last_price)
                    await asyncio.to_thread(
                        self._evaluate_auto_day_trader,
                        fallback_candles,
                        fallback_atr,
                    )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in isolated 11-Skill DayTrader loop: {e}")
            await asyncio.sleep(20.0)

    def _evaluate_auto_day_trader(self, fallback_candles: List[Dict[str, Any]], fallback_atr: float) -> None:
        """
        Evaluate separated 24/7 11-Skill Day-Trader pipeline for Gold (XAUUSD) & Bitcoin (BTCUSD)
        and route approved plans through its own isolated signal gate -> MT5.
        """
        targets = [
            ("PAXGUSDT", "XAUUSD"),
            ("BTCUSDT", "BTCUSD"),
        ]
        active_mt5 = self.settings.exchange.mt5_symbol.upper()
        targets.sort(key=lambda t: 0 if t[1] in active_mt5 else 1)

        acc = getattr(self.execution, "_last_account_info", {}) or {}
        account_balance = float(acc.get("balance", 500.0) or 500.0)
        allow_double = getattr(self.settings.risk, "allow_double_entries", False)

        for crypto_sym, mt5_sym in targets:
            fb = fallback_candles if mt5_sym in active_mt5 else None
            sig, report, symbol_candles = self.day_trader.evaluate_with_11_skills(
                crypto_symbol=crypto_sym,
                mt5_symbol=mt5_sym,
                fallback_candles=fb,
                account_balance=account_balance,
                write_plan=True,
                run_news_check=True,
                consume_session=False,
            )
            if report.get("skills"):
                self.push_ui_event("DAY_TRADER_SKILLS_UPDATE", report)

            ws_live_for_active = (mt5_sym in active_mt5) and self.last_book_update_time > 0 and ((time.time() - self.last_book_update_time) < 6.0)
            if getattr(self.settings.risk, "enable_time_tabula", True) and not ws_live_for_active and symbol_candles and len(symbol_candles) >= 12:
                asset_key = self.risk_manager._asset_family(mt5_sym)
                prev_rm = self.brain.time_tabula.roadmaps.get(asset_key)
                if prev_rm is None or (time.time() - prev_rm.updated_at) > 10.0:
                    c_atr = float((report.get("skills", {}).get("exit", {}).get("data", {}) or {}).get("atr", 0.0) or 0.0)
                    c_mid = float(symbol_candles[-1].get("close", 0.0) or 0.0)
                    if c_mid > 0:
                        if c_atr <= 0:
                            c_atr = sum(abs(float(x.get("high", 0.0)) - float(x.get("low", 0.0))) for x in symbol_candles[-14:]) / max(1, min(14, len(symbol_candles)))
                        c_trend = self._compute_trend_direction(mt5_sym, symbol_candles)
                        cb_book = self.feed.get_source_book("coinbase") if mt5_sym in active_mt5 else None
                        liq_zones = [
                            {"center_price": lz.center_price, "leverage_tier": lz.leverage_tier, "zone_type": lz.zone_type}
                            for lz in self.order_flow_mapper.map_liquidation_zones(c_mid, c_atr)
                        ]
                        rm_multi = self.brain.time_tabula.build_roadmap(
                            symbol=crypto_sym,
                            mt5_symbol=mt5_sym,
                            mid=c_mid,
                            atr=c_atr,
                            coinbase_book=cb_book,
                            candles=symbol_candles,
                            flow_map={"liquidation_zones": liq_zones},
                            trend_direction=c_trend,
                            sl_atr_mult=self.settings.risk.sl_atr_mult,
                            tp_atr_mult=self.settings.risk.tp_atr_mult,
                        )
                        self.push_ui_event("TABULA_UPDATE", rm_multi.to_dict())

            if not sig:
                continue

            if self.risk_manager.has_open_positions and not allow_double:
                continue

            self.push_ui_event("DAY_TRADER_PLAN", self.day_trader.latest_plans.get(mt5_sym, {}))
            if self._on_day_trader_signal(sig, symbol_candles):
                sess_key = str((self.day_trader.latest_plans.get(mt5_sym) or {}).get("session") or "")
                if sess_key:
                    self.day_trader._consumed_sessions[mt5_sym] = sess_key
                return

    @staticmethod
    def _compute_trend_direction(mt5_sym: str, rates: List[Dict[str, Any]]) -> str:
        """Compute EMA9/EMA21 trend direction ('UP', 'DOWN', 'NEUTRAL') from broker/feed candles."""
        if not rates or len(rates) < 10:
            return "NEUTRAL"
        closes = [float(r["close"]) for r in rates]
        cur_p = closes[-1]

        def _ema_last(vals: List[float], p: int) -> float:
            a = 2.0 / (p + 1)
            e = vals[0]
            for v in vals[1:]:
                e = v * a + e * (1.0 - a)
            return e

        ema9 = _ema_last(closes, 9)
        ema21 = _ema_last(closes, 21)
        avg_range = sum(float(r["high"]) - float(r["low"]) for r in rates[-10:]) / 10.0
        threshold = max(avg_range * 0.12, 0.50 if "XAU" in mt5_sym.upper() else cur_p * 0.0003)
        if ema9 > ema21 + threshold and cur_p >= ema9:
            return "UP"
        if ema9 < ema21 - threshold and cur_p <= ema9:
            return "DOWN"
        return "NEUTRAL"

    def _on_day_trader_signal(
        self,
        signal: TradeSignal,
        symbol_candles: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """
        Isolated signal validation & dispatch for the 11-Skill Day-Trader System.
        Evaluates strictly against THAT signal's own symbol candles and MT5 trend
        (never mixing Gold and Bitcoin) and never alters Main Strategy state.
        """
        target_sym = signal.mt5_symbol or self.settings.exchange.mt5_symbol
        candles = symbol_candles or []
        if not candles:
            fetched = self.day_trader.provider.fetch_candles(target_sym, timeframe="15m", count=45)
            candles = fetched.candles

        # 1. Per-symbol trend alignment check (strictly isolated to signal.mt5_symbol)
        if candles:
            sym_trend = self._compute_trend_direction(target_sym, candles)
            if (sym_trend == "DOWN" and signal.signal_type == "BUY") or (sym_trend == "UP" and signal.signal_type == "SELL"):
                logger.warning(
                    f"[11-SKILL DAYTRADER] Blocked {signal.signal_type} {target_sym}: "
                    f"own 15m chart trend is {sym_trend}"
                )
                self.push_ui_event("ORDER_EVENT", {
                    "type": "ORDER_BLOCKED_MT5_TREND",
                    "symbol": target_sym,
                    "action": signal.signal_type,
                    "details": f"[11-Skill] {target_sym} chart trend is {sym_trend}",
                    "time": time.time(),
                })
                return False

        # 2. Optional TradingBrain candle-quality & SL-safety checks using THIS symbol's own candles
        if getattr(self.settings.risk, "enable_trading_brain", True) and len(candles) >= 10:
            eq_ok, eq_reason = self.brain.check_entry_quality(
                action=signal.signal_type,
                mid=signal.price,
                atr=signal.atr,
                candles=candles,
            )
            if not eq_ok:
                logger.warning(f"[11-SKILL DAYTRADER] Entry quality blocked {signal.signal_type} {target_sym}: {eq_reason}")
                self.push_ui_event("ORDER_EVENT", {
                    "type": "ORDER_BLOCKED_ENTRY_QUALITY",
                    "symbol": target_sym,
                    "action": signal.signal_type,
                    "details": f"[11-Skill] {eq_reason}",
                    "time": time.time(),
                })
                return False

            sl_ok, sl_reason = self.brain.verify_sl_safety_filter(
                action=signal.signal_type,
                mid=signal.price,
                atr=signal.atr,
                candles=candles,
            )
            if not sl_ok:
                logger.warning(f"[11-SKILL DAYTRADER] SL-safety blocked {signal.signal_type} {target_sym}: {sl_reason}")
                self.push_ui_event("ORDER_EVENT", {
                    "type": "ORDER_BLOCKED_SL_SAFETY",
                    "symbol": target_sym,
                    "action": signal.signal_type,
                    "details": f"[11-Skill] {sl_reason}",
                    "time": time.time(),
                })
                return False

        logger.info(
            f"[11-SKILL DAYTRADER SIGNAL] {signal.signal_type} {target_sym} @ {signal.price:.2f} | "
            f"Scale: {getattr(signal, 'move_scale', 1.4):.2f}x | {signal.reason}"
        )
        self.push_ui_event("SIGNAL_GENERATED", signal.to_dict())

        if self.loop and self.is_running:
            asyncio.run_coroutine_threadsafe(
                self.execution.process_signal(signal), self.loop
            )
        return True

    def _refresh_mt5_live_mid(self) -> None:
        """Cache live Exness MT5 broker mid price (throttled) for cross-venue UI alignment."""
        if self.execution.bridge.use_mock:
            return
        now = time.time()
        if (now - self._last_mt5_mid_poll) < 2.0:
            return
        self._last_mt5_mid_poll = now
        try:
            bid, ask = self.execution.bridge._sync_get_symbol_price(self.settings.exchange.mt5_symbol)
            if bid > 0 and ask > 0:
                self._mt5_live_mid = (bid + ask) / 2.0
        except Exception:
            pass

    def _refresh_mt5_broker_trend(self) -> None:
        """Read actual MT5 broker 15m & 1h candles to determine true macro broker trend direction."""
        try:
            mt5_sym = self.settings.exchange.mt5_symbol
            rates_15m = self.execution.bridge._sync_get_rates(mt5_sym, timeframe="15m", count=30)
            rates_1h = self.execution.bridge._sync_get_rates(mt5_sym, timeframe="1h", count=30)
            rates = rates_1h if (rates_1h and len(rates_1h) >= 15) else rates_15m
            if not rates or len(rates) < 10:
                return
            self._mt5_trend_dir = self._compute_trend_direction(mt5_sym, rates)
        except Exception:
            pass

    def _on_strategy_signal(self, signal: TradeSignal) -> bool:
        sig_model = str(getattr(signal, "model", "") or "")
        sig_fam = self.risk_manager._asset_family(signal.mt5_symbol or signal.symbol or self.settings.exchange.mt5_symbol)
        # Throttle back-to-back Brain/V3/Tabula/Playbook signal firing in live mode (>= 45s per asset)
        if not self.execution.bridge.use_mock and sig_model != "COUNTER_FLOW_REVERSAL":
            now_sig = time.time()
            last_s = self._last_signal_ts_by_asset.get(sig_fam, 0.0)
            if last_s > 0.0 and (now_sig - last_s) < 45.0:
                return False

        # Block trades that go against the actual MT5 broker chart trend
        if self._mt5_trend_dir == "DOWN" and signal.signal_type == "BUY":
            logger.warning(f"MT5 BROKER TREND BLOCKED BUY: Exness {signal.mt5_symbol} chart is in DOWNTREND")
            self.push_ui_event("ORDER_EVENT", {
                "type": "ORDER_BLOCKED_MT5_TREND",
                "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                "action": signal.signal_type,
                "details": f"Exness {signal.mt5_symbol} chart is DOWNTREND (BUY blocked)",
                "time": time.time(),
            })
            return False
        if self._mt5_trend_dir == "UP" and signal.signal_type == "SELL":
            logger.warning(f"MT5 BROKER TREND BLOCKED SELL: Exness {signal.mt5_symbol} chart is in UPTREND")
            self.push_ui_event("ORDER_EVENT", {
                "type": "ORDER_BLOCKED_MT5_TREND",
                "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                "action": signal.signal_type,
                "details": f"Exness {signal.mt5_symbol} chart is UPTREND (SELL blocked)",
                "time": time.time(),
            })
            return False
        # Strict Zero-Contradiction Alignment Gate (when TradingBrain is enabled)
        if getattr(self.settings.risk, "enable_trading_brain", True) and self._latest_flow_map and self._latest_top_imbalance:
            tape_tracker = getattr(self.strategy, "tape_tracker", None)
            delta_ratio = float(tape_tracker.delta_ratio) if tape_tracker is not None else 0.5
            vpin_val = float(getattr(tape_tracker, "vpin", 0.0) or 0.0) if tape_tracker is not None else 0.0
            aligned, align_reason = self.brain.verify_imbalance_alignment(
                action=signal.signal_type,
                top_imbalance=self._latest_top_imbalance,
                macro_imbalance=self._latest_imbalance,
                flow_map=self._latest_flow_map,
                delta_ratio=delta_ratio,
                trend_direction=self._latest_trend_dir,
                hyper_math=self._latest_hyper_math,
                vpin=vpin_val,
                symbol=signal.mt5_symbol or signal.symbol,
            )
            if not aligned:
                logger.warning(f"BRAIN ALIGNMENT BLOCKED {signal.signal_type} ({signal.model}): {align_reason}")
                self.push_ui_event("ORDER_EVENT", {
                    "type": "ORDER_BLOCKED_ALIGNMENT",
                    "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                    "action": signal.signal_type,
                    "details": align_reason,
                    "time": time.time(),
                })
                return False

        # Anti-Chasing & SL-Safety Filters (when TradingBrain is enabled)
        if getattr(self.settings.risk, "enable_trading_brain", True):
            candles = self.strategy.atr_calc.get_candles()
            eq_ok, eq_reason = self.brain.check_entry_quality(
                action=signal.signal_type,
                mid=signal.price,
                atr=signal.atr,
                candles=candles,
            )
            if not eq_ok:
                logger.warning(f"BRAIN ENTRY QUALITY BLOCKED {signal.signal_type}: {eq_reason}")
                self.push_ui_event("ORDER_EVENT", {
                    "type": "ORDER_BLOCKED_ENTRY_QUALITY",
                    "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                    "action": signal.signal_type,
                    "details": eq_reason,
                    "time": time.time(),
                })
                return False

            # 2025-2026 Forensic SL-Prevention Filter (Counter-color candle, chop, spike)
            sl_ok, sl_reason = self.brain.verify_sl_safety_filter(
                action=signal.signal_type,
                mid=signal.price,
                atr=signal.atr,
                candles=candles,
            )
            if not sl_ok:
                logger.warning(f"BRAIN SL-SAFETY BLOCKED {signal.signal_type}: {sl_reason}")
                self.push_ui_event("ORDER_EVENT", {
                    "type": "ORDER_BLOCKED_SL_SAFETY",
                    "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                    "action": signal.signal_type,
                    "details": sl_reason,
                    "time": time.time(),
                })
                return False

        if getattr(self.settings.ai, "require_ai_alignment_for_auto_trade", False):
            ai_ok, ai_reason = self.ai_advisor.should_gate_trade(
                signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                signal.signal_type,
            )
            if not ai_ok:
                logger.warning(f"AI GATE BLOCKED {signal.signal_type}: {ai_reason}")
                self.push_ui_event("ORDER_EVENT", {
                    "type": "ORDER_BLOCKED_AI_GATE",
                    "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                    "action": signal.signal_type,
                    "details": ai_reason,
                    "time": time.time(),
                })
                return False

        # Enrich signal with optimal structural market reach from live order book & liquidation map
        if signal.target_reach_price <= 0 and self._latest_flow_map:
            reach_p, refined_scale, reach_reason = OrderFlowMapper.estimate_optimal_reach(
                action=signal.signal_type,
                entry_price=signal.price,
                atr=signal.atr,
                big_bids=self._latest_flow_map.get("big_bids", []),
                big_asks=self._latest_flow_map.get("big_asks", []),
                liq_zones=self._latest_flow_map.get("liquidation_zones", []),
                base_move_scale=getattr(signal, "move_scale", 1.0),
            )
            if reach_p > 0:
                signal.target_reach_price = reach_p
                signal.move_scale = refined_scale
                signal.reach_reason = reach_reason

        logger.info(
            f"STRATEGY SIGNAL: {signal.signal_type} @ {signal.price:.2f} | "
            f"Scale: {getattr(signal, 'move_scale', 1.0):.2f}x"
            + (f" | Reach: {signal.target_reach_price:.2f} ({signal.reach_reason})" if signal.target_reach_price > 0 else "")
        )
        self._last_signal_ts_by_asset[sig_fam] = time.time()
        self.push_ui_event("SIGNAL_GENERATED", signal.to_dict())

        # Forward to execution engine
        if self.loop and self.is_running:
            asyncio.run_coroutine_threadsafe(
                self.execution.process_signal(signal), self.loop
            )
        return True

    def _on_wall_pulled(self, wall: LiquidityWall) -> None:
        logger.info(f"WALL PULLED: {wall.wall_type} @ {wall.price:.2f}")
        self.push_ui_event("WALL_PULLED", wall.to_dict())

        if self.loop and self.is_running:
            asyncio.run_coroutine_threadsafe(
                self.execution.on_wall_pulled(wall), self.loop
            )

    def _on_order_event(self, event: Dict[str, Any]) -> None:
        self.push_ui_event("ORDER_EVENT", event)

    def _on_account_update(self, acc_info: Dict[str, Any]) -> None:
        self.push_ui_event("ACCOUNT_UPDATE", acc_info)

    async def start(self) -> None:
        """Start the entire automated trading system."""
        if self.is_running:
            return
        self.loop = asyncio.get_running_loop()
        self.is_running = True
        logger.info("Initializing Core Trading Engine...")

        # 1. Start execution bridge
        exec_ok = await self.execution.start()
        if not exec_ok:
            logger.warning("Execution engine started with warnings; check MT5 status.")
            self.push_ui_event("LOG_ENTRY", {
                "level": "WARN",
                "message": "⚠️ MT5 Execution Bridge is OFFLINE! Verify MetaTrader 5 terminal is open and logged in, or enable 'Simulation Mode' in Configuration tab to trade in paper-trading simulation.",
            })

        # 2. Seed ATR from historical klines if possible
        logger.info("Seeding ATR calculator with historical candles...")
        await self.strategy.atr_calc.initialize_from_binance()

        # 3. Start data feed
        await self.feed.start()

        # 4. Start isolated 11-Skill Day-Trader loop, No-SL exit monitor, and WS->MT5 failover watchdog
        self._day_trader_task = asyncio.create_task(self._day_trader_loop())
        self._no_sl_exit_task = asyncio.create_task(self._no_sl_exit_loop())
        self._feed_failover_task = asyncio.create_task(self._feed_failover_loop())
        logger.info("Core Trading Engine is fully operational.")

    async def _feed_failover_loop(self) -> None:
        """
        Automatic WS Latency -> Exness MT5 Live Failover Watchdog:
        If all WebSocket order-book sources stall/lag (>= 6s without update), automatically
        pull live MT5 broker ticks & candles so price, ATR, trailing/BE, and DayTrader stay uninterrupted.
        """
        await asyncio.sleep(4.0)
        while self.is_running:
            try:
                now = time.time()
                stale = (self.last_book_update_time == 0.0) or ((now - self.last_book_update_time) >= 6.0)
                if stale and not self.execution.bridge.use_mock and self.execution.bridge.is_connected:
                    tick = await asyncio.to_thread(self.get_exness_live_tick)
                    bid = float(tick.get("bid", 0.0) or 0.0)
                    ask = float(tick.get("ask", 0.0) or 0.0)
                    if bid > 0 and ask > 0:
                        mid = (bid + ask) / 2.0
                        self.last_price = mid
                        self._mt5_live_mid = mid
                        self.strategy.atr_calc.update_tick(price=mid, volume=0.0, timestamp=now)
                        await self.execution.on_market_tick(mid, symbol=self.settings.exchange.mt5_symbol)
                        self.push_ui_event("FEED_STATUS", {
                            "status": "CONNECTED",
                            "detail": f"Failover Active: Exness MT5 Live ({self.settings.exchange.mt5_symbol} @ {mid:.2f})",
                        })
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"WS->MT5 failover watchdog note: {e}")
            await asyncio.sleep(3.0)

    async def stop(self) -> None:
        """Stop data feeds and execution bridge."""
        if not self.is_running:
            return
        self.is_running = False
        logger.info("Stopping Core Trading Engine...")
        for task_attr in ("_day_trader_task", "_no_sl_exit_task", "_feed_failover_task"):
            t = getattr(self, task_attr, None)
            if t:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
                setattr(self, task_attr, None)
        await self.feed.stop()
        await self.execution.stop()
        logger.info("Core Trading Engine stopped.")
