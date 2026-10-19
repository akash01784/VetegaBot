"""
Unified Data Feed Manager for switching between Binance and Bybit feeds,
mapping crypto symbols to MT5 execution symbols, and routing events.
"""

from __future__ import annotations
import asyncio
import logging
from typing import Callable, Optional, Dict, Any
from data.order_book import OrderBook
from data.websocket_binance import BinanceWebSocketFeed
from data.websocket_bybit import BybitWebSocketFeed
from config.settings import AppSettings

logger = logging.getLogger("VetegaBot.FeedManager")


class FeedManager:
    """
    Manages active WebSocket connection, maintains order book, and dispatches callbacks.
    """

    def __init__(
        self,
        settings: AppSettings,
        on_order_book_update: Optional[Callable[[OrderBook], None]] = None,
        on_trade: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_liquidation: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_status_change: Optional[Callable[[str, str], None]] = None,
    ):
        self.settings = settings
        self.order_book = OrderBook(symbol=settings.exchange.crypto_symbol)
        self.on_order_book_update = on_order_book_update
        self.on_trade = on_trade
        self.on_liquidation = on_liquidation
        self.on_status_change = on_status_change

        self._active_feed: Optional[BinanceWebSocketFeed | BybitWebSocketFeed] = None
        self.running = False

    @property
    def crypto_symbol(self) -> str:
        return self.settings.exchange.crypto_symbol

    @property
    def mt5_symbol(self) -> str:
        return self.settings.exchange.mt5_symbol

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.order_book.symbol = self.crypto_symbol
        self.order_book.clear()

        exchange_name = self.settings.exchange.exchange.lower()
        logger.info(f"Starting {exchange_name} feed for {self.crypto_symbol} (Mapped to MT5 {self.mt5_symbol})")

        if exchange_name == "bybit":
            self._active_feed = BybitWebSocketFeed(
                symbol=self.crypto_symbol,
                is_linear=(self.settings.exchange.market_type == "linear"),
                order_book=self.order_book,
                on_order_book_update=self.on_order_book_update,
                on_trade=self.on_trade,
                on_status_change=self.on_status_change,
            )
        else:
            # Default Binance
            self._active_feed = BinanceWebSocketFeed(
                symbol=self.crypto_symbol,
                is_futures=(self.settings.exchange.market_type == "linear"),
                order_book=self.order_book,
                on_order_book_update=self.on_order_book_update,
                on_trade=self.on_trade,
                on_liquidation=self.on_liquidation,
                on_status_change=self.on_status_change,
            )

        await self._active_feed.start()

    async def stop(self) -> None:
        self.running = False
        if self._active_feed:
            await self._active_feed.stop()
            self._active_feed = None
        if self.on_status_change:
            self.on_status_change("DISCONNECTED", "Feed manager stopped")

    async def restart(self, new_settings: Optional[AppSettings] = None) -> None:
        if new_settings:
            self.settings = new_settings
        await self.stop()
        await self.start()
