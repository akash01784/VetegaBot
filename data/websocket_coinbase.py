"""
Coinbase Advanced Trade WebSocket client for Level 2 Order Book depth and Market Trades.
Supports BTC-USD and PAXG-USD (Gold) with automatic symbol mapping and auto-reconnect.
"""

from __future__ import annotations
import asyncio
import json
import logging
import time
import urllib.request
from typing import Callable, Optional, Dict, Any, List, Tuple
import websockets

from data.order_book import OrderBook

logger = logging.getLogger("VetegaBot.CoinbaseWS")


def map_to_coinbase_product(symbol: str) -> str:
    """Map internal/Binance/MT5 symbol names to Coinbase product IDs."""
    s = symbol.upper().replace("/", "").replace("_", "").replace("-", "")
    if "PAXG" in s or "XAU" in s or "GOLD" in s:
        return "PAXG-USD"
    if "BTC" in s:
        return "BTC-USD"
    if "ETH" in s:
        return "ETH-USD"
    if s.endswith("USDT"):
        return f"{s[:-4]}-USD"
    if s.endswith("USD"):
        return f"{s[:-3]}-USD"
    return "BTC-USD"


class CoinbaseWebSocketFeed:
    """
    Connects to Coinbase Advanced Trade public WebSocket (level2 + market_trades).
    """

    WS_URL = "wss://advanced-trade-ws.coinbase.com"

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        order_book: Optional[OrderBook] = None,
        on_order_book_update: Optional[Callable[[OrderBook], None]] = None,
        on_trade: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_status_change: Optional[Callable[[str, str], None]] = None,
    ):
        self.raw_symbol = symbol.upper()
        self.product_id = map_to_coinbase_product(symbol)
        self.order_book = order_book or OrderBook(self.raw_symbol)
        self.on_order_book_update = on_order_book_update
        self.on_trade = on_trade
        self.on_status_change = on_status_change

        self.running = False
        self._task: Optional[asyncio.Task] = None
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
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._notify_status("DISCONNECTED", "Coinbase WebSocket stopped")

    def process_message(self, data: Dict[str, Any]) -> None:
        """Parse and apply Coinbase l2_data or market_trades message."""
        channel = data.get("channel")
        events = data.get("events", [])
        if not events:
            return

        if channel == "l2_data":
            for ev in events:
                ev_type = ev.get("type")
                updates = ev.get("updates", [])
                if not updates:
                    continue

                bids: List[Tuple[float, float]] = []
                asks: List[Tuple[float, float]] = []
                for u in updates:
                    side = str(u.get("side", "")).lower()
                    try:
                        price = float(u.get("price_level", 0.0))
                        qty = float(u.get("new_quantity", 0.0))
                    except (TypeError, ValueError):
                        continue
                    if price <= 0:
                        continue
                    if side == "bid":
                        bids.append((price, qty))
                    elif side in ("offer", "ask"):
                        asks.append((price, qty))

                if ev_type == "snapshot":
                    self.order_book.set_snapshot(bids=bids, asks=asks)
                else:
                    self.order_book.apply_deltas(bids=bids, asks=asks)

                if self.on_order_book_update and self.order_book.mid_price > 0:
                    self.on_order_book_update(self.order_book)

        elif channel == "market_trades":
            for ev in events:
                for t in ev.get("trades", []):
                    try:
                        price = float(t.get("price", 0.0))
                        vol = float(t.get("size", 0.0))
                    except (TypeError, ValueError):
                        continue
                    if price <= 0 or vol <= 0:
                        continue
                    self.last_trade_price = price
                    side_str = str(t.get("side", "BUY")).upper()
                    # In Coinbase market_trades, side == "SELL" means seller-initiated (buyer was maker)
                    is_buyer_maker = side_str == "SELL"
                    if self.on_trade:
                        self.on_trade({
                            "symbol": self.raw_symbol,
                            "exchange": "coinbase",
                            "price": price,
                            "volume": vol,
                            "side": "SELL" if is_buyer_maker else "BUY",
                            "is_buyer_maker": is_buyer_maker,
                            "timestamp": time.time(),
                            "source": "coinbase",
                        })

    async def _seed_rest_snapshot(self) -> None:
        """Fetch immediate top-50 L2 snapshot from Coinbase Exchange REST API."""
        url = f"https://api.exchange.coinbase.com/products/{self.product_id}/book?level=2"
        def _fetch():
            req = urllib.request.Request(url, headers={"User-Agent": "VetegaBot/1.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                return json.loads(resp.read().decode("utf-8"))
        try:
            data = await asyncio.to_thread(_fetch)
            bids = [(float(p), float(s)) for p, s, _ in data.get("bids", [])[:50]]
            asks = [(float(p), float(s)) for p, s, _ in data.get("asks", [])[:50]]
            if bids and asks:
                self.order_book.set_snapshot(bids=bids, asks=asks)
                if self.on_order_book_update and self.order_book.mid_price > 0:
                    self.on_order_book_update(self.order_book)
                logger.info(f"Seeded Coinbase REST L2 snapshot for {self.product_id} (Mid: {self.order_book.mid_price:.2f})")
        except Exception as e:
            logger.debug(f"Coinbase REST snapshot seed failed for {self.product_id}: {e}")

    async def _run_loop(self) -> None:
        backoff = 1.0
        while self.running:
            try:
                self._notify_status("RECONNECTING", f"Connecting to Coinbase ({self.product_id})...")
                await self._seed_rest_snapshot()
                async with websockets.connect(
                    self.WS_URL,
                    open_timeout=8,
                    max_size=16 * 1024 * 1024,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                ) as ws:
                    await ws.send(json.dumps({
                        "type": "subscribe",
                        "product_ids": [self.product_id],
                        "channel": "level2",
                    }))
                    await ws.send(json.dumps({
                        "type": "subscribe",
                        "product_ids": [self.product_id],
                        "channel": "market_trades",
                    }))
                    await ws.send(json.dumps({
                        "type": "subscribe",
                        "product_ids": [self.product_id],
                        "channel": "heartbeats",
                    }))

                    backoff = 1.0
                    self._notify_status("CONNECTED", f"Coinbase Live ({self.product_id})")
                    logger.info(f"Connected to Coinbase WebSocket: {self.product_id}")

                    while self.running:
                        raw_msg = await asyncio.wait_for(ws.recv(), timeout=15.0)
                        try:
                            data = json.loads(raw_msg)
                            self.process_message(data)
                        except Exception as e:
                            logger.debug(f"Coinbase parse error: {e}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Coinbase WebSocket disconnected: {e}. Reconnecting in {backoff:.1f}s...")
                self._notify_status("RECONNECTING", f"Coinbase reconnecting ({backoff:.0f}s)...")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
