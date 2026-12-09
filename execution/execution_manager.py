"""
MT5 Execution Manager coordinating live order dispatch, position tracking,
protective modifications (BE/Trailing), and emergency wall pull closures.
"""

from __future__ import annotations
import asyncio
import logging
import time
from typing import Dict, List, Optional, Any, Callable

from config.settings import AppSettings
from execution.mt5_bridge import MT5ExecutionBridge
from risk.risk_manager import RiskManager
from algorithms.whale_strategy import TradeSignal
from algorithms.liquidity_walls import LiquidityWall
from algorithms.trading_brain import TradingBrain

logger = logging.getLogger("VetegaBot.ExecutionManager")


class ExecutionManager:
    """
    Coordinates algorithmic signal execution on MT5 with strict single-entry risk enforcement,
    circuit breakers, and dynamic order management.
    """

    def __init__(
        self,
        settings: AppSettings,
        risk_manager: RiskManager,
        on_order_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_account_update: Optional[Callable[[Dict[str, Any]], None]] = None,
        brain: Optional[TradingBrain] = None,
    ):
        self.settings = settings
        self.risk_manager = risk_manager
        self.on_order_event = on_order_event
        self.on_account_update = on_account_update
        self.brain = brain or TradingBrain(settings=settings)

        self.bridge = MT5ExecutionBridge(settings.mt5)
        self.is_running = False
        self._monitor_task: Optional[asyncio.Task] = None
        self._last_account_info: Dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._is_submitting_order = False
        self._last_flip_time: float = 0.0
        self._last_tabula_defense_time: Dict[int, float] = {}
        self._last_close_ts_by_asset: Dict[str, float] = {}
        self.post_close_cooldown_seconds: float = -1.0  # -1 = auto (45s live MT5, 0s in offline mock tests)

    def _effective_post_close_cooldown(self) -> float:
        if self.post_close_cooldown_seconds >= 0.0:
            return float(self.post_close_cooldown_seconds)
        return 0.0 if self.bridge.use_mock else 45.0

    def record_trade_closed(self, symbol: str) -> None:
        fam = self.risk_manager._asset_family(symbol)
        if fam:
            self._last_close_ts_by_asset[fam] = time.time()

    async def _adopt_existing_mt5_positions(self) -> None:
        """Re-register already-open bot MT5 positions on startup so BE, Trailing & Profit-Lock resume seamlessly."""
        if self.bridge.use_mock:
            return
        try:
            positions = await self.bridge.get_open_positions()
        except Exception:
            return
        if not positions:
            return

        no_sl_tp = getattr(self.settings.risk, "no_sl_no_tp_mode", False)
        atr_tf = getattr(self.settings.risk, "atr_timeframe", "5m") or "5m"
        for p in positions:
            ticket = int(p.get("ticket", 0) or 0)
            if ticket <= 0 or ticket in self.risk_manager.active_trades:
                continue
            if int(p.get("magic", 0) or 0) != self.bridge.MAGIC_NUMBER:
                continue

            sym = str(p.get("symbol", "") or "")
            action = "BUY" if int(p.get("type", 0) or 0) == 0 else "SELL"
            entry_p = float(p.get("price_open", 0.0) or 0.0)
            cur_p = float(p.get("price_current", entry_p) or entry_p)
            vol = float(p.get("volume", 0.01) or 0.01)
            sl = float(p.get("sl", 0.0) or 0.0)
            tp = float(p.get("tp", 0.0) or 0.0)
            if entry_p <= 0 or not sym:
                continue

            is_gold = "XAU" in sym.upper() or "GOLD" in sym.upper()
            atr_val = 2.5 if is_gold else (entry_p * 0.0025)
            try:
                rates = await self.bridge.get_rates(sym, timeframe=atr_tf, count=24)
                if rates and len(rates) >= 5:
                    trs = [
                        max(float(rates[i]["high"]) - float(rates[i]["low"]), abs(float(rates[i]["high"]) - float(rates[i - 1]["close"])), abs(float(rates[i]["low"]) - float(rates[i - 1]["close"])))
                        for i in range(1, len(rates))
                    ]
                    atr_val = max(sum(trs[-14:]) / len(trs[-14:]), 1.2 if is_gold else entry_p * 0.001)
            except Exception:
                pass

            if not no_sl_tp and (sl <= 0.0 or tp <= 0.0):
                sl_dist = max(1.5 if is_gold else entry_p * 0.001, self.settings.risk.sl_atr_mult * atr_val)
                tp_dist = max(sl_dist * 1.8, self.settings.risk.tp_atr_mult * atr_val)
                if action == "BUY":
                    if sl <= 0.0:
                        sl = round(min(entry_p, cur_p) - sl_dist, 2)
                    if tp <= 0.0:
                        tp = round(max(entry_p, cur_p) + tp_dist, 2)
                else:
                    if sl <= 0.0:
                        sl = round(max(entry_p, cur_p) + sl_dist, 2)
                    if tp <= 0.0:
                        tp = round(min(entry_p, cur_p) - tp_dist, 2)
                mod_res = await self.bridge.modify_position(ticket=ticket, sl=sl, tp=tp)
                if mod_res.get("retcode") in (10009, 10025):
                    sl = float(mod_res.get("sl", sl) or sl)
                    tp = float(mod_res.get("tp", tp) or tp)

            trade = self.risk_manager.register_trade(
                ticket=ticket,
                symbol=sym,
                action=action,
                entry_price=entry_p,
                volume=vol,
                atr=atr_val,
                sl=sl,
                tp=tp,
            )
            if cur_p > 0:
                trade.highest_price = max(entry_p, cur_p)
                trade.lowest_price = min(entry_p, cur_p)
                if not no_sl_tp and sl > 0 and ((action == "BUY" and sl >= entry_p) or (action == "SELL" and sl <= entry_p)):
                    trade.break_even_activated = True
            logger.info(f"Recovered open bot MT5 position #{ticket} ({action} {vol} {sym} @ {entry_p:.2f}, SL={sl:.2f}, TP={tp:.2f}, ATR={atr_val:.2f})")

    async def start(self) -> bool:
        """Start the execution engine and background monitor."""
        if self.is_running:
            return True

        connected = await self.bridge.connect()
        if not connected:
            logger.error("Failed to connect MT5 execution bridge")
            return False

        self.is_running = True
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        logger.info("Execution Manager started successfully")
        await self._adopt_existing_mt5_positions()

        # Run initial MT5 Forensic Audit via TradingBrain
        try:
            deals = await self.bridge.get_recent_deals(days=7)
            if deals:
                audit = self.brain.audit_mt5_deals(deals)
                logger.info(f"[BRAIN AUDIT] Analyzed {audit['analyzed_trades']} MT5 trades | Win Rate: {audit['win_rate']}% | Net: ${audit['net_pnl']:+.2f} | Breakdown: {audit['failure_breakdown']}")
                if self.on_order_event:
                    self.on_order_event({"type": "BRAIN_DIAGNOSIS", "audit": audit, "time": time.time()})
        except Exception as e:
            logger.debug(f"Initial Brain MT5 audit skipped: {e}")

        return True

    async def stop(self) -> None:
        """Gracefully stop execution manager and disconnect MT5."""
        self.is_running = False
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
            self._monitor_task = None

        await self.bridge.disconnect()
        logger.info("Execution Manager stopped")

    async def process_signal(self, signal: TradeSignal) -> Optional[Dict[str, Any]]:
        """
        Evaluate and execute incoming TradeSignal with strict double-entry prevention.
        """
        if not self.is_running or not self.bridge.is_connected:
            logger.warning("Ignoring signal: Execution Manager not connected to MT5")
            if self.on_order_event:
                self.on_order_event({
                    "type": "ORDER_REJECTED",
                    "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                    "action": signal.signal_type,
                    "error": "MT5 Terminal is not connected! Open MT5 and verify login, or enable 'Simulation Mode' in Configuration tab.",
                    "time": time.time(),
                })
            return None

        async with self._lock:
            if self._is_submitting_order:
                logger.warning(f"Rejecting {signal.signal_type} signal: An order submission is already in flight")
                return None

            # Strict Single-Entry Enforcement:
            # If ANY position is open on MT5 or inside RiskManager, DO NOT open another!
            current_positions = await self.bridge.get_open_positions()
            num_positions = max(len(current_positions), len(self.risk_manager.active_trades))

            allow_double = getattr(self.settings.risk, "allow_double_entries", False)
            max_allowed = self.settings.risk.max_open_positions if allow_double else 1

            # Smart Counter-Flow Reversal: Close adverse opposing position and immediately flip
            if num_positions >= max_allowed and getattr(self.settings.risk, "auto_flip_on_counter_flow", True):
                flipped = await self._try_reverse_opposing_positions(signal, current_positions)
                if flipped:
                    current_positions = await self.bridge.get_open_positions()
                    num_positions = max(len(current_positions), len(self.risk_manager.active_trades))

            if num_positions >= max_allowed:
                logger.warning(
                    f"DOUBLE ENTRY BLOCKED: Existing position active ({len(current_positions)} on MT5, "
                    f"{len(self.risk_manager.active_trades)} in RiskManager). "
                    f"Rejecting new {signal.signal_type} entry until current position is fully closed."
                )
                if self.on_order_event:
                    self.on_order_event({
                        "type": "ORDER_BLOCKED_EXISTING_TRADE",
                        "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                        "action": signal.signal_type,
                        "details": f"Position already active ({len(current_positions)} on MT5). Max allowed: {max_allowed}",
                        "time": time.time(),
                    })
                return None

            # Post-close whipsaw cooldown guard (blocks immediate same-second re-entries after a close)
            target_fam = self.risk_manager._asset_family(signal.mt5_symbol or signal.symbol or self.settings.exchange.mt5_symbol)
            post_cd = self._effective_post_close_cooldown()
            if post_cd > 0.0 and getattr(signal, "model", "") != "COUNTER_FLOW_REVERSAL":
                last_cl = self._last_close_ts_by_asset.get(target_fam, 0.0)
                if last_cl > 0.0 and (time.time() - last_cl) < post_cd:
                    rem = round(post_cd - (time.time() - last_cl), 1)
                    logger.info(f"POST-CLOSE COOLDOWN BLOCKED {signal.signal_type} {target_fam}: wait {rem}s")
                    return None

            # Fetch latest account info
            acc = await self.bridge.get_account_info()
            balance = float(acc.get("balance", 10000.0))
            equity = float(acc.get("equity", balance))

            # Brain Pre-Trade Gate (Cooling-off / Suppressed Model check)
            brain_ok, brain_reason = self.brain.can_execute_signal(getattr(signal, "model", "INSTITUTIONAL_CORE"))
            if not brain_ok:
                logger.warning(f"Trade blocked by TradingBrain: {brain_reason}")
                if self.on_order_event:
                    self.on_order_event({
                        "type": "ORDER_BLOCKED_BRAIN",
                        "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                        "action": signal.signal_type,
                        "details": brain_reason,
                        "time": time.time(),
                    })
                return None

            # Check circuit breaker
            can_trade = self.risk_manager.update_account_state(balance, equity)
            if not can_trade:
                logger.warning("Trade rejected: Circuit breaker is active due to max drawdown")
                if self.on_order_event:
                    self.on_order_event({
                        "type": "ORDER_BLOCKED_CIRCUIT_BREAKER",
                        "symbol": signal.mt5_symbol or self.settings.exchange.mt5_symbol,
                        "action": signal.signal_type,
                        "details": f"Max drawdown exceeded ({self.settings.risk.max_drawdown_pct}%). Trading paused.",
                        "time": time.time(),
                    })
                return None

            # Align signal price and resolve exact tradable MT5 broker symbol upfront
            raw_sensor_price = signal.price
            raw_mt5_sym = signal.mt5_symbol or self.settings.exchange.mt5_symbol
            target_symbol = self.bridge.resolve_symbol(raw_mt5_sym)
            signal.mt5_symbol = target_symbol
            if not self.bridge.use_mock:
                bid, ask = await self.bridge.get_symbol_price(target_symbol)
                if bid > 0 and ask > 0:
                    live_spread = ask - bid
                    is_gold = "XAU" in target_symbol.upper() or "GOLD" in target_symbol.upper()
                    max_spread = 0.65 if is_gold else (bid * 0.0015)
                    if live_spread > max_spread:
                        logger.warning(f"SPREAD GUARD BLOCKED {signal.signal_type} {target_symbol}: Live spread ${live_spread:.2f} > max ${max_spread:.2f}")
                        if self.on_order_event:
                            self.on_order_event({
                                "type": "ORDER_BLOCKED_SPREAD",
                                "symbol": target_symbol,
                                "action": signal.signal_type,
                                "details": f"Spread too wide (${live_spread:.2f} > ${max_spread:.2f})",
                                "time": time.time(),
                            })
                        return None

                    broker_price = ask if signal.signal_type.upper() == "BUY" else bid
                    offset = broker_price - signal.price if signal.price > 0 else 0.0
                    if signal.wall_price > 0 and offset != 0.0:
                        signal.wall_price += offset
                    if getattr(signal, "target_reach_price", 0.0) > 0 and offset != 0.0:
                        signal.target_reach_price += offset
                    if getattr(signal, "absorption_extreme_price", 0.0) > 0 and offset != 0.0:
                        signal.absorption_extreme_price += offset
                    signal.price = broker_price

            # Calculate risk parameters
            trade_params = self.risk_manager.calculate_trade_parameters(signal, balance)
            sl = trade_params["sl"]
            tp = trade_params["tp"]
            lot_size = trade_params["lot_size"]

            logger.info(
                f"DISPATCHING ORDER: {signal.signal_type} {lot_size} lots {target_symbol} | "
                f"SL: {sl:.2f} | TP: {tp:.2f} | Reason: {signal.reason}"
            )

            try:
                self._is_submitting_order = True
                result = await self.bridge.open_position(
                    symbol=target_symbol,
                    action=signal.signal_type,
                    volume=lot_size,
                    sl=sl,
                    tp=tp,
                    comment=f"SecretTrading {signal.signal_type}",
                    price=signal.price,
                )
            finally:
                self._is_submitting_order = False

            ticket = result.get("ticket")
            if ticket:
                raw_fill = float(result.get("price") or 0.0)
                fill_price = raw_fill if raw_fill > 0 else signal.price
                # Register in Risk Manager
                self.risk_manager.register_trade(
                    ticket=ticket,
                    symbol=target_symbol,
                    action=signal.signal_type,
                    entry_price=fill_price,
                    volume=lot_size,
                    atr=trade_params["atr"],
                    sl=sl,
                    tp=tp,
                    anchored_wall_price=trade_params.get("anchored_wall_price"),
                    anchored_wall_id=trade_params.get("anchored_wall_id"),
                    sensor_entry_price=raw_sensor_price,
                )
                self.brain.record_entry(
                    ticket=ticket,
                    symbol=target_symbol,
                    action=signal.signal_type,
                    entry_price=fill_price,
                    sl=sl,
                    tp=tp,
                    atr=trade_params["atr"],
                    model=getattr(signal, "model", "INSTITUTIONAL_CORE"),
                    confidence=getattr(signal, "confidence", 0.0),
                    move_scale=getattr(signal, "move_scale", 1.0),
                    reason=signal.reason,
                )

                event = {
                    "type": "ORDER_OPENED",
                    "ticket": ticket,
                    "symbol": target_symbol,
                    "action": signal.signal_type,
                    "volume": lot_size,
                    "price": fill_price,
                    "sl": sl,
                    "tp": tp,
                    "time": time.time(),
                }
                if self.on_order_event:
                    self.on_order_event(event)

                return result
            else:
                err_msg = result.get("error", "Rejected by broker")
                retcode = result.get("retcode", "")
                logger.error(f"Failed to open position: {result}")
                if self.on_order_event:
                    self.on_order_event({
                        "type": "ORDER_FAILED_BROKER",
                        "symbol": target_symbol,
                        "action": signal.signal_type,
                        "error": f"Broker error {retcode}: {err_msg}",
                        "volume": lot_size,
                        "time": time.time(),
                    })
                return None

    async def _try_reverse_opposing_positions(
        self,
        signal: TradeSignal,
        current_positions: List[Dict[str, Any]],
    ) -> bool:
        """
        Close opposing open positions when large counter-order flow moves price
        against the initial entry, allowing immediate re-entry in the market's direction.
        """
        cooldown = getattr(self.settings.risk, "flip_cooldown_seconds", 30.0)
        if (time.time() - self._last_flip_time) < cooldown:
            return False

        adverse_mult = getattr(self.settings.risk, "flip_adverse_atr_mult", 1.5)
        min_hold = getattr(self.settings.risk, "min_trade_hold_seconds", 45.0)
        atr = signal.atr if signal.atr and signal.atr > 0 else 1.0

        # Build unified candidate list from live MT5 positions or RiskManager fallback
        candidates: List[Dict[str, Any]] = []
        if current_positions:
            for p in current_positions:
                p_action = "BUY" if p.get("type", 0) == 0 else "SELL"
                t_obj = self.risk_manager.active_trades.get(p["ticket"])
                candidates.append({
                    "ticket": p["ticket"],
                    "action": p_action,
                    "entry_price": float(p.get("price_open", 0.0)),
                    "sensor_entry": t_obj.sensor_entry_price if t_obj else float(p.get("price_open", 0.0)),
                    "open_time": t_obj.open_time if t_obj else 0.0,
                    "profit": float(p.get("profit", 0.0)),
                })
        else:
            for ticket, trade in self.risk_manager.active_trades.items():
                candidates.append({
                    "ticket": ticket,
                    "action": trade.action,
                    "entry_price": float(trade.entry_price),
                    "sensor_entry": float(trade.sensor_entry_price or trade.entry_price),
                    "open_time": trade.open_time,
                    "profit": 0.0,
                })

        now = time.time()
        opposing_to_close: List[Dict[str, Any]] = []
        for c in candidates:
            if c["action"] == signal.signal_type:
                continue
            if c["open_time"] > 0 and (now - c["open_time"]) < min_hold:
                continue

            ref_entry = c["sensor_entry"] if c["sensor_entry"] > 0 else c["entry_price"]
            adverse_dist = (ref_entry - signal.price) if c["action"] == "BUY" else (signal.price - ref_entry)
            is_adverse = (
                adverse_dist >= (adverse_mult * atr)
                or (adverse_dist > 0 and signal.model == "COUNTER_FLOW_REVERSAL")
                or (c["profit"] < 0 and signal.confidence >= 0.70 and adverse_dist > 0)
            )
            if is_adverse:
                opposing_to_close.append(c)

        if not opposing_to_close:
            return False

        closed_any = False
        for c in opposing_to_close:
            ticket = c["ticket"]
            logger.warning(
                f"SMART REVERSAL: Closing adverse {c['action']} #{ticket} (Entry: {c['entry_price']:.2f}, "
                f"Now: {signal.price:.2f}) -> Flipping to {signal.signal_type} ({signal.reason})"
            )
            res = await self.bridge.close_position(ticket)
            retcode = res.get("retcode", -1)
            if retcode == 10009 or self.bridge.use_mock:
                self.risk_manager.remove_trade(ticket)
                self.brain.diagnose_closed_trade(
                    ticket=ticket,
                    exit_price=signal.price,
                    net_profit=float(res.get("profit", c.get("profit", 0.0))),
                    close_reason=f"REVERSAL: {signal.reason}",
                )
                closed_any = True
                if self.on_order_event:
                    self.on_order_event({
                        "type": "ORDER_CLOSED_REVERSAL",
                        "ticket": ticket,
                        "old_action": c["action"],
                        "new_action": signal.signal_type,
                        "price": signal.price,
                        "reason": signal.reason,
                        "time": time.time(),
                    })
            else:
                logger.error(f"Smart reversal close failed for #{ticket}: {res}")
                return False

        if closed_any:
            self._last_flip_time = time.time()
        return closed_any

    async def on_wall_pulled(self, wall: LiquidityWall) -> None:
        """Called when an institutional wall is pulled / cancelled."""
        tickets_to_close = self.risk_manager.check_wall_cancellation(wall)
        for ticket in tickets_to_close:
            logger.info(f"Executing emergency exit for ticket #{ticket} due to wall cancellation")
            res = await self.bridge.close_position(ticket)
            self.risk_manager.remove_trade(ticket)
            if self.on_order_event:
                self.on_order_event({
                    "type": "ORDER_CLOSED_WALL_PULLED",
                    "ticket": ticket,
                    "result": res,
                    "time": time.time(),
                })

    async def on_market_tick(self, current_price: float, symbol: Optional[str] = None) -> None:
        """
        Check active positions against live broker price for break-even,
        trailing stops, and profit-securing closes (strictly per-symbol).
        """
        if not self.risk_manager.has_open_positions:
            return

        if not self.bridge.use_mock:
            prices_by_symbol: Dict[str, float] = {}
            quote_cache: Dict[str, tuple] = {}
            for trade in list(self.risk_manager.active_trades.values()):
                if trade.symbol not in quote_cache:
                    quote_cache[trade.symbol] = await self.bridge.get_symbol_price(trade.symbol)
                bid, ask = quote_cache[trade.symbol]
                if bid > 0 and ask > 0:
                    prices_by_symbol[trade.symbol] = bid if trade.action == "BUY" else ask
            if not prices_by_symbol:
                return
            modifications = self.risk_manager.evaluate_price_tick(current_price, prices_by_symbol=prices_by_symbol)
        else:
            if current_price > 0 and self.bridge._mock_engine is not None:
                target_family = self.risk_manager._asset_family(symbol) if symbol else None
                updated_syms = set()
                for trade in list(self.risk_manager.active_trades.values()):
                    if target_family is not None and self.risk_manager._asset_family(trade.symbol) != target_family:
                        continue
                    if trade.symbol not in updated_syms:
                        self.bridge._mock_engine.update_market_price(trade.symbol, current_price, current_price)
                        updated_syms.add(trade.symbol)
            modifications = self.risk_manager.evaluate_price_tick(current_price, symbol=symbol)

        for mod in modifications:
            ticket = mod["ticket"]
            action = mod.get("action", "MODIFY")
            reason = mod["reason"]
            mod_eval_px = float(mod.get("eval_price", current_price) or current_price)

            if action == "CLOSE_PROFIT":
                logger.info(f"PROFIT SECURED #{ticket}: {reason} -> Closing trade!")
                res = await self.bridge.close_position(ticket)
                if res.get("retcode") == 10009 or self.bridge.use_mock:
                    removed_t = self.risk_manager.remove_trade(ticket)
                    self.record_trade_closed(removed_t.symbol if removed_t else (symbol or ""))
                    self.brain.diagnose_closed_trade(
                        ticket=ticket,
                        exit_price=mod_eval_px,
                        net_profit=float(res.get("profit", 0.0)),
                        close_reason=f"CLOSE_PROFIT: {reason}",
                    )
                    if self.on_order_event:
                        self.on_order_event({
                            "type": "ORDER_CLOSED_PROFIT",
                            "ticket": ticket,
                            "reason": reason,
                            "result": res,
                            "time": time.time(),
                        })
            else:
                new_sl = mod["new_sl"]
                new_tp = mod["new_tp"]
                logger.info(f"Modifying #{ticket}: {reason} -> New SL: {new_sl:.2f}")
                res = await self.bridge.modify_position(ticket=ticket, sl=new_sl, tp=new_tp)
                if not self.bridge.use_mock and res.get("retcode") not in (10009, 10025):
                    trade_obj = self.risk_manager.active_trades.get(ticket)
                    if trade_obj is not None and "prev_sl" in mod:
                        trade_obj.current_sl = float(mod["prev_sl"])
                        trade_obj.break_even_activated = bool(mod.get("prev_be", trade_obj.break_even_activated))
                        trade_obj.trailing_activated = bool(mod.get("prev_trail", trade_obj.trailing_activated))
                    logger.warning(f"Rollback SL/BE state for #{ticket} after broker modify failure: {res}")
                if self.on_order_event:
                    self.on_order_event({
                        "type": "ORDER_MODIFIED",
                        "ticket": ticket,
                        "new_sl": new_sl,
                        "new_tp": new_tp,
                        "reason": reason,
                        "result": res,
                        "time": time.time(),
                    })

    async def apply_tabula_defense(self, post_state: Any) -> Optional[Dict[str, Any]]:
        """
        Execute Time Tabula post-entry defensive actions:
        - LOCK_TIGHT_DEFENSE: tighten SL to BE / lock profit when warnings mount in green trade
        - SHIFT_SL_WAIT: tighten/shift SL closer when market looks unhealthy and hold calmly
        - EARLY_DEFENSIVE_EXIT: close trade early when entry thesis breaks across sustained checks
        """
        if not self.is_running or not self.bridge.is_connected:
            return None

        ticket = int(getattr(post_state, "ticket", 0) or 0)
        rec_action = str(getattr(post_state, "recommended_action", "") or "")
        if ticket <= 0 or rec_action not in ("LOCK_TIGHT_DEFENSE", "SHIFT_SL_WAIT", "EARLY_DEFENSIVE_EXIT"):
            return None

        now = time.time()
        async with self._lock:
            trade = self.risk_manager.active_trades.get(ticket)
            if trade is None:
                return None

            last_ts = self._last_tabula_defense_time.get(ticket, 0.0)
            if rec_action in ("LOCK_TIGHT_DEFENSE", "SHIFT_SL_WAIT") and (now - last_ts) < 3.0:
                return None

            if rec_action in ("LOCK_TIGHT_DEFENSE", "SHIFT_SL_WAIT"):
                if getattr(self.settings.risk, "no_sl_no_tp_mode", False):
                    return None
                suggested_sl = getattr(post_state, "suggested_sl", None)
                if suggested_sl is None or float(suggested_sl) <= 0:
                    return None
                new_sl = float(suggested_sl)
                tighter = (
                    (trade.action == "BUY" and (trade.current_sl <= 0 or new_sl > trade.current_sl + 1e-6))
                    or (trade.action == "SELL" and (trade.current_sl <= 0 or new_sl < trade.current_sl - 1e-6))
                )
                if not tighter:
                    return None
                prev_sl = trade.current_sl
                trade.current_sl = new_sl
                self._last_tabula_defense_time[ticket] = now
                tag = "DEFENSE LOCK" if rec_action == "LOCK_TIGHT_DEFENSE" else "SHIFT-SL & WAIT"
                logger.info(f"[TIME TABULA {tag} #{ticket}] {post_state.rationale}")
                res = await self.bridge.modify_position(ticket=ticket, sl=new_sl, tp=trade.current_tp)
                if not self.bridge.use_mock and res.get("retcode") not in (10009, 10025):
                    trade.current_sl = prev_sl
                    return res
                if self.on_order_event:
                    self.on_order_event({
                        "type": "ORDER_TABULA_DEFENSE_LOCK" if rec_action == "LOCK_TIGHT_DEFENSE" else "ORDER_TABULA_SL_SHIFT_WAIT",
                        "ticket": ticket,
                        "symbol": trade.symbol,
                        "new_sl": new_sl,
                        "new_tp": trade.current_tp,
                        "reason": post_state.rationale,
                        "time": now,
                    })
                return res

            elif rec_action == "EARLY_DEFENSIVE_EXIT":
                self._last_tabula_defense_time[ticket] = now
                logger.warning(f"[TIME TABULA EARLY EXIT #{ticket}] {trade.action} {trade.symbol}: {post_state.rationale}")
                res = await self.bridge.close_position(ticket)
                if res.get("retcode") == 10009 or self.bridge.use_mock:
                    self.risk_manager.remove_trade(ticket)
                    self.record_trade_closed(trade.symbol)
                    exit_px = float(getattr(post_state, "current_price", 0.0) or trade.entry_price)
                    self.brain.diagnose_closed_trade(
                        ticket=ticket,
                        exit_price=exit_px,
                        net_profit=float(res.get("profit", 0.0)),
                        close_reason=f"TABULA_EARLY_EXIT: {post_state.rationale}",
                    )
                    if self.on_order_event:
                        self.on_order_event({
                            "type": "ORDER_TABULA_DEFENSIVE_EXIT",
                            "ticket": ticket,
                            "symbol": trade.symbol,
                            "reason": post_state.rationale,
                            "result": res,
                            "time": now,
                        })
                return res
        return None

    async def _monitor_loop(self) -> None:
        """
        Background polling loop for account state and closed positions detection.
        """
        while self.is_running:
            try:
                # 1. Update account info & performance stats
                acc_info = await self.bridge.get_account_info()
                perf = await self.bridge.get_performance_stats()
                if isinstance(acc_info, dict) and isinstance(perf, dict):
                    acc_info.update(perf)
                self._last_account_info = acc_info

                # 2. Synchronize active positions under the execution lock so a stale
                #    background poll cannot overlap open_position/register_trade.
                closed_events = []
                async with self._lock:
                    pre_fetch_ts = time.time()
                    current_positions = await self.bridge.get_open_positions()
                    current_tickets = {p["ticket"] for p in current_positions}

                    # Detect if any managed trade was closed on MT5 side (e.g. SL or TP hit)
                    if not self._is_submitting_order:
                        for ticket in list(self.risk_manager.active_trades.keys()):
                            if ticket not in current_tickets:
                                trade_obj = self.risk_manager.active_trades.get(ticket)
                                if trade_obj and (trade_obj.open_time >= pre_fetch_ts or (time.time() - trade_obj.open_time) < 2.0):
                                    continue
                                removed = self.risk_manager.remove_trade(ticket)
                                logger.info(f"Position #{ticket} closed on broker/terminal side. Ready for next entry.")
                                if removed:
                                    self.record_trade_closed(removed.symbol)
                                    closed_events.append((ticket, removed))

                if isinstance(acc_info, dict):
                    acc_info["positions"] = current_positions
                if self.on_account_update:
                    self.on_account_update(acc_info)

                for ticket, removed in closed_events:
                    deals = await self.bridge.get_recent_deals(days=1)
                    matching = [d for d in deals if int(d.get("position_id", 0)) == ticket and int(d.get("entry", 0)) in (1, 2)]
                    net_p = sum(float(d.get("profit", 0.0)) + float(d.get("swap", 0.0)) + float(d.get("commission", 0.0)) for d in matching)
                    ex_p = float(matching[-1].get("price", 0.0)) if matching else 0.0
                    diag = self.brain.diagnose_closed_trade(
                        ticket=ticket,
                        exit_price=ex_p,
                        net_profit=net_p,
                        close_reason="EXTERNAL_SL_OR_TP",
                    )
                    logger.info(f"[BRAIN AUTOPSY #{ticket}] Cause: {diag.failure_cause} | Net: ${diag.net_profit:+.2f} | Hold: {diag.hold_seconds:.0f}s")
                    if self.on_order_event:
                        self.on_order_event({
                            "type": "ORDER_CLOSED_EXTERNAL",
                            "ticket": ticket,
                            "symbol": removed.symbol,
                            "time": time.time(),
                        })

                # 3. Ensure every open symbol (even secondary 11-Skill positions) gets BE/Trailing checks
                if not self.bridge.use_mock and self.risk_manager.has_open_positions:
                    await self.on_market_tick(0.0)

                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in execution monitor loop: {e}")
                await asyncio.sleep(3.0)
