"""
Core Trading Engine orchestrating Data Feeds, Whale Analysis,
Risk Management, and Execution.
"""

from __future__ import annotations
import asyncio
import logging
import time
from typing import Dict, List, Optional, Any, Callable
from queue import Queue

from config.settings import AppSettings
from data.order_book import OrderBook
from data.feed_manager import FeedManager
from algorithms.whale_strategy import WhaleOrderFlowStrategy, TradeSignal
from algorithms.liquidity_walls import LiquidityWall
from risk.risk_manager import RiskManager
from execution.execution_manager import ExecutionManager

logger = logging.getLogger("VetegaBot.CoreEngine")


class CoreTradingEngine:
    """
    Main engine unifying data streaming, quantitative analytics, risk safeguards,
    and broker execution into an asyncio event loop.
    Communicates with GUI thread via a thread-safe Queue.
    """

    def __init__(self, settings: AppSettings, ui_event_queue: Optional[Queue] = None):
        self.settings = settings
        self.ui_event_queue = ui_event_queue or Queue()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.is_running = False

        # Instantiate modules
        self.risk_manager = RiskManager(settings=self.settings)

        self.strategy = WhaleOrderFlowStrategy(
            settings=self.settings,
            on_signal=self._on_strategy_signal,
            on_wall_pulled=self._on_wall_pulled,
        )

        self.execution = ExecutionManager(
            settings=self.settings,
            risk_manager=self.risk_manager,
            on_order_event=self._on_order_event,
            on_account_update=self._on_account_update,
        )

        self.feed = FeedManager(
            settings=self.settings,
            on_order_book_update=self._on_order_book_update,
            on_trade=self._on_trade,
            on_status_change=self._on_feed_status,
        )

        # Performance and telemetry
        self.last_price: float = 0.0
        self.tick_count: int = 0
        self.last_book_update_time: float = 0.0

    def push_ui_event(self, event_type: str, data: Any) -> None:
        """Post an event to the GUI queue."""
        if self.ui_event_queue is not None:
            self.ui_event_queue.put({"type": event_type, "data": data, "time": time.time()})

    def _on_feed_status(self, status: str, detail: str) -> None:
        self.push_ui_event("FEED_STATUS", {"status": status, "detail": detail})

    def _on_order_book_update(self, book: OrderBook) -> None:
        self.last_book_update_time = time.time()
        # Evaluate order book in Whale Strategy
        signal = self.strategy.on_order_book_update(book)

        # Send telemetry to UI (throttled inside UI or with summary)
        mid = book.mid_price
        if mid > 0:
            self.last_price = mid

        imbalance = self.strategy.latest_imbalance
        bid_walls = [w.to_dict() for w in self.strategy.active_bid_walls[:5]]
        ask_walls = [w.to_dict() for w in self.strategy.active_ask_walls[:5]]

        self.push_ui_event("MARKET_DATA", {
            "symbol": book.symbol,
            "mid_price": mid,
            "best_bid": book.best_bid,
            "best_ask": book.best_ask,
            "spread": book.spread,
            "imbalance": imbalance,
            "bid_walls": bid_walls,
            "ask_walls": ask_walls,
            "atr": self.strategy.atr_calc.get_atr(mid),
        })

    def _on_trade(self, trade_data: Dict[str, Any]) -> None:
        self.tick_count += 1
        price = float(trade_data.get("price", 0.0))
        if price > 0:
            self.last_price = price
            # Inform strategy
            self.strategy.on_trade(trade_data)

            # Inform execution manager for trailing / BE updates
            if self.loop and self.is_running:
                asyncio.run_coroutine_threadsafe(
                    self.execution.on_market_tick(price), self.loop
                )

        self.push_ui_event("TRADE_TICK", trade_data)

    def _on_strategy_signal(self, signal: TradeSignal) -> None:
        logger.info(f"STRATEGY SIGNAL: {signal.signal_type} @ {signal.price:.2f}")
        self.push_ui_event("SIGNAL_GENERATED", signal.to_dict())

        # Forward to execution engine
        if self.loop and self.is_running:
            asyncio.run_coroutine_threadsafe(
                self.execution.process_signal(signal), self.loop
            )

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

        # 2. Seed ATR from historical klines if possible
        logger.info("Seeding ATR calculator with historical candles...")
        await self.strategy.atr_calc.initialize_from_binance()

        # 3. Start data feed
        await self.feed.start()
        logger.info("Core Trading Engine is fully operational.")

    async def stop(self) -> None:
        """Stop data feeds and execution bridge."""
        if not self.is_running:
            return
        self.is_running = False
        logger.info("Stopping Core Trading Engine...")
        await self.feed.stop()
        await self.execution.stop()
        logger.info("Core Trading Engine stopped.")
