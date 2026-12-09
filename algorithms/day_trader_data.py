"""
Multi-Source Resilient Market Data Provider for the 11-Skill Day-Trader System.

Completely isolated from the Main Strategy's FeedManager so the 11 Day-Trader Skills
never interfere with or block the primary Order Flow engine.

Fallback Priority for Gold (XAUUSD) & Bitcoin (BTCUSD):
1. Exness MT5 Bridge (direct broker candles — immune to Yahoo/Binance blocks)
2. Bybit Public REST API (PAXGUSDT / BTCUSDT)
3. Coinbase Public Exchange REST API (PAXG-USD / BTC-USD)
4. Binance Public REST API (PAXGUSDT / BTCUSDT)
5. Yahoo Finance Chart API (GC=F / XAUUSD=X / BTC-USD)
6. Stooq CSV Fallback (xauusd / btc.v / ETF proxies)
"""

from __future__ import annotations
import csv
import datetime as dt
import io
import json
import logging
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("VetegaBot.DayTraderData")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) VetegaBot-DayTrader/2.0"

_INTERVAL_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "1d": 86400,
}

_BYBIT_INTERVAL = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1h": "60",
    "1d": "D",
}

_YAHOO_RANGE = {
    "1m": "5d",
    "5m": "15d",
    "15m": "30d",
    "30m": "30d",
    "1h": "60d",
    "1d": "6mo",
}


@dataclass
class CandleFetchResult:
    """Normalized candle payload plus provenance metadata."""
    symbol: str
    mt5_symbol: str
    timeframe: str
    candles: List[Dict[str, float]] = field(default_factory=list)
    source: str = "NONE"
    is_proxy_scale: bool = False
    attempts: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.candles) > 0


def canonical_asset(symbol: str) -> str:
    """Classify symbol into 'GOLD', 'BTC', or raw uppercase ticker."""
    s = (symbol or "").upper().strip()
    if any(tok in s for tok in ("XAU", "GOLD", "PAXG", "GC=F")):
        return "GOLD"
    if any(tok in s for tok in ("BTC",)):
        return "BTC"
    return s


def resolve_mt5_symbol(symbol: str) -> str:
    kind = canonical_asset(symbol)
    if kind == "GOLD":
        return "XAUUSD"
    if kind == "BTC":
        return "BTCUSD"
    return (symbol or "XAUUSD").upper().strip()


def resolve_yahoo_symbol(symbol: str) -> str:
    kind = canonical_asset(symbol)
    if kind == "GOLD":
        return "GC=F"
    if kind == "BTC":
        return "BTC-USD"
    return (symbol or "GC=F").upper().strip()


class MultiSourceCandleProvider:
    """
    Fetches OHLCV bars across multiple independent venues with TTL caching
    so a block or rate-limit on Yahoo/Binance never stalls the 11 Skills.
    """

    def __init__(
        self,
        bridge: Optional[Any] = None,
        http_get: Optional[Callable[[str, float], Tuple[int, str]]] = None,
        cache_ttl_seconds: float = 15.0,
    ):
        self.bridge = bridge
        self._http_get = http_get or self._default_http_get
        self.cache_ttl_seconds = cache_ttl_seconds
        self.source_cooldown_seconds: float = 45.0
        self._cache: Dict[Tuple[str, str], Tuple[float, CandleFetchResult]] = {}
        self._news_cache: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}
        self._source_health: Dict[str, Dict[str, Any]] = {}

    def _is_source_cooled_down(self, name: str) -> bool:
        h = self._source_health.get(name)
        return bool(h and time.time() < float(h.get("cooldown_until", 0.0)))

    def _record_source_result(self, name: str, ok: bool, latency_ms: float) -> None:
        now = time.time()
        entry = self._source_health.setdefault(name, {"ok_count": 0, "fail_count": 0, "latency_ms": 0.0, "cooldown_until": 0.0})
        entry["latency_ms"] = round(latency_ms, 1)
        entry["last_check"] = now
        if ok:
            entry["ok_count"] += 1
            entry["cooldown_until"] = 0.0
            entry["status"] = "HEALTHY"
        else:
            entry["fail_count"] += 1
            # Cooldown failing/slow source only after failure so blocked venues skip cleanly for 45s
            entry["cooldown_until"] = now + self.source_cooldown_seconds
            entry["status"] = "COOLDOWN"

    def get_source_health(self) -> Dict[str, Dict[str, Any]]:
        """Return latency (ms) and automatic failover status of every candle venue."""
        now = time.time()
        out: Dict[str, Dict[str, Any]] = {}
        for k, v in self._source_health.items():
            rem = max(0.0, float(v.get("cooldown_until", 0.0)) - now)
            out[k] = {**v, "cooldown_remaining_s": round(rem, 1)}
        return out

    @staticmethod
    def _default_http_get(url: str, timeout: float = 6.0) -> Tuple[int, str]:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(getattr(resp, "status", 200)), resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            return int(e.code), body
        except Exception as e:
            return 0, str(e)

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str = "15m",
        count: int = 60,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
        allow_proxy_etf: bool = False,
        force_refresh: bool = False,
    ) -> CandleFetchResult:
        """
        Retrieve OHLCV candles from the first healthy source in priority order.
        Never raises; returns CandleFetchResult with detailed attempt log.
        """
        mt5_sym = resolve_mt5_symbol(symbol)
        tf = timeframe if timeframe in _INTERVAL_SECONDS else "15m"
        cache_key = (mt5_sym, tf)

        if not force_refresh and cache_key in self._cache:
            ts_cached, cached_res = self._cache[cache_key]
            if (time.time() - ts_cached) < self.cache_ttl_seconds and len(cached_res.candles) >= min(10, count):
                return cached_res

        attempts: List[str] = []
        min_bars = max(8, min(15, count))

        # 1. Primary: Exness MT5 Bridge (real broker data)
        t_mt5 = time.perf_counter()
        mt5_bars = self._try_mt5(mt5_sym, tf, count, attempts)
        mt5_ms = (time.perf_counter() - t_mt5) * 1000.0
        if len(mt5_bars) >= min_bars:
            self._record_source_result("MT5", True, mt5_ms)
            res = CandleFetchResult(symbol=symbol, mt5_symbol=mt5_sym, timeframe=tf, candles=mt5_bars, source="MT5", attempts=attempts)
            self._cache[cache_key] = (time.time(), res)
            return res
        if self.bridge is not None and not getattr(self.bridge, "use_mock", True):
            self._record_source_result("MT5", False, mt5_ms)

        kind = canonical_asset(symbol)

        # 2. Crypto / Gold-Proxy Exchanges (Bybit -> Coinbase -> Binance) with latency/cooldown skip
        if kind in ("GOLD", "BTC"):
            for source_name, fetcher in (
                ("BYBIT", self._try_bybit),
                ("COINBASE", self._try_coinbase),
                ("BINANCE", self._try_binance),
            ):
                if self._is_source_cooled_down(source_name):
                    attempts.append(f"{source_name}: skipped (cooldown failover)")
                    continue
                t0 = time.perf_counter()
                bars = fetcher(kind, tf, count, attempts)
                ms = (time.perf_counter() - t0) * 1000.0
                self._record_source_result(source_name, len(bars) >= min_bars, ms)
                if len(bars) >= min_bars:
                    res = CandleFetchResult(symbol=symbol, mt5_symbol=mt5_sym, timeframe=tf, candles=bars, source=source_name, attempts=attempts)
                    self._cache[cache_key] = (time.time(), res)
                    return res

        # 3. Yahoo Finance direct symbol(s)
        yahoo_candidates = self._yahoo_candidates(symbol, include_etf_proxy=False)
        for y_sym in yahoo_candidates:
            src_key = f"YAHOO:{y_sym}"
            if self._is_source_cooled_down(src_key):
                attempts.append(f"{src_key}: skipped (cooldown failover)")
                continue
            t0 = time.perf_counter()
            bars = self._try_yahoo(y_sym, tf, count, attempts)
            ms = (time.perf_counter() - t0) * 1000.0
            self._record_source_result(src_key, len(bars) >= min_bars, ms)
            if len(bars) >= min_bars:
                res = CandleFetchResult(symbol=symbol, mt5_symbol=mt5_sym, timeframe=tf, candles=bars, source=src_key, attempts=attempts)
                self._cache[cache_key] = (time.time(), res)
                return res

        # 4. Stooq daily/direct fallback (especially resilient when Yahoo blocks)
        for s_sym in self._stooq_candidates(symbol, include_etf_proxy=False):
            src_key = f"STOOQ:{s_sym}"
            if self._is_source_cooled_down(src_key):
                attempts.append(f"{src_key}: skipped (cooldown failover)")
                continue
            t0 = time.perf_counter()
            bars = self._try_stooq(s_sym, count, attempts)
            ms = (time.perf_counter() - t0) * 1000.0
            self._record_source_result(src_key, len(bars) >= min_bars, ms)
            if len(bars) >= min_bars:
                res = CandleFetchResult(symbol=symbol, mt5_symbol=mt5_sym, timeframe=tf, candles=bars, source=src_key, attempts=attempts)
                self._cache[cache_key] = (time.time(), res)
                return res

        # 5. Optional ETF/Proxy fallback (for return odds / macro direction ONLY, never raw MT5 entry price)
        if allow_proxy_etf and kind in ("GOLD", "BTC"):
            proxy_syms = ["GLD", "IAU"] if kind == "GOLD" else ["IBIT", "FBTC"]
            for p_sym in proxy_syms:
                bars = self._try_yahoo(p_sym, tf, count, attempts)
                if len(bars) >= min_bars:
                    res = CandleFetchResult(
                        symbol=symbol,
                        mt5_symbol=mt5_sym,
                        timeframe=tf,
                        candles=bars,
                        source=f"YAHOO_PROXY:{p_sym}",
                        is_proxy_scale=True,
                        attempts=attempts,
                    )
                    self._cache[cache_key] = (time.time(), res)
                    return res

        # 6. In-memory fallback candles (only if caller matches same asset)
        if fallback_candles and len(fallback_candles) >= min_bars:
            norm = self._normalize_bars(fallback_candles)
            if norm:
                attempts.append(f"ENGINE_FALLBACK: {len(norm)} bars")
                return CandleFetchResult(
                    symbol=symbol,
                    mt5_symbol=mt5_sym,
                    timeframe=tf,
                    candles=norm[-count:],
                    source="ENGINE_FALLBACK",
                    attempts=attempts,
                )

        return CandleFetchResult(symbol=symbol, mt5_symbol=mt5_sym, timeframe=tf, candles=[], source="NONE", attempts=attempts)

    def fetch_live_price(
        self,
        symbol: str,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[float, str]:
        """Return (latest_price, source_name) across MT5 -> Bybit/Coinbase/Binance -> Yahoo."""
        mt5_sym = resolve_mt5_symbol(symbol)
        if self.bridge is not None and not getattr(self.bridge, "use_mock", True):
            try:
                tick = self.bridge.get_live_tick(mt5_sym)
                bid = float(tick.get("bid", 0.0) or 0.0)
                ask = float(tick.get("ask", 0.0) or 0.0)
                if bid > 0 and ask > 0:
                    return round((bid + ask) / 2.0, 2), "MT5"
            except Exception:
                pass

        res = self.fetch_candles(symbol, timeframe="15m", count=20, fallback_candles=fallback_candles)
        if res.ok:
            return round(float(res.candles[-1]["close"]), 2), res.source
        return 0.0, "NONE"

    def fetch_news_headlines(self, symbol: str, ttl_seconds: float = 180.0) -> List[Dict[str, str]]:
        """Fetch latest Yahoo RSS headlines for symbol (graceful on network block)."""
        y_sym = resolve_yahoo_symbol(symbol)
        now = time.time()
        if y_sym in self._news_cache:
            ts, cached = self._news_cache[y_sym]
            if (now - ts) < ttl_seconds:
                return cached

        # Use market-appropriate RSS queries for Gold & Bitcoin
        rss_sym = "GLD" if y_sym == "GC=F" else y_sym
        url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.request.quote(rss_sym)}&region=US&lang=en-US"
        code, body = self._http_get(url, 5.0)
        items: List[Dict[str, str]] = []
        if code == 200 and body.strip():
            try:
                root = ET.fromstring(body)
                for item in root.findall(".//item")[:10]:
                    title = (item.findtext("title") or "").strip()
                    pub = (item.findtext("pubDate") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    if title:
                        items.append({"title": title, "published": pub, "link": link, "ticker": rss_sym})
            except Exception as e:
                logger.debug(f"News XML parse error for {rss_sym}: {e}")

        self._news_cache[y_sym] = (now, items)
        return items

    # ------------------------------------------------------------------
    # Venue-specific adapters
    # ------------------------------------------------------------------

    def _try_mt5(self, mt5_sym: str, tf: str, count: int, attempts: List[str]) -> List[Dict[str, float]]:
        if self.bridge is None or getattr(self.bridge, "use_mock", True):
            attempts.append("MT5: mock/offline")
            return []
        try:
            rates = self.bridge._sync_get_rates(mt5_sym, timeframe=tf, count=count)
            norm = self._normalize_bars(rates or [])
            attempts.append(f"MT5: {len(norm)} bars")
            return norm
        except Exception as e:
            attempts.append(f"MT5: err ({e})")
            return []

    def _try_bybit(self, kind: str, tf: str, count: int, attempts: List[str]) -> List[Dict[str, float]]:
        interval = _BYBIT_INTERVAL.get(tf, "15")
        cat = "spot" if kind == "GOLD" else "linear"
        sym = "PAXGUSDT" if kind == "GOLD" else "BTCUSDT"
        url = f"https://api.bybit.com/v5/market/kline?category={cat}&symbol={sym}&interval={interval}&limit={min(200, count)}"
        code, body = self._http_get(url, 5.0)
        if code != 200:
            attempts.append(f"BYBIT({sym}): HTTP {code}")
            return []
        try:
            data = json.loads(body)
            rows = data.get("result", {}).get("list", [])
            bars = []
            for r in rows:
                bars.append({
                    "timestamp": float(r[0]) / 1000.0,
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]) if len(r) > 5 else 0.0,
                })
            bars.sort(key=lambda b: b["timestamp"])
            norm = self._normalize_bars(bars[-count:])
            attempts.append(f"BYBIT({sym}): {len(norm)} bars")
            return norm
        except Exception as e:
            attempts.append(f"BYBIT({sym}): parse err ({e})")
            return []

    def _try_coinbase(self, kind: str, tf: str, count: int, attempts: List[str]) -> List[Dict[str, float]]:
        gran = _INTERVAL_SECONDS.get(tf, 900)
        if gran not in (60, 300, 900, 3600, 21600, 86400):
            gran = 900
        product = "PAXG-USD" if kind == "GOLD" else "BTC-USD"
        url = f"https://api.exchange.coinbase.com/products/{product}/candles?granularity={gran}"
        code, body = self._http_get(url, 5.0)
        if code != 200:
            attempts.append(f"COINBASE({product}): HTTP {code}")
            return []
        try:
            rows = json.loads(body)
            if not isinstance(rows, list):
                attempts.append(f"COINBASE({product}): invalid payload")
                return []
            # Coinbase returns [time, low, high, open, close, volume] newest first (up to 300 bars)
            bars = []
            for r in rows:
                if not isinstance(r, list) or len(r) < 5:
                    continue
                bars.append({
                    "timestamp": float(r[0]),
                    "low": float(r[1]),
                    "high": float(r[2]),
                    "open": float(r[3]),
                    "close": float(r[4]),
                    "volume": float(r[5]) if len(r) > 5 else 0.0,
                })
            bars.sort(key=lambda b: b["timestamp"])
            norm = self._normalize_bars(bars[-count:])
            attempts.append(f"COINBASE({product}): {len(norm)} bars")
            return norm
        except Exception as e:
            attempts.append(f"COINBASE({product}): parse err ({e})")
            return []

    def _try_binance(self, kind: str, tf: str, count: int, attempts: List[str]) -> List[Dict[str, float]]:
        sym = "PAXGUSDT" if kind == "GOLD" else "BTCUSDT"
        endpoints = (
            [f"https://api.binance.com/api/v3/klines?symbol={sym}&interval={tf}&limit={min(200, count)}"]
            if kind == "GOLD"
            else [
                f"https://fapi.binance.com/fapi/v1/klines?symbol={sym}&interval={tf}&limit={min(200, count)}",
                f"https://api.binance.com/api/v3/klines?symbol={sym}&interval={tf}&limit={min(200, count)}",
            ]
        )
        for url in endpoints:
            code, body = self._http_get(url, 5.0)
            if code != 200:
                attempts.append(f"BINANCE({sym}): HTTP {code}")
                continue
            try:
                rows = json.loads(body)
                bars = [
                    {
                        "timestamp": float(r[0]) / 1000.0,
                        "open": float(r[1]),
                        "high": float(r[2]),
                        "low": float(r[3]),
                        "close": float(r[4]),
                        "volume": float(r[5]) if len(r) > 5 else 0.0,
                    }
                    for r in rows
                ]
                norm = self._normalize_bars(bars)
                attempts.append(f"BINANCE({sym}): {len(norm)} bars")
                return norm
            except Exception as e:
                attempts.append(f"BINANCE({sym}): parse err ({e})")
        return []

    def _try_yahoo(self, y_sym: str, tf: str, count: int, attempts: List[str]) -> List[Dict[str, float]]:
        rng = _YAHOO_RANGE.get(tf, "30d")
        encoded = urllib.request.quote(y_sym)
        for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
            url = f"https://{host}/v8/finance/chart/{encoded}?range={rng}&interval={tf}"
            code, body = self._http_get(url, 6.0)
            if code != 200:
                attempts.append(f"YAHOO({y_sym}@{host[:6]}): HTTP {code}")
                continue
            try:
                payload = json.loads(body)
                res = (payload.get("chart") or {}).get("result") or []
                if not res:
                    attempts.append(f"YAHOO({y_sym}): empty result")
                    continue
                r0 = res[0]
                ts_list = r0.get("timestamp") or []
                quote = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
                opens = quote.get("open") or []
                highs = quote.get("high") or []
                lows = quote.get("low") or []
                closes = quote.get("close") or []
                vols = quote.get("volume") or []
                bars = []
                for idx, ts in enumerate(ts_list):
                    o = opens[idx] if idx < len(opens) else None
                    h = highs[idx] if idx < len(highs) else None
                    l = lows[idx] if idx < len(lows) else None
                    c = closes[idx] if idx < len(closes) else None
                    v = vols[idx] if idx < len(vols) else 0.0
                    if None in (ts, o, h, l, c):
                        continue
                    bars.append({
                        "timestamp": float(ts),
                        "open": float(o),
                        "high": float(h),
                        "low": float(l),
                        "close": float(c),
                        "volume": float(v or 0.0),
                    })
                norm = self._normalize_bars(bars[-count:])
                attempts.append(f"YAHOO({y_sym}): {len(norm)} bars")
                return norm
            except Exception as e:
                attempts.append(f"YAHOO({y_sym}): parse err ({e})")
        return []

    def _try_stooq(self, s_sym: str, count: int, attempts: List[str]) -> List[Dict[str, float]]:
        url = f"https://stooq.com/q/d/l/?s={urllib.request.quote(s_sym)}&i=d"
        code, body = self._http_get(url, 6.0)
        if code != 200 or "Date,Open" not in body:
            attempts.append(f"STOOQ({s_sym}): HTTP {code}")
            return []
        try:
            reader = csv.DictReader(io.StringIO(body))
            bars = []
            for row in reader:
                d_str = row.get("Date", "")
                if not d_str or row.get("Close") in (None, "", "N/D"):
                    continue
                ts = dt.datetime.strptime(d_str, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
                bars.append({
                    "timestamp": ts,
                    "open": float(row["Open"]),
                    "high": float(row["High"]),
                    "low": float(row["Low"]),
                    "close": float(row["Close"]),
                    "volume": float(row.get("Volume") or 0.0),
                })
            bars.sort(key=lambda b: b["timestamp"])
            norm = self._normalize_bars(bars[-count:])
            attempts.append(f"STOOQ({s_sym}): {len(norm)} bars")
            return norm
        except Exception as e:
            attempts.append(f"STOOQ({s_sym}): parse err ({e})")
            return []

    @staticmethod
    def _yahoo_candidates(symbol: str, include_etf_proxy: bool = False) -> List[str]:
        kind = canonical_asset(symbol)
        if kind == "GOLD":
            out = ["GC=F", "XAUUSD=X"]
            return out + (["GLD"] if include_etf_proxy else [])
        if kind == "BTC":
            out = ["BTC-USD"]
            return out + (["IBIT"] if include_etf_proxy else [])
        return [(symbol or "").upper().strip()]

    @staticmethod
    def _stooq_candidates(symbol: str, include_etf_proxy: bool = False) -> List[str]:
        kind = canonical_asset(symbol)
        if kind == "GOLD":
            return ["xauusd", "gld.us"] if include_etf_proxy else ["xauusd"]
        if kind == "BTC":
            return ["btc.v", "ibit.us"] if include_etf_proxy else ["btc.v"]
        s = (symbol or "").lower().strip()
        return [f"{s}.us"] if s and "." not in s else ([s] if s else [])

    @staticmethod
    def _normalize_bars(bars: List[Dict[str, Any]]) -> List[Dict[str, float]]:
        out: List[Dict[str, float]] = []
        for b in bars:
            try:
                ts = float(b.get("timestamp", b.get("time", 0.0)) or 0.0)
                o = float(b["open"])
                h = float(b["high"])
                l = float(b["low"])
                c = float(b["close"])
                v = float(b.get("volume", b.get("tick_volume", 0.0)) or 0.0)
                if o > 0 and h > 0 and l > 0 and c > 0:
                    out.append({"timestamp": ts, "open": o, "high": h, "low": l, "close": c, "volume": v})
            except (KeyError, TypeError, ValueError):
                continue
        return out
