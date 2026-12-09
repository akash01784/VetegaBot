"""
Bybit V5 WebSocket client for Level 2 Order Book depth and Public Trades.
Supports Bybit Linear (USDT Perpetual) and Spot with auto-reconnect and heartbeat.
"""

from __future__ import annotations
import asyncio
import json
import logging
import time
from typing import Callable, Optional, Dict, Any, List
import websockets
from data.order_book import OrderBook

logger = logging.getLogger("VetegaBot.BybitWS")


class BybitWebSocketFeed:
    """
    Connects to Bybit V5 Public WebSockets for orderbook.50 and publicTrade.
    """

    LINEAR_WS_URL = "wss://stream.bybit.com/v5/public/linear"
    SPOT_WS_URL = "wss://stream.bybit.com/v5/public/spot"

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        is_linear: bool = True,
        order_book: Optional[OrderBook] = None,
        on_order_book_update: Optional[Callable[[OrderBook], None]] = None,
        on_trade: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_status_change: Optional[Callable[[str, str], None]] = None,
    ):
        self.symbol = symbol.upper()
        self.is_linear = is_linear
        self.order_book = order_book or OrderBook(self.symbol)
        self.on_order_book_update = on_order_book_update
        self.on_trade = on_trade
        self.on_status_change = on_status_change

        self.running = False
        self._task: Optional[asyncio.Task] = None
        self._ping_task: Optional[asyncio.Task] = None
        self.last_trade_price: float = 0.0

    def _notify_status(self, status: str, detail: str) -> None:
        if self.on_status_change:
            try:
                self.on_status_change(status, detail)
            except Exception as e:
                logger.error(f"Error in on_status_change: {e}")

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self.running = False
        if self._ping_task:
            self._ping_task.cancel()
            self._ping_task = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._notify_status("DISCONNECTED", "Bybit WebSocket stopped")

    async def _ping_worker(self, ws: websockets.WebSocketClientProtocol) -> None:
        while self.running:
            try:
                await asyncio.sleep(20)
                if ws.open:
                    await ws.send(json.dumps({"op": "ping"}))
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Bybit ping error: {e}")
                break

    async def _run_loop(self) -> None:
        ws_url = self.LINEAR_WS_URL if self.is_linear else self.SPOT_WS_URL
        backoff = 1.0

        depth_topic = f"orderbook.50.{self.symbol}"
        trade_topic = f"publicTrade.{self.symbol}"

        subscribe_payload = {
            "op": "subscribe",
            "args": [depth_topic, trade_topic],
        }

        while self.running:
            try:
                self._notify_status("CONNECTING", f"Connecting to Bybit {self.symbol}...")
                async with websockets.connect(
                    ws_url,
                    open_timeout=8,
                    ping_interval=None,  # Bybit handles application-level JSON ping
                    close_timeout=5,
                    max_size=10 * 1024 * 1024,
                ) as ws:
                    self._notify_status("CONNECTED", f"Bybit streaming {self.symbol}")
                    logger.info(f"Connected to Bybit WebSocket: {ws_url}")
                    await ws.send(json.dumps(subscribe_payload))

                    # Start periodic ping
                    self._ping_task = asyncio.create_task(self._ping_worker(ws))
                    backoff = 1.0

                    while self.running:
                        msg_str = await asyncio.wait_for(ws.recv(), timeout=15.0)
                        data = json.loads(msg_str)
                        self._handle_message(data)

            except asyncio.CancelledError:
                break
            except Exception as e:
                if self.running:
                    self._notify_status("RECONNECTING", f"Bybit WS error: {e}")
                    logger.warning(f"Bybit WS loop exception: {e}. Reconnecting in {backoff:.1f}s...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 30.0)
            finally:
                if self._ping_task:
                    self._ping_task.cancel()
                    self._ping_task = None

    def _handle_message(self, data: Dict[str, Any]) -> None:
        topic = data.get("topic", "")
        msg_type = data.get("type", "")

        # 1. Orderbook updates
        if topic.startswith("orderbook"):
            book_data = data.get("data", {})
            raw_bids = book_data.get("b", [])
            raw_asks = book_data.get("a", [])
            update_id = book_data.get("u", book_data.get("seq", 0))

            bids = [(float(b[0]), float(b[1])) for b in raw_bids]
            asks = [(float(a[0]), float(a[1])) for a in raw_asks]

            if msg_type == "snapshot":
                self.order_book.set_snapshot(bids, asks, update_id=update_id)
            elif msg_type == "delta":
                self.order_book.apply_deltas(bids, asks, update_id=update_id)

            if self.on_order_book_update:
                self.on_order_book_update(self.order_book)

        # 2. Public Trade updates
        elif topic.startswith("publicTrade"):
            trades = data.get("data", [])
            for t in trades:
                price = float(t.get("p", 0.0))
                volume = float(t.get("v", 0.0))
                side = str(t.get("S", "Buy")).upper()
                timestamp = float(t.get("T", time.time() * 1000)) / 1000.0
                notional = price * volume
                self.last_trade_price = price

                trade_record = {
                    "symbol": self.symbol,
                    "exchange": "bybit",
                    "price": price,
                    "volume": volume,
                    "notional": notional,
                    "side": side,
                    "is_buyer_maker": (side == "SELL"),
                    "timestamp": timestamp,
                    "is_whale": False,
                }

                if self.on_trade:
                    self.on_trade(trade_record)
