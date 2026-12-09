"""
Unified Data Feed Manager supporting single-exchange or Tri-Exchange
(Binance + Bybit + Coinbase) simultaneous collection and order book aggregation
for both Gold (PAXGUSDT / PAXG-USD -> XAUUSD) and Bitcoin (BTCUSDT / BTC-USD -> BTCUSD).
"""

from __future__ import annotations
import asyncio
import logging
import time
from typing import Callable, Optional, Dict, Any, List, Tuple
from data.order_book import OrderBook
from data.websocket_binance import BinanceWebSocketFeed
from data.websocket_bybit import BybitWebSocketFeed
from data.websocket_coinbase import CoinbaseWebSocketFeed
from config.settings import AppSettings

logger = logging.getLogger("VetegaBot.FeedManager")


class FeedManager:
    """
    Manages WebSocket connections (Binance, Bybit, Coinbase), aggregates multi-exchange
    Level 2 order books & trade tape, and dispatches unified callbacks.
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

        self._feeds: Dict[str, Any] = {}
        self._source_books: Dict[str, OrderBook] = {}
        self._source_status: Dict[str, str] = {}
        self._last_agg_emit_time: float = 0.0
        self.stale_seconds: float = 5.0
        self.running = False

    @property
    def crypto_symbol(self) -> str:
        return self.settings.exchange.crypto_symbol

    @property
    def mt5_symbol(self) -> str:
        return self.settings.exchange.mt5_symbol

    def _is_multi_source(self, exchange_name: str) -> bool:
        ex = exchange_name.lower().strip()
        return ex in ("all", "multi", "tri-exchange") or "all" in ex

    def _on_source_status(self, source: str, status: str, detail: str) -> None:
        self._source_status[source] = status
        if not self.on_status_change:
            return
        if len(self._feeds) <= 1:
            self.on_status_change(status, detail)
            return

        connected = [name.capitalize() for name, st in self._source_status.items() if st == "CONNECTED"]
        if connected:
            self.on_status_change("CONNECTED", f"Multi-Feed Live ({', '.join(connected)})")
        elif any(st == "RECONNECTING" for st in self._source_status.values()):
            self.on_status_change("RECONNECTING", "Connecting Binance, Bybit & Coinbase...")
        else:
            self.on_status_change("DISCONNECTED", "All feeds disconnected")

    def _on_source_book_update(self, source: str, _book: OrderBook) -> None:
        """Merge Binance, Bybit, and Coinbase order books into unified global OrderBook."""
        now = time.time()
        if (now - self._last_agg_emit_time) < 0.10:
            return
        self._last_agg_emit_time = now

        all_live = [
            (name, src_book)
            for name, src_book in self._source_books.items()
            if src_book.mid_price > 0
        ]
        if not all_live:
            return

        # Filter out high-latency / stale sources when fresher sources are active
        fresh = [
            (name, sb)
            for name, sb in all_live
            if sb.last_update_time <= 0 or (now - sb.last_update_time) <= self.stale_seconds
        ]
        candidates = fresh if fresh else all_live
        active_books = [(sb.mid_price, sb) for _, sb in candidates]

        # Filter stale/dislocated outlier feeds (> 1.5% off median when >= 3 venues active)
        if len(active_books) >= 3:
            mids_sorted = sorted(m for m, _ in active_books)
            med_mid = mids_sorted[len(mids_sorted) // 2]
            filtered = [(m, b) for m, b in active_books if abs(m - med_mid) / med_mid <= 0.015]
            if filtered:
                active_books = filtered

        agg_bids: Dict[float, float] = {}
        agg_asks: Dict[float, float] = {}

        for _, src_book in active_books:
            for price, qty in src_book.get_top_bids(50):
                agg_bids[price] = agg_bids.get(price, 0.0) + qty
            for price, qty in src_book.get_top_asks(50):
                agg_asks[price] = agg_asks.get(price, 0.0) + qty

        if not agg_bids or not agg_asks:
            return

        # Uncross crossed inter-exchange quotes so best_bid < best_ask and micro-price never inverts
        max_bid = max(agg_bids)
        min_ask = min(agg_asks)
        if max_bid >= min_ask:
            cross_mid = (max_bid + min_ask) / 2.0
            uncrossed_bids = {p: v for p, v in agg_bids.items() if p < cross_mid}
            uncrossed_asks = {p: v for p, v in agg_asks.items() if p > cross_mid}
            if uncrossed_bids and uncrossed_asks:
                agg_bids = uncrossed_bids
                agg_asks = uncrossed_asks

        # Keep top 100 levels per side sorted properly
        sorted_bids: List[Tuple[float, float]] = sorted(agg_bids.items(), key=lambda x: x[0], reverse=True)[:100]
        sorted_asks: List[Tuple[float, float]] = sorted(agg_asks.items(), key=lambda x: x[0])[:100]

        self.order_book.set_snapshot(bids=sorted_bids, asks=sorted_asks)
        if self.on_order_book_update and self.order_book.mid_price > 0:
            self.on_order_book_update(self.order_book)

    def get_source_book(self, source: str, allow_failover: bool = True) -> Optional[OrderBook]:
        """
        Return the dedicated OrderBook for `source` if fresh & live.
        If `source` (e.g. 'coinbase') is stale (> stale_seconds) or empty, automatically
        fail over to the freshest live exchange book or aggregated global book.
        """
        src_key = source.lower()
        now = time.time()
        preferred = self._source_books.get(src_key)
        if preferred is not None and preferred.mid_price > 0:
            age = (now - preferred.last_update_time) if preferred.last_update_time > 0 else 0.0
            if age <= self.stale_seconds:
                return preferred

        if not allow_failover:
            return preferred

        # Auto-failover to freshest healthy venue
        freshest_book: Optional[OrderBook] = None
        freshest_ts = -1.0
        for name, bk in self._source_books.items():
            if bk.mid_price <= 0:
                continue
            ts = bk.last_update_time or 0.0
            age = (now - ts) if ts > 0 else 0.0
            if age <= self.stale_seconds and ts > freshest_ts:
                freshest_ts = ts
                freshest_book = bk
        if freshest_book is not None:
            return freshest_book
        return self.order_book if self.order_book.mid_price > 0 else preferred

    def get_multi_source_summary(self) -> Dict[str, Dict[str, Any]]:
        """Return live mid price, latency age, and staleness status for each connected exchange source."""
        now = time.time()
        summary: Dict[str, Dict[str, Any]] = {}
        for name, book in self._source_books.items():
            age_ms = round(max(0.0, (now - book.last_update_time) * 1000.0), 1) if book.last_update_time > 0 else -1.0
            is_stale = book.mid_price <= 0 or (book.last_update_time > 0 and (now - book.last_update_time) > self.stale_seconds)
            summary[name] = {
                "mid_price": round(book.mid_price, 2),
                "spread": round(book.spread, 2),
                "status": "STALE" if (is_stale and self._source_status.get(name) == "CONNECTED") else self._source_status.get(name, "UNKNOWN"),
                "age_ms": age_ms,
                "stale": is_stale,
            }
        return summary

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.order_book.symbol = self.crypto_symbol
        self.order_book.clear()
        self._feeds.clear()
        self._source_books.clear()
        self._source_status.clear()

        exchange_name = self.settings.exchange.exchange.lower().strip()
        is_gold_paxg = "PAXG" in self.crypto_symbol.upper() or "XAU" in self.crypto_symbol.upper()
        is_linear = (self.settings.exchange.market_type == "linear") and not is_gold_paxg

        logger.info(f"Starting {exchange_name} feed(s) for {self.crypto_symbol} (Mapped to MT5 {self.mt5_symbol})")

        if self._is_multi_source(exchange_name):
            # Simultaneous Tri-Exchange Collection: Binance + Bybit + Coinbase
            bin_book = OrderBook(symbol=self.crypto_symbol)
            byb_book = OrderBook(symbol=self.crypto_symbol)
            cb_book = OrderBook(symbol=self.crypto_symbol)
            self._source_books = {"binance": bin_book, "bybit": byb_book, "coinbase": cb_book}

            self._feeds["binance"] = BinanceWebSocketFeed(
                symbol=self.crypto_symbol,
                is_futures=is_linear,
                order_book=bin_book,
                on_order_book_update=lambda b: self._on_source_book_update("binance", b),
                on_trade=self.on_trade,
                on_liquidation=self.on_liquidation,
                on_status_change=lambda st, dt: self._on_source_status("binance", st, dt),
            )
            self._feeds["bybit"] = BybitWebSocketFeed(
                symbol=self.crypto_symbol,
                is_linear=is_linear,
                order_book=byb_book,
                on_order_book_update=lambda b: self._on_source_book_update("bybit", b),
                on_trade=self.on_trade,
                on_status_change=lambda st, dt: self._on_source_status("bybit", st, dt),
            )
            self._feeds["coinbase"] = CoinbaseWebSocketFeed(
                symbol=self.crypto_symbol,
                order_book=cb_book,
                on_order_book_update=lambda b: self._on_source_book_update("coinbase", b),
                on_trade=self.on_trade,
                on_status_change=lambda st, dt: self._on_source_status("coinbase", st, dt),
            )
        elif exchange_name == "bybit":
            self._feeds["bybit"] = BybitWebSocketFeed(
                symbol=self.crypto_symbol,
                is_linear=is_linear,
                order_book=self.order_book,
                on_order_book_update=self.on_order_book_update,
                on_trade=self.on_trade,
                on_status_change=self.on_status_change,
            )
        elif exchange_name == "coinbase":
            self._feeds["coinbase"] = CoinbaseWebSocketFeed(
                symbol=self.crypto_symbol,
                order_book=self.order_book,
                on_order_book_update=self.on_order_book_update,
                on_trade=self.on_trade,
                on_status_change=self.on_status_change,
            )
        else:
            self._feeds["binance"] = BinanceWebSocketFeed(
                symbol=self.crypto_symbol,
                is_futures=is_linear,
                order_book=self.order_book,
                on_order_book_update=self.on_order_book_update,
                on_trade=self.on_trade,
                on_liquidation=self.on_liquidation,
                on_status_change=self.on_status_change,
            )

        for feed in self._feeds.values():
            await feed.start()

    async def stop(self) -> None:
        self.running = False
        for feed in list(self._feeds.values()):
            await feed.stop()
        self._feeds.clear()
        if self.on_status_change:
            self.on_status_change("DISCONNECTED", "Feed manager stopped")

    async def restart(self, new_settings: Optional[AppSettings] = None) -> None:
        if new_settings:
            self.settings = new_settings
        await self.stop()
        await self.start()
