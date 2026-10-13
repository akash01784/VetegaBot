"""
Binance WebSocket client for Level 2 Order Book depth and Aggregated Trades.
Supports Binance Futures (USDT-M) and Spot with auto-reconnect and snapshot synchronization.
"""

from __future__ import annotations
import asyncio
import json
import logging
import time
from typing import Callable, Optional, Dict, Any, List
import aiohttp
import websockets
from data.order_book import OrderBook

logger = logging.getLogger("VetegaBot.BinanceWS")


class BinanceWebSocketFeed:
    """
    Connects to Binance WebSockets for real-time order book (L2) and trades.
    """

    FUTURES_WS_BASE = "wss://fstream.binance.com/ws"
    SPOT_WS_BASE = "wss://stream.binance.com:9443/ws"
    FUTURES_REST_BASE = "https://fapi.binance.com/fapi/v1"
    SPOT_REST_BASE = "https://api.binance.com/api/v3"

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        is_futures: bool = True,
        order_book: Optional[OrderBook] = None,
        on_order_book_update: Optional[Callable[[OrderBook], None]] = None,
        on_trade: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_status_change: Optional[Callable[[str, str], None]] = None,
    ):
        self.symbol = symbol.upper()
        self.is_futures = is_futures
        self.order_book = order_book or OrderBook(self.symbol)
        self.on_order_book_update = on_order_book_update
        self.on_trade = on_trade
        self.on_status_change = on_status_change

        self.running = False
        self._task: Optional[asyncio.Task] = None
        self._session: Optional[aiohttp.ClientSession] = None
        self.last_trade_price: float = 0.0

    def _notify_status(self, status: str, detail: str) -> None:
        if self.on_status_change:
            try:
                self.on_status_change(status, detail)
            except Exception as e:
                logger.error(f"Error in on_status_change: {e}")

    async def fetch_snapshot(self) -> bool:
        """Fetch REST snapshot of depth to initialize order book."""
        try:
            base_url = self.FUTURES_REST_BASE if self.is_futures else self.SPOT_REST_BASE
            url = f"{base_url}/depth?symbol={self.symbol}&limit=100"
            if not self._session or self._session.closed:
                self._session = aiohttp.ClientSession()

            async with self._session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    bids = [(float(b[0]), float(b[1])) for b in data.get("bids", [])]
                    asks = [(float(a[0]), float(a[1])) for a in data.get("asks", [])]
                    last_update_id = data.get("lastUpdateId", 0)
                    self.order_book.set_snapshot(bids, asks, update_id=last_update_id)
                    logger.info(f"Binance {self.symbol} order book snapshot loaded: {len(bids)} bids, {len(asks)} asks")
                    if self.on_order_book_update:
                        self.on_order_book_update(self.order_book)
                    return True
                else:
                    logger.warning(f"Failed to fetch Binance depth snapshot: HTTP {resp.status}")
        except Exception as e:
            logger.error(f"Exception fetching Binance depth snapshot: {e}")
        return False

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self.running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
        self._notify_status("DISCONNECTED", "Binance WebSocket stopped")

    async def _run_loop(self) -> None:
        ws_base = self.FUTURES_WS_BASE if self.is_futures else self.SPOT_WS_BASE
        # Stream combined: depth20@100ms and aggTrade
        stream_symbol = self.symbol.lower()
        ws_url = f"{ws_base}/{stream_symbol}@depth20@100ms/{stream_symbol}@aggTrade"

        backoff = 1.0
        while self.running:
            try:
                self._notify_status("CONNECTING", f"Connecting to Binance {self.symbol}...")
                await self.fetch_snapshot()

                async with websockets.connect(
                    ws_url,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                    max_size=10 * 1024 * 1024,
                ) as ws:
                    self._notify_status("CONNECTED", f"Binance streaming {self.symbol}")
                    logger.info(f"Connected to Binance WebSocket: {ws_url}")
                    backoff = 1.0

                    while self.running:
                        try:
                            msg_str = await asyncio.wait_for(ws.recv(), timeout=25.0)
                            data = json.loads(msg_str)
                            self._handle_message(data)
                        except asyncio.TimeoutError:
                            # Send manual ping if needed
                            try:
                                pong_waiter = await ws.ping()
                                await asyncio.wait_for(pong_waiter, timeout=5.0)
                            except Exception:
                                logger.warning("Binance ping timed out, reconnecting...")
                                break
            except asyncio.CancelledError:
                break
            except Exception as e:
                if self.running:
                    self._notify_status("RECONNECTING", f"Binance WS error: {e}")
                    logger.warning(f"Binance WS loop exception: {e}. Reconnecting in {backoff:.1f}s...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 30.0)

    def _handle_message(self, data: Dict[str, Any]) -> None:
        stream = data.get("stream", "")
        payload = data.get("data", data)
        event_type = payload.get("e", "")

        # 1. Depth updates (depth20 or depthUpdate)
        if "depth" in stream or event_type in ("depthUpdate", "partialBookDepth") or ("bids" in payload and "asks" in payload):
            bids = [(float(b[0]), float(b[1])) for b in payload.get("bids", payload.get("b", []))]
            asks = [(float(a[0]), float(a[1])) for a in payload.get("asks", payload.get("a", []))]
            update_id = payload.get("u", payload.get("lastUpdateId", 0))

            if bids or asks:
                if "depth20" in stream or len(bids) >= 20:
                    # Partial depth snapshot update
                    self.order_book.set_snapshot(bids, asks, update_id=update_id)
                else:
                    self.order_book.apply_deltas(bids, asks, update_id=update_id)

                if self.on_order_book_update:
                    self.on_order_book_update(self.order_book)

        # 2. Aggregated Trade updates (aggTrade)
        elif event_type == "aggTrade" or "aggTrade" in stream or "p" in payload and "q" in payload:
            price = float(payload.get("p", 0.0))
            quantity = float(payload.get("q", 0.0))
            is_buyer_maker = payload.get("m", False)
            timestamp = payload.get("T", time.time() * 1000) / 1000.0

            # In Binance: if buyer is maker, the taker/market order was SELL; if buyer is NOT maker, taker was BUY
            side = "SELL" if is_buyer_maker else "BUY"
            notional = price * quantity
            self.last_trade_price = price

            trade_record = {
                "symbol": self.symbol,
                "exchange": "binance",
                "price": price,
                "volume": quantity,
                "notional": notional,
                "side": side,
                "timestamp": timestamp,
                "is_whale": False,  # Evaluated by detector
            }

            if self.on_trade:
                self.on_trade(trade_record)
