"""
Core Trading Engine orchestrating Data Feeds, Whale Analysis,
Institutional Order Flow / Liquidation Mapping, Risk Management, and Execution.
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
from algorithms.gold_strategy import GoldOrderFlowStrategy
from algorithms.liquidity_walls import LiquidityWall
from algorithms.order_flow_mapper import OrderFlowMapper
from risk.risk_manager import RiskManager
from execution.execution_manager import ExecutionManager

logger = logging.getLogger("SecretTrading.CoreEngine")


class CoreTradingEngine:
    """
    Main engine unifying data streaming, quantitative analytics, risk safeguards,
    institutional order flow / liquidation mapping, and broker execution into an asyncio event loop.
    Communicates with GUI thread via a thread-safe Queue.
    """

    def __init__(self, settings: AppSettings, ui_event_queue: Optional[Queue] = None):
        self.settings = settings
        self.ui_event_queue = ui_event_queue or Queue()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.is_running = False

        # Instantiate modules
        self.risk_manager = RiskManager(settings=self.settings)
        self.order_flow_mapper = OrderFlowMapper()

        # Strategy selection: Gold Strategy vs Whale Strategy
        self.strategy = self._create_strategy()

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
            on_liquidation=self._on_liquidation,
            on_status_change=self._on_feed_status,
        )

        # Performance and telemetry
        self.last_price: float = 0.0
        self.tick_count: int = 0
        self.last_book_update_time: float = 0.0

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

            # O(1) Ultra-fast incremental bar update for ChartTab
            cur_c = self.strategy.atr_calc.current_candle
            if cur_c is not None:
                self.push_ui_event("CANDLE_TICK", {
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
