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
    ):
        self.settings = settings
        self.risk_manager = risk_manager
        self.on_order_event = on_order_event
        self.on_account_update = on_account_update

        self.bridge = MT5ExecutionBridge(settings.mt5)
        self.is_running = False
        self._monitor_task: Optional[asyncio.Task] = None
        self._last_account_info: Dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._is_submitting_order = False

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
            logger.warning("Ignoring signal: Execution Manager not connected")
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

            if num_positions >= max_allowed:
                logger.warning(
                    f"DOUBLE ENTRY BLOCKED: Existing position active ({len(current_positions)} on MT5, "
                    f"{len(self.risk_manager.active_trades)} in RiskManager). "
                    f"Rejecting new {signal.signal_type} entry until current position is fully closed."
                )
                return None

            # Fetch latest account info
            acc = await self.bridge.get_account_info()
            balance = float(acc.get("balance", 10000.0))
            equity = float(acc.get("equity", balance))

            # Check circuit breaker
            can_trade = self.risk_manager.update_account_state(balance, equity)
            if not can_trade:
                logger.warning("Trade rejected: Circuit breaker is active due to max drawdown")
                return None

            # Calculate risk parameters
            trade_params = self.risk_manager.calculate_trade_parameters(signal, balance)
            sl = trade_params["sl"]
            tp = trade_params["tp"]
            lot_size = trade_params["lot_size"]
            target_symbol = signal.mt5_symbol or self.settings.exchange.mt5_symbol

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
                )
            finally:
                self._is_submitting_order = False

            ticket = result.get("ticket")
            if ticket:
                fill_price = result.get("price", signal.price)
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
                logger.error(f"Failed to open position: {result}")
                return None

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

    async def on_market_tick(self, current_price: float) -> None:
        """
        Check active positions against current price for break-even and trailing stops.
        """
        modifications = self.risk_manager.evaluate_price_tick(current_price)
        for mod in modifications:
            ticket = mod["ticket"]
            new_sl = mod["new_sl"]
            new_tp = mod["new_tp"]
            reason = mod["reason"]

            logger.info(f"Modifying #{ticket}: {reason} -> New SL: {new_sl:.2f}")
            res = await self.bridge.modify_position(ticket=ticket, sl=new_sl, tp=new_tp)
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

    async def _monitor_loop(self) -> None:
        """
        Background polling loop for account state and closed positions detection.
        """
        while self.is_running:
            try:
                # 1. Update account info
                acc_info = await self.bridge.get_account_info()
                self._last_account_info = acc_info
                if self.on_account_update:
                    self.on_account_update(acc_info)

                # 2. Synchronize active positions
                current_positions = await self.bridge.get_open_positions()
                current_tickets = {p["ticket"] for p in current_positions}

                # Detect if any managed trade was closed on MT5 side (e.g. SL or TP hit)
                for ticket in list(self.risk_manager.active_trades.keys()):
                    if ticket not in current_tickets:
                        removed = self.risk_manager.remove_trade(ticket)
                        logger.info(f"Position #{ticket} closed on broker/terminal side. Ready for next entry.")
                        if self.on_order_event and removed:
                            self.on_order_event({
                                "type": "ORDER_CLOSED_EXTERNAL",
                                "ticket": ticket,
                                "symbol": removed.symbol,
                                "time": time.time(),
                            })

                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in execution monitor loop: {e}")
                await asyncio.sleep(3.0)
