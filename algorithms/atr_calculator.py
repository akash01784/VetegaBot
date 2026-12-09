"""
Average True Range (ATR) Calculator on 5m / 15m intervals.
Constructs candles from streaming ticks or initializes from historical klines,
providing dynamic ATR values for Stop Loss / Take Profit and Trailing calculations.
"""

from __future__ import annotations
import time
from typing import List, Dict, Optional
from collections import deque
import aiohttp


class Candle:
    __slots__ = ("timestamp", "open", "high", "low", "close", "volume", "closed")

    def __init__(self, timestamp: float, open_price: float, high: float, low: float, close: float, volume: float = 0.0, closed: bool = False):
        self.timestamp = timestamp
        self.open = open_price
        self.high = high
        self.low = low
        self.close = close
        self.volume = volume
        self.closed = closed


class ATRCalculator:
    """
    Computes Average True Range over a specified period (e.g. 14) and timeframe (e.g. 5m / 15m).
    """

    TIMEFRAME_SECONDS = {
        "1m": 60,
        "5m": 300,
        "15m": 900,
        "1h": 3600,
    }

    def __init__(self, period: int = 14, timeframe: str = "5m", symbol: str = "BTCUSDT"):
        self.period = period
        self.timeframe = timeframe
        self.tf_seconds = self.TIMEFRAME_SECONDS.get(timeframe, 300)
        self.symbol = symbol

        self.candles: deque[Candle] = deque(maxlen=150)
        self.current_candle: Optional[Candle] = None
        self.current_atr: float = 0.0

    def get_candles(self) -> List[Dict[str, Any]]:
        """Return full list of closed candles plus current forming candle for live charts."""
        result: List[Dict[str, Any]] = []
        for c in self.candles:
            result.append({
                "timestamp": c.timestamp,
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
                "closed": True,
            })
        if self.current_candle is not None:
            result.append({
                "timestamp": self.current_candle.timestamp,
                "open": self.current_candle.open,
                "high": self.current_candle.high,
                "low": self.current_candle.low,
                "close": self.current_candle.close,
                "volume": self.current_candle.volume,
                "closed": False,
            })
        return result

    def add_candle(self, open_p: float, high_p: float, low_p: float, close_p: float, volume: float = 0.0, timestamp: float = 0.0) -> float:
        """Add completed candle and recompute ATR."""
        ts = timestamp or time.time()
        c = Candle(ts, open_p, high_p, low_p, close_p, volume, closed=True)
        self.candles.append(c)
        return self._compute_atr()

    def update_tick(self, price: float, volume: float = 0.0, timestamp: float = 0.0) -> float:
        """Update current forming candle with live tick."""
        now = timestamp or time.time()
        candle_start = int(now // self.tf_seconds) * self.tf_seconds

        if self.current_candle is None or self.current_candle.timestamp != candle_start:
            if self.current_candle is not None:
                self.current_candle.closed = True
                self.candles.append(self.current_candle)
                self._compute_atr()

            self.current_candle = Candle(
                timestamp=candle_start,
                open_price=price,
                high=price,
                low=price,
                close=price,
                volume=volume,
                closed=False,
            )
        else:
            self.current_candle.high = max(self.current_candle.high, price)
            self.current_candle.low = min(self.current_candle.low, price)
            self.current_candle.close = price
            self.current_candle.volume += volume

        return self.get_atr(fallback_price=price)

    def _compute_atr(self) -> float:
        if len(self.candles) < 2:
            return self.current_atr

        true_ranges: List[float] = []
        candles_list = list(self.candles)
        for i in range(1, len(candles_list)):
            curr = candles_list[i]
            prev = candles_list[i - 1]
            tr = max(
                curr.high - curr.low,
                abs(curr.high - prev.close),
                abs(curr.low - prev.close),
            )
            true_ranges.append(tr)

        if not true_ranges:
            return self.current_atr

        if len(true_ranges) < self.period:
            self.current_atr = sum(true_ranges) / len(true_ranges)
        else:
            # Wilder's Smoothing
            atr = sum(true_ranges[: self.period]) / self.period
            for tr in true_ranges[self.period :]:
                atr = (atr * (self.period - 1) + tr) / self.period
            self.current_atr = atr

        return self.current_atr

    def get_atr(self, fallback_price: float = 0.0) -> float:
        if self.current_atr > 0:
            return self.current_atr
        # Conservative default if historical bars not yet loaded: 0.35% of current price
        return fallback_price * 0.0035 if fallback_price > 0 else 100.0

    async def initialize_from_binance(self, session: Optional[aiohttp.ClientSession] = None) -> bool:
        """Fetch historical klines from Binance public REST API to seed ATR."""
        close_session = False
        if session is None:
            session = aiohttp.ClientSession()
            close_session = True

        try:
            is_spot = "PAXG" in self.symbol.upper()
            base_url = "https://api.binance.com/api/v3" if is_spot else "https://fapi.binance.com/fapi/v1"
            url = f"{base_url}/klines?symbol={self.symbol}&interval={self.timeframe}&limit=60"
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    self.candles.clear()
                    for k in data[:-1]:  # exclude currently forming bar
                        ts = float(k[0]) / 1000.0
                        op = float(k[1])
                        hi = float(k[2])
                        lo = float(k[3])
                        cl = float(k[4])
                        vol = float(k[5])
                        self.candles.append(Candle(ts, op, hi, lo, cl, vol, closed=True))
                    self._compute_atr()
                    return True
        except Exception:
            pass
        finally:
            if close_session:
                await session.close()
        return False
