"""
Binance WebSocket client for Level 2 Order Book depth, Aggregated Trades,
and Real-time Futures Liquidations (forceOrder).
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
    Connects to Binance WebSockets for real-time order book (L2), trades, and liquidation stream.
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
        on_liquidation: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_status_change: Optional[Callable[[str, str], None]] = None,
    ):
        self.symbol = symbol.upper()
        # Safety auto-guard: PAXGUSDT is only listed on Binance Spot (not USD-M Futures)
        if "PAXG" in self.symbol:
            is_futures = False
        self.is_futures = is_futures
        self.order_book = order_book or OrderBook(self.symbol)
        self.on_order_book_update = on_order_book_update
        self.on_trade = on_trade
        self.on_liquidation = on_liquidation
        self.on_status_change = on_status_change

        self.running = False
        self._depth_task: Optional[asyncio.Task] = None
        self._trades_task: Optional[asyncio.Task] = None
        self._liq_task: Optional[asyncio.Task] = None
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
            url = f"{base_url}/depth?symbol={self.symbol}&limit=500"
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
        self._depth_task = asyncio.create_task(self._run_depth_loop())
        self._trades_task = asyncio.create_task(self._run_trades_loop())
        if self.is_futures:
            self._liq_task = asyncio.create_task(self._run_liquidation_loop())

    async def stop(self) -> None:
        self.running = False
        for t in (self._depth_task, self._trades_task, self._liq_task):
            if t:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        self._depth_task = None
        self._trades_task = None
        self._liq_task = None
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
        self._notify_status("DISCONNECTED", "Binance WebSocket stopped")

    async def _run_depth_loop(self) -> None:
        ws_base = self.FUTURES_WS_BASE if self.is_futures else self.SPOT_WS_BASE
        stream_symbol = self.symbol.lower()
        ws_url = f"{ws_base}/{stream_symbol}@depth20@100ms"

        backoff = 1.0
        while self.running:
            try:
                self._notify_status("CONNECTING", f"Connecting to Binance {self.symbol} depth...")
                await self.fetch_snapshot()

                async with websockets.connect(
                    ws_url,
                    open_timeout=8,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                    max_size=10 * 1024 * 1024,
                ) as ws:
                    self._notify_status("CONNECTED", f"Binance streaming depth {self.symbol}")
                    logger.info(f"Connected to Binance Depth WS: {ws_url}")
                    backoff = 1.0

                    while self.running:
                        msg_str = await asyncio.wait_for(ws.recv(), timeout=15.0)
                        try:
                            data = json.loads(msg_str)
                            self._handle_depth_message(data)
                        except Exception as e:
                            logger.debug(f"Error handling depth message: {e}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                if self.running:
                    self._notify_status("RECONNECTING", f"Binance depth WS error: {e}")
                    logger.warning(f"Binance depth WS exception: {e}. Reconnecting in {backoff:.1f}s...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 30.0)

    async def _run_trades_loop(self) -> None:
        ws_base = self.FUTURES_WS_BASE if self.is_futures else self.SPOT_WS_BASE
        stream_symbol = self.symbol.lower()
        trade_stream = "trade" if self.is_futures else "aggTrade"
        ws_url = f"{ws_base}/{stream_symbol}@{trade_stream}"

        backoff = 1.0
        while self.running:
            try:
                async with websockets.connect(
                    ws_url,
                    open_timeout=8,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                    max_size=10 * 1024 * 1024,
                ) as ws:
                    logger.info(f"Connected to Binance Trades WS: {ws_url}")
                    backoff = 1.0

                    while self.running:
                        msg_str = await asyncio.wait_for(ws.recv(), timeout=15.0)
                        try:
                            data = json.loads(msg_str)
                            self._handle_trade_message(data)
                        except Exception as e:
                            logger.debug(f"Error handling trade message: {e}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                if self.running:
                    logger.warning(f"Binance trades WS exception: {e}. Reconnecting in {backoff:.1f}s...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 30.0)

    async def _run_liquidation_loop(self) -> None:
        """Stream real-time liquidation events from Binance Futures (!forceOrder@arr)."""
        ws_url = f"{self.FUTURES_WS_BASE}/!forceOrder@arr"

        backoff = 2.0
        while self.running:
            try:
                async with websockets.connect(
                    ws_url,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                    max_size=10 * 1024 * 1024,
                ) as ws:
                    logger.info(f"Connected to Binance Global Liquidation Stream: {ws_url}")
                    backoff = 2.0

                    async for msg_str in ws:
                        if not self.running:
                            break
                        try:
                            data = json.loads(msg_str)
                            self._handle_liquidation_message(data)
                        except Exception as e:
                            logger.debug(f"Error parsing liquidation message: {e}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                if self.running:
                    logger.debug(f"Binance liquidation WS note: {e}. Reconnecting in {backoff:.1f}s...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 30.0)

    def _handle_liquidation_message(self, data: Dict[str, Any]) -> None:
        if isinstance(data, list):
            for item in data:
                self._handle_liquidation_message(item)
            return

        order = data.get("o", {})
        if not order:
            return

        sym = order.get("s", self.symbol).upper()
        # Accept our target symbol liquidations, or major crypto market liquidations (BTC, ETH, SOL)
        is_direct = (sym == self.symbol)
        side = order.get("S", "SELL")
        price = float(order.get("p", order.get("ap", 0.0)))
        qty = float(order.get("q", 0.0))
        ts = float(order.get("T", time.time() * 1000)) / 1000.0

        if price > 0 and qty > 0 and self.on_liquidation:
            self.on_liquidation({
                "symbol": sym,
                "target_symbol": self.symbol,
                "is_direct_match": is_direct,
                "side": side,
                "price": price,
                "volume": qty,
                "notional_usd": round(price * qty, 2),
                "timestamp": ts,
            })

    def _handle_depth_message(self, data: Dict[str, Any]) -> None:
        payload = data.get("data", data)
        bids = [(float(b[0]), float(b[1])) for b in payload.get("bids", payload.get("b", []))]
        asks = [(float(a[0]), float(a[1])) for a in payload.get("asks", payload.get("a", []))]
        update_id = payload.get("u", payload.get("lastUpdateId", 0))

        if bids or asks:
            # depth20 stream always sends full snapshots of top 20 levels every 100ms
            self.order_book.set_snapshot(bids, asks, update_id=update_id)

            if self.on_order_book_update:
                self.on_order_book_update(self.order_book)

    def _handle_trade_message(self, data: Dict[str, Any]) -> None:
        payload = data.get("data", data)
        price = float(payload.get("p", 0.0))
        quantity = float(payload.get("q", 0.0))
        is_buyer_maker = payload.get("m", False)
        timestamp = payload.get("T", time.time() * 1000) / 1000.0

        if price <= 0:
            return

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
            "is_buyer_maker": bool(is_buyer_maker),
            "timestamp": timestamp,
            "is_whale": False,
        }

        if self.on_trade:
            self.on_trade(trade_record)

    def _handle_message(self, data: Dict[str, Any]) -> None:
        """Universal dispatcher for mock feeds and tests."""
        event_type = data.get("e", "")
        if event_type == "depthUpdate" or "bids" in data or "b" in data:
            self._handle_depth_message(data)
        elif event_type in ("trade", "aggTrade") or "p" in data:
            self._handle_trade_message(data)
        elif event_type == "forceOrder" or "o" in data:
            self._handle_liquidation_message(data)
