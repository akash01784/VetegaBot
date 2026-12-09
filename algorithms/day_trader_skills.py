"""
11 Strictly Separated Day-Trader Skills (24/7 Gold XAUUSD & Bitcoin BTCUSD + MT5 Ready).

Each of the 11 skills lives in its own isolated class returning a SkillResult,
so every skill operates independently, logs its own state, and uses
MultiSourceCandleProvider (Exness MT5 -> Bybit -> Coinbase -> Binance -> Yahoo -> Stooq)
to remain operational even if any single data source blocks Gold or Bitcoin.

This suite runs completely separately from the Main Strategy (Whale/Gold Order Flow)
and TradingBrain's core V3/SniperZone/Playbook logic.
"""

from __future__ import annotations
import csv
import json
import math
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from algorithms.day_trader_data import (
    CandleFetchResult,
    MultiSourceCandleProvider,
    canonical_asset,
    resolve_mt5_symbol,
    resolve_yahoo_symbol,
)


@dataclass
class SkillResult:
    """Standard isolated result emitted by each of the 11 skills."""
    skill_id: int
    key: str
    name: str
    status: str  # "PASS", "TRIGGERED", "WAITING", "CAUTION", "BLOCK", "INFO", "NO_DATA"
    summary: str
    source: str = "NONE"
    data: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "key": self.key,
            "name": self.name,
            "status": self.status,
            "summary": self.summary,
            "source": self.source,
            "data": self.data,
            "timestamp": self.timestamp,
        }


def _compute_atr(candles: List[Dict[str, float]], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
    trs: List[float] = []
    for i in range(1, len(candles)):
        h = float(candles[i]["high"])
        l = float(candles[i]["low"])
        pc = float(candles[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return 0.0
    sample = trs[-period:] if len(trs) >= period else trs
    return sum(sample) / len(sample)


def _compute_rsi(closes: List[float], period: int = 14) -> float:
    if len(closes) <= period:
        return 50.0
    gains: List[float] = []
    losses: List[float] = []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
    if avg_l <= 1e-12:
        return 100.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def _compute_ema(values: List[float], period: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * alpha + ema * (1.0 - alpha)
    return ema


def _session_info(ts: float) -> Tuple[str, int, str]:
    """Return (YYYY-MM-DD_SESSION, start_hour_utc, label)."""
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    h = dt.hour
    if 0 <= h < 7:
        return f"{dt.strftime('%Y-%m-%d')}_ASIA", 0, "ASIA"
    if 7 <= h < 13:
        return f"{dt.strftime('%Y-%m-%d')}_LONDON", 7, "LONDON"
    return f"{dt.strftime('%Y-%m-%d')}_NY", 13, "NY"


def _write_json(path: Path, payload: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


def _read_json(path: Path, default: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not path.exists():
        return dict(default or {})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else dict(default or {})
    except Exception:
        return dict(default or {})


def _read_symbol_json(path: Path, mt5_sym: str, list_key: Optional[str] = None) -> Dict[str, Any]:
    """Read cached skill JSON only if its symbol matches mt5_sym (prevents Gold/BTC mix-ups)."""
    doc = _read_json(path)
    if not doc:
        return {}
    if list_key:
        items = doc.get(list_key) or []
        item = items[0] if items and isinstance(items[0], dict) else {}
        sym = str(item.get("symbol", ""))
        return item if (not sym or resolve_mt5_symbol(sym) == mt5_sym) else {}
    sym = str(doc.get("symbol", ""))
    return doc if (not sym or resolve_mt5_symbol(sym) == mt5_sym) else {}


class BaseSkill:
    skill_id: int = 0
    key: str = ""
    name: str = ""

    def __init__(self, provider: MultiSourceCandleProvider, trader_dir: Optional[Path] = None):
        self.provider = provider
        self.trader_dir = trader_dir or (Path.cwd() / "trader")


# =====================================================================
# Skill 1: 24/7 Multi-Asset & Macro Scanner
# =====================================================================
class ScannerSkill(BaseSkill):
    skill_id = 1
    key = "scanner"
    name = "1. Scanner (Setups)"

    def run(
        self,
        symbols: Optional[List[str]] = None,
        timeframe: str = "15m",
        write_files: bool = True,
        fallback_map: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        candles_res_map: Optional[Dict[str, CandleFetchResult]] = None,
    ) -> SkillResult:
        targets = symbols or ["XAUUSD", "BTCUSD"]
        hits: List[Dict[str, Any]] = []
        sources_used: Dict[str, str] = {}

        for sym in targets:
            norm_sym = resolve_mt5_symbol(sym)
            fb = (fallback_map or {}).get(norm_sym)
            res = (candles_res_map or {}).get(norm_sym) or self.provider.fetch_candles(sym, timeframe=timeframe, count=50, fallback_candles=fb)
            sources_used[norm_sym] = res.source
            if len(res.candles) < 22:
                continue

            closes = [c["close"] for c in res.candles]
            highs = [c["high"] for c in res.candles]
            lows = [c["low"] for c in res.candles]
            last_c = closes[-1]
            prev_20_high = max(highs[-21:-1])
            prev_20_low = min(lows[-21:-1])
            rsi = _compute_rsi(closes, 14)
            ema20 = _compute_ema(closes[-30:], 20)

            setups: List[str] = []
            if last_c > prev_20_high:
                setups.append("breakout_20bar_high")
            if last_c < prev_20_low:
                setups.append("breakdown_20bar_low")
            if rsi <= 30.0:
                setups.append("oversold_rsi")
            elif rsi >= 70.0:
                setups.append("overbought_rsi")
            if last_c > ema20 and rsi > 52.0:
                setups.append("bullish_momentum")
            elif last_c < ema20 and rsi < 48.0:
                setups.append("bearish_momentum")

            hits.append({
                "symbol": resolve_mt5_symbol(sym),
                "source": res.source,
                "price": round(last_c, 2),
                "rsi": rsi,
                "ema20": round(ema20, 2),
                "setups": setups or ["consolidation"],
            })

        if write_files:
            _write_json(self.trader_dir / "watchlist.json", {
                "created_by": "day_trader_skill_1_scanner",
                "updated_at": time.time(),
                "timeframe": timeframe,
                "hits": hits,
            })

        if not hits:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="NO_DATA",
                summary="No scanner candles available from any source",
                source="NONE",
                data={"sources": sources_used},
            )

        summary_parts = [f"{h['symbol']}({h['source']}): {','.join(h['setups'])}" for h in hits]
        src_str = "+".join(sorted(set(sources_used.values())))
        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS",
            summary=" | ".join(summary_parts),
            source=src_str,
            data={"hits": hits, "sources": sources_used},
        )


# =====================================================================
# Skill 2: Macro & Breaking News Guard
# =====================================================================
class NewsSkill(BaseSkill):
    skill_id = 2
    key = "news"
    name = "2. News (Headlines)"

    # Regex word-boundary shock catalysts: excludes benign "ETF" / "WARning" / "FEDerated" false positives
    HIGH_IMPACT_KEYWORDS = (
        "CPI", "NFP", "NONFARM", "FOMC", "FED", "INTEREST RATE",
        "RATE HIKE", "RATE CUT", "POWELL", "INFLATION", "WAR", "TARIFF", "SANCTION",
    )
    _SHOCK_PATTERN = re.compile(
        r"\b(?:CPI|NFP|NONFARM|FOMC|FED|INTEREST\s+RATES?|RATE\s+HIKE|RATE\s+CUT|POWELL|INFLATION|WARS?|TARIFFS?|SANCTIONS?|SEC\s+(?:SUIT|LAWSUIT|ENFORCEMENT|CRACKDOWN))\b",
        re.IGNORECASE,
    )

    def run(self, symbol: str = "XAUUSD") -> SkillResult:
        headlines = self.provider.fetch_news_headlines(symbol)
        flagged: List[Dict[str, str]] = []
        for h in headlines:
            title = str(h.get("title", ""))
            if self._SHOCK_PATTERN.search(title):
                flagged.append(h)

        if not headlines:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="INFO",
                summary=f"No fresh RSS headlines (feed blocked or quiet for {resolve_yahoo_symbol(symbol)})",
                source="YAHOO_RSS",
                data={"headlines": [], "high_impact": []},
            )

        status = "CAUTION" if flagged else "PASS"
        summary = (
            f"{len(flagged)} high-impact headline(s) out of {len(headlines)}"
            if flagged
            else f"{len(headlines)} headline(s) checked — no high-impact shock keywords"
        )
        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status=status,
            summary=summary,
            source="YAHOO_RSS",
            data={"headlines": headlines[:5], "high_impact": flagged[:5]},
        )


# =====================================================================
# Skill 3: 24/7 Session Opening Range Breakout (BUY & SELL)
# =====================================================================
class EntryTimerSkill(BaseSkill):
    skill_id = 3
    key = "entry"
    name = "3. Entry Timer (ORB)"

    def run(
        self,
        symbol: str,
        candles_res: Optional[CandleFetchResult] = None,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
        write_files: bool = True,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        res = candles_res or self.provider.fetch_candles(mt5_sym, timeframe="15m", count=45, fallback_candles=fallback_candles)
        if not res.ok or len(res.candles) < 8:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="NO_DATA",
                summary=f"{mt5_sym}: insufficient candles ({len(res.candles)})",
                source=res.source,
            )

        candles = res.candles
        last_c = candles[-1]
        cur_ts = float(last_c.get("timestamp") or time.time())
        sess_key, sess_start_h, sess_label = _session_info(cur_ts)

        dt_cur = datetime.fromtimestamp(cur_ts, tz=timezone.utc)
        sess_start_ts = datetime(dt_cur.year, dt_cur.month, dt_cur.day, sess_start_h, 0, tzinfo=timezone.utc).timestamp()
        sess_bars = [c for c in candles if float(c.get("timestamp", 0.0)) >= sess_start_ts]

        or_bars = sess_bars[:2] if len(sess_bars) >= 3 else candles[-10:-7]
        or_high = max(float(c["high"]) for c in or_bars)
        or_low = min(float(c["low"]) for c in or_bars)
        or_mid = (or_high + or_low) / 2.0
        cur_close = float(last_c["close"])
        atr = _compute_atr(candles, 14)

        action = "NONE"
        if cur_close > or_high:
            action = "BUY"
        elif cur_close < or_low:
            action = "SELL"

        payload = {
            "created_by": "day_trader_skill_3_entry",
            "symbol": mt5_sym,
            "yahoo_symbol": resolve_yahoo_symbol(mt5_sym),
            "session": sess_key,
            "session_name": sess_label,
            "status": "triggered" if action in ("BUY", "SELL") else "waiting",
            "side": action.lower() if action in ("BUY", "SELL") else "none",
            "price": round(cur_close, 2),
            "or_high": round(or_high, 2),
            "or_low": round(or_low, 2),
            "or_mid": round(or_mid, 2),
            "atr": round(atr, 4),
            "source": res.source,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        if write_files:
            _write_json(self.trader_dir / "entry.json", payload)

        if action in ("BUY", "SELL"):
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="TRIGGERED",
                summary=f"{mt5_sym} {action} ORB @ {cur_close:.2f} (OR [{or_low:.2f}, {or_high:.2f}], {sess_label})",
                source=res.source,
                data=payload,
            )

        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="WAITING",
            summary=f"{mt5_sym} inside {sess_label} OR [{or_low:.2f}, {or_high:.2f}] (price {cur_close:.2f})",
            source=res.source,
            data=payload,
        )


# =====================================================================
# Skill 4: Exit Planner (ATR-Bounded SL & 2.5R TP for BUY & SELL)
# =====================================================================
class ExitPlannerSkill(BaseSkill):
    skill_id = 4
    key = "exit"
    name = "4. Exit Planner (SL/TP)"

    def run(
        self,
        symbol: str,
        entry_data: Optional[Dict[str, Any]] = None,
        candles_res: Optional[CandleFetchResult] = None,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
        rr_mult: float = 2.5,
        write_files: bool = True,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        entry_info = entry_data or _read_symbol_json(self.trader_dir / "entry.json", mt5_sym)

        side_raw = str(entry_info.get("side", "")).upper()
        if side_raw not in ("BUY", "SELL"):
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="WAITING",
                summary=f"{mt5_sym}: no active ORB breakout direction yet",
                source=str(entry_info.get("source", "NONE")),
            )

        res = candles_res or self.provider.fetch_candles(mt5_sym, timeframe="15m", count=45, fallback_candles=fallback_candles)
        candles = res.candles if res.ok else []
        entry_price = float(entry_info.get("price") or (candles[-1]["close"] if candles else 0.0))
        if entry_price <= 0:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="NO_DATA",
                summary=f"{mt5_sym}: missing entry price",
                source=res.source,
            )

        is_gold = canonical_asset(mt5_sym) == "GOLD"
        atr = float(entry_info.get("atr") or (_compute_atr(candles, 14) if candles else 0.0))
        atr = max(atr, 1.50 if is_gold else entry_price * 0.002)
        or_mid = float(entry_info.get("or_mid") or entry_price)

        min_sl = max(1.2 * atr, 2.00 if is_gold else entry_price * 0.0015)
        max_sl = 5.50 if is_gold else entry_price * 0.012

        if side_raw == "BUY":
            raw_dist = max(entry_price - or_mid, min_sl)
            sl_dist = min(raw_dist, max_sl)
            sl_price = round(entry_price - sl_dist, 2)
            tp_price = round(entry_price + (rr_mult * sl_dist), 2)
        else:
            raw_dist = max(or_mid - entry_price, min_sl)
            sl_dist = min(raw_dist, max_sl)
            sl_price = round(entry_price + sl_dist, 2)
            tp_price = round(entry_price - (rr_mult * sl_dist), 2)

        plan_dict = {
            "created_by": "day_trader_skill_4_exit",
            "symbol": mt5_sym,
            "yahoo_symbol": resolve_yahoo_symbol(mt5_sym),
            "side": side_raw.lower(),
            "entry": round(entry_price, 2),
            "stop": sl_price,
            "target": tp_price,
            "sl_distance": round(sl_dist, 2),
            "rr": rr_mult,
            "atr": round(atr, 4),
            "or_high": float(entry_info.get("or_high", entry_price)),
            "or_low": float(entry_info.get("or_low", entry_price)),
            "session": str(entry_info.get("session", "")),
            "source": str(entry_info.get("source") or res.source),
            "updated_at": time.time(),
        }
        if write_files:
            _write_json(self.trader_dir / "plan.json", plan_dict)

        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS",
            summary=f"{mt5_sym} {side_raw} E:{entry_price:.2f} SL:{sl_price:.2f} TP:{tp_price:.2f} ({rr_mult:.1f}R)",
            source=plan_dict["source"],
            data=plan_dict,
        )


# =====================================================================
# Skill 5: Fast Monte Carlo Time Machine (With Proxy Return Fallback)
# =====================================================================
class TimeMachineSkill(BaseSkill):
    skill_id = 5
    key = "timemachine"
    name = "5. Time Machine (Sim)"

    def run(
        self,
        symbol: str,
        plan_data: Optional[Dict[str, Any]] = None,
        candles_res: Optional[CandleFetchResult] = None,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
        replays: int = 500,
        seed: int = 42,
        write_files: bool = True,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        plan = plan_data or _read_symbol_json(self.trader_dir / "plan.json", mt5_sym)

        side = str(plan.get("side", "")).upper()
        entry = float(plan.get("entry") or 0.0)
        stop = float(plan.get("stop") or 0.0)
        target = float(plan.get("target") or 0.0)
        if side not in ("BUY", "SELL") or entry <= 0 or stop <= 0 or target <= 0:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="WAITING",
                summary=f"{mt5_sym}: no active plan.json for simulation",
                source="NONE",
            )

        # Even if direct Gold/BTC feed was blocked, percentage returns can safely fall back to ETF proxy!
        res = candles_res if (candles_res and len(candles_res.candles) >= 12) else self.provider.fetch_candles(
            mt5_sym, timeframe="15m", count=60, fallback_candles=fallback_candles, allow_proxy_etf=True
        )
        returns = []
        for c in res.candles[-45:]:
            o = float(c["open"])
            cl = float(c["close"])
            if o > 0:
                returns.append((cl - o) / o)

        if len(returns) < 8:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="NO_DATA",
                summary=f"{mt5_sym}: insufficient return pool for Monte Carlo",
                source=res.source,
            )

        rng = random.Random(seed)
        wins = 0
        losses = 0
        neither = 0
        green_neither = 0
        r_mult = abs(target - entry) / max(abs(entry - stop), 1e-6)
        r_sum = 0.0

        for _ in range(replays):
            p = entry
            hit = False
            for _step in range(32):  # up to 8 hours on 15m bars
                p = p * (1.0 + rng.choice(returns))
                if side == "BUY":
                    if p <= stop:
                        losses += 1
                        r_sum -= 1.0
                        hit = True
                        break
                    if p >= target:
                        wins += 1
                        r_sum += r_mult
                        hit = True
                        break
                else:
                    if p >= stop:
                        losses += 1
                        r_sum -= 1.0
                        hit = True
                        break
                    if p <= target:
                        wins += 1
                        r_sum += r_mult
                        hit = True
                        break
            if not hit:
                neither += 1
                if side == "BUY":
                    r_end = (p - entry) / max(abs(entry - stop), 1e-6)
                else:
                    r_end = (entry - p) / max(abs(stop - entry), 1e-6)
                r_sum += r_end
                if r_end > 0:
                    green_neither += 1

        decided = wins + losses
        p_target = round(wins / decided, 3) if decided > 0 else 0.50
        p_stop = round(losses / replays, 3)
        p_target_all = round(wins / replays, 3)
        p_neither = round(neither / replays, 3)
        p_green = round((wins + green_neither) / replays, 3)
        exp_r = round(r_sum / replays, 3)

        tm_payload = {
            "symbol": mt5_sym,
            "replays": replays,
            "source": res.source,
            "is_proxy_scale": res.is_proxy_scale,
            "monte_carlo": {
                "p_target": p_target,
                "p_target_all": p_target_all,
                "p_stop": p_stop,
                "p_neither": p_neither,
                "p_green": p_green,
                "decided": decided,
                "expected_r": exp_r,
            },
        }
        if write_files:
            _write_json(self.trader_dir / "timemachine.json", tm_payload)
            if plan_data is not None:
                plan_data["p_target"] = p_target
                plan_data["p_green"] = p_green
                plan_data["expected_r"] = exp_r

        eff_ok = (p_target >= 0.38 if decided >= 20 else p_green >= 0.45) and exp_r >= 0.0
        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS" if eff_ok else "CAUTION",
            summary=(
                f"{mt5_sym} {side}: Target={p_target*100:.1f}% (Green={p_green*100:.1f}%) | "
                f"ExpR={exp_r:+.2f}R ({replays} paths, {res.source})"
            ),
            source=res.source,
            data=tm_payload,
        )


# =====================================================================
# Skill 6: MT5-Compatible Budget & Lot Sizer
# =====================================================================
class BudgetSizerSkill(BaseSkill):
    skill_id = 6
    key = "budget"
    name = "6. Budget Sizer"

    def run(
        self,
        symbol: str,
        plan_data: Optional[Dict[str, Any]] = None,
        account_balance: float = 500.0,
        fixed_lot_size: Optional[float] = None,
        risk_pct: float = 1.8,
        write_files: bool = True,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        plan = plan_data or _read_symbol_json(self.trader_dir / "plan.json", mt5_sym)
        cfg = _read_json(self.trader_dir / "config.json", {"max_loss_per_trade": 10.0, "min_rr": 1.5})

        side = str(plan.get("side", "")).upper()
        entry = float(plan.get("entry") or 0.0)
        stop = float(plan.get("stop") or 0.0)
        target = float(plan.get("target") or 0.0)
        if side not in ("BUY", "SELL") or entry <= 0 or stop <= 0 or target <= 0:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="WAITING",
                summary=f"{mt5_sym}: waiting for exit plan to size MT5 lot",
                source="LOCAL_CONFIG",
            )

        is_gold = canonical_asset(mt5_sym) == "GOLD"
        contract_size = 100.0 if is_gold else 1.0
        sl_dist = abs(entry - stop)
        tp_dist = abs(target - entry)
        rr = round(tp_dist / max(sl_dist, 1e-6), 2)

        if fixed_lot_size and fixed_lot_size > 0:
            lot = round(fixed_lot_size, 2)
        else:
            max_loss_cfg = float(cfg.get("max_loss_per_trade", 10.0) or 10.0)
            risk_usd = min(max_loss_cfg, account_balance * (risk_pct / 100.0))
            loss_per_lot = sl_dist * contract_size
            raw_lot = math.floor((risk_usd / max(loss_per_lot, 1e-6)) * 100.0 + 1e-9) / 100.0
            lot = max(0.01, raw_lot)
            lot = min(lot, 2.0 if is_gold else 0.5)

        est_max_loss = round(lot * sl_dist * contract_size, 2)
        order_payload = {
            "created_by": "day_trader_skill_6_budget",
            "symbol": mt5_sym,
            "side": side.lower(),
            "lot_size": lot,
            "entry": round(entry, 2),
            "stop": round(stop, 2),
            "target": round(target, 2),
            "rr": rr,
            "est_max_loss_usd": est_max_loss,
            "contract_size": contract_size,
        }
        if write_files:
            _write_json(self.trader_dir / "orders.json", {"orders": [order_payload], "updated_at": time.time()})

        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS",
            summary=f"{mt5_sym} {side}: {lot:.2f} lot | MaxLoss=${est_max_loss:.2f} | R:R={rr:.2f}",
            source="LOCAL_CONFIG",
            data=order_payload,
        )


# =====================================================================
# Skill 7: MT5 Gold & Crypto Risk Check (PASS / BLOCK)
# =====================================================================
class RiskCheckSkill(BaseSkill):
    skill_id = 7
    key = "risk"
    name = "7. Risk Check (PASS/BLOCK)"

    def run(
        self,
        symbol: str,
        order_data: Optional[Dict[str, Any]] = None,
        timemachine_data: Optional[Dict[str, Any]] = None,
        news_result: Optional[SkillResult] = None,
        scanner_result: Optional[SkillResult] = None,
        analyst_result: Optional[SkillResult] = None,
        flow_result: Optional[SkillResult] = None,
        min_p_target: float = 0.40,
        block_on_high_impact_news: bool = True,
        write_files: bool = True,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        order = order_data if order_data is not None else _read_symbol_json(self.trader_dir / "orders.json", mt5_sym, list_key="orders")

        if not order:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="WAITING",
                summary=f"{mt5_sym}: no sized order in orders.json",
                source="RISK_ENGINE",
            )

        cfg = _read_json(self.trader_dir / "config.json", {"min_rr": 1.5, "max_trades_per_day": 5})
        min_rr = float(cfg.get("min_rr", 1.5) or 1.5)
        side = str(order.get("side", "")).upper()
        entry = float(order.get("entry") or 0.0)
        stop = float(order.get("stop") or 0.0)
        target = float(order.get("target") or 0.0)
        rr = float(order.get("rr") or 0.0)

        reasons: List[str] = []
        if side == "BUY" and not (stop < entry < target):
            reasons.append("invalid BUY geometry (requires stop < entry < target)")
        elif side == "SELL" and not (target < entry < stop):
            reasons.append("invalid SELL geometry (requires target < entry < stop)")
        elif side not in ("BUY", "SELL"):
            reasons.append("missing side BUY/SELL")

        if rr < min_rr:
            reasons.append(f"R:R {rr:.2f} < min_rr {min_rr:.2f}")

        tm = timemachine_data or _read_symbol_json(self.trader_dir / "timemachine.json", mt5_sym)
        mc = tm.get("monte_carlo", tm) if isinstance(tm, dict) else {}
        raw_p = mc.get("p_target")
        p_target = 0.50 if raw_p is None else float(raw_p)
        raw_green = mc.get("p_green")
        p_green = p_target if raw_green is None else float(raw_green)
        decided = int(mc.get("decided", 100) if mc.get("decided") is not None else 100)
        exp_r = float(mc.get("expected_r", 0.0) if mc.get("expected_r") is not None else 0.0)
        eff_odds = p_target if decided >= 20 else p_green
        if eff_odds < min_p_target and exp_r < 0.0:
            reasons.append(f"TimeMachine win odds {eff_odds*100:.1f}% < {min_p_target*100:.0f}% (ExpR {exp_r:+.2f}R)")
        elif eff_odds < min_p_target and decided >= 20 and exp_r < 0.15:
            reasons.append(f"TimeMachine win odds {p_target*100:.1f}% < {min_p_target*100:.0f}%")

        if block_on_high_impact_news and news_result and news_result.status == "CAUTION":
            reasons.append(f"News Guard (#2): {news_result.summary}")

        # Skill #1 (Scanner): block opposing momentum or extreme RSI exhaustion
        if scanner_result and scanner_result.data:
            for hit in scanner_result.data.get("hits", []):
                if resolve_mt5_symbol(str(hit.get("symbol", ""))) != mt5_sym:
                    continue
                setups = set(hit.get("setups") or [])
                rsi_val = float(hit.get("rsi", 50.0) or 50.0)
                if side == "BUY" and ("bearish_momentum" in setups or rsi_val >= 80.0):
                    reasons.append(f"Scanner (#1) conflict for BUY (setups={sorted(setups)}, RSI={rsi_val})")
                elif side == "SELL" and ("bullish_momentum" in setups or rsi_val <= 20.0):
                    reasons.append(f"Scanner (#1) conflict for SELL (setups={sorted(setups)}, RSI={rsi_val})")

        # Skill #10 (Macro & Volatility Analyst): block chop/spike volatility & opposing EMA trend
        if analyst_result and analyst_result.data:
            bias = str(analyst_result.data.get("bias", "NEUTRAL")).upper()
            regime = str(analyst_result.data.get("regime", "NORMAL_VOL")).upper()
            if regime in ("CHOP_LOW_VOL", "SPIKE_HIGH_VOL"):
                reasons.append(f"Macro Volatility (#10) unsafe regime: {regime}")
            if (side == "BUY" and bias == "BEARISH") or (side == "SELL" and bias == "BULLISH"):
                reasons.append(f"Macro Trend (#10) bias={bias} conflicts with {side}")

        # Skill #11 (Institutional Flow & Sweep): block entries directly into opposing liquidity sweep
        if flow_result and flow_result.data:
            flow_bias = str(flow_result.data.get("flow_bias", "NEUTRAL")).upper()
            if side == "BUY" and flow_bias == "BEAR_SWEEP":
                reasons.append("Smart Flow (#11): BEAR_SWEEP rejection blocks BUY")
            elif side == "SELL" and flow_bias == "BULL_SWEEP":
                reasons.append("Smart Flow (#11): BULL_SWEEP rejection blocks SELL")

        verdict = "BLOCK" if reasons else "PASS"
        payload = {
            "symbol": mt5_sym,
            "verdict": verdict,
            "reasons": reasons,
            "p_target": p_target,
            "rr": rr,
            "checked_at": time.time(),
        }
        if write_files:
            _write_json(self.trader_dir / "state" / "risk.json", payload)

        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status=verdict,
            summary=f"{mt5_sym} {side}: {verdict}" + (f" ({'; '.join(reasons)})" if reasons else f" (R:R {rr:.2f}, Odds {p_target*100:.1f}%)"),
            source="RISK_ENGINE",
            data=payload,
        )


# =====================================================================
# Skill 8: MT5 Broker Ticket & Excel-Ready CSV Audit Logger
# =====================================================================
class BrokerTicketSkill(BaseSkill):
    skill_id = 8
    key = "broker"
    name = "8. Broker Ticket"

    def run(
        self,
        symbol: str,
        order_data: Optional[Dict[str, Any]] = None,
        risk_result: Optional[SkillResult] = None,
        skill_snapshot: Optional[Dict[str, Any]] = None,
        write_files: bool = True,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        order = order_data if order_data is not None else _read_symbol_json(self.trader_dir / "orders.json", mt5_sym, list_key="orders")

        if not order:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="WAITING",
                summary=f"{mt5_sym}: no order ticket ready",
                source="MT5_TICKET",
            )

        verdict = risk_result.status if risk_result else _read_symbol_json(self.trader_dir / "state" / "risk.json", mt5_sym).get("verdict", "UNCHECKED")
        block_reasons = "; ".join(risk_result.data.get("reasons", [])) if (risk_result and risk_result.data) else ""
        ticket_rec = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "symbol": mt5_sym,
            "side": str(order.get("side", "")).upper(),
            "lot_size": order.get("lot_size", 0.01),
            "entry": order.get("entry", 0.0),
            "stop": order.get("stop", 0.0),
            "target": order.get("target", 0.0),
            "rr": order.get("rr", 0.0),
            "risk_verdict": verdict,
            "block_reasons": block_reasons,
            "ready_for_mt5": verdict == "PASS",
            "skills": skill_snapshot or {},
        }

        if write_files:
            broker_path = self.trader_dir / "state" / "broker.json"
            existing = _read_json(broker_path, {"tickets": []})
            tickets = list(existing.get("tickets") or [])
            tickets.append(ticket_rec)
            _write_json(broker_path, {"tickets": tickets[-100:], "latest": ticket_rec})

            # Append to Excel-ready UTF-8 BOM CSV log
            csv_path = self.trader_dir / "day_trader_11skills_log.csv"
            self._append_csv(csv_path, ticket_rec)

        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS" if ticket_rec["ready_for_mt5"] else "BLOCK",
            summary=f"{mt5_sym} {ticket_rec['side']} {ticket_rec['lot_size']} lot | Ready={ticket_rec['ready_for_mt5']} ({verdict})",
            source="MT5_TICKET",
            data=ticket_rec,
        )

    @staticmethod
    def _append_csv(path: Path, rec: Dict[str, Any]) -> None:
        _HEADER_16 = [
            "Timestamp_UTC", "Symbol", "Side", "Lot", "Entry", "Stop", "Target",
            "R_R", "Risk_Verdict", "Ready_MT5", "Data_Source", "TimeMachine_WinOdds",
            "Macro_Bias", "Flow_Bias", "News_Status", "Block_Reasons",
        ]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            is_new = not path.exists()
            skills = rec.get("skills") or {}
            row = [
                rec["timestamp"],
                rec["symbol"],
                rec["side"],
                rec["lot_size"],
                rec["entry"],
                rec["stop"],
                rec["target"],
                rec["rr"],
                rec["risk_verdict"],
                rec["ready_for_mt5"],
                skills.get("source", ""),
                skills.get("p_target", ""),
                skills.get("macro_bias", ""),
                skills.get("flow_bias", ""),
                skills.get("news_status", ""),
                rec.get("block_reasons", ""),
            ]
            # Upgrade legacy 15-col header to 16 columns once so Excel columns stay aligned
            if not is_new:
                try:
                    raw_text = path.read_text(encoding="utf-8-sig")
                    first_nl = raw_text.find("\n")
                    first_line = raw_text[:first_nl] if first_nl != -1 else raw_text
                    if "Block_Reasons" not in first_line and "News_Status" in first_line:
                        rest = raw_text[first_nl:] if first_nl != -1 else ""
                        path.write_text(",".join(_HEADER_16) + rest, encoding="utf-8-sig")
                except Exception:
                    pass
            with path.open("a", newline="", encoding="utf-8-sig") as fh:
                writer = csv.writer(fh)
                if is_new:
                    writer.writerow(_HEADER_16)
                writer.writerow(row)
        except Exception:
            pass


# =====================================================================
# Skill 9: 24/7 Global Session Clock & Multi-Venue Price Alert Check
# =====================================================================
class AlertsClockSkill(BaseSkill):
    skill_id = 9
    key = "alerts"
    name = "9. Alerts & Global Clock"

    def run(
        self,
        symbol: str = "XAUUSD",
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
    ) -> SkillResult:
        now_utc = datetime.now(timezone.utc)
        sess_key, _, sess_label = _session_info(now_utc.timestamp())
        london_open = 7 <= now_utc.hour < 16
        ny_open = 13 <= now_utc.hour < 21
        overlap = 13 <= now_utc.hour < 16
        price, src = self.provider.fetch_live_price(symbol, fallback_candles=fallback_candles)
        mt5_sym = resolve_mt5_symbol(symbol)

        session_note = f"{sess_label} (Overlap)" if overlap else f"{sess_label} (London={london_open}, NY={ny_open})"
        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS" if price > 0 else "CAUTION",
            summary=f"{now_utc.strftime('%H:%M UTC')} {session_note} | {mt5_sym}={price:.2f} [{src}]",
            source=src,
            data={"utc_time": now_utc.isoformat(), "session": sess_key, "price": price, "source": src},
        )


# =====================================================================
# Skill 10: Multi-Timeframe Macro & Volatility Analyst
# =====================================================================
class MacroAnalystSkill(BaseSkill):
    skill_id = 10
    key = "analyst"
    name = "10. Macro & Vol Analyst"

    def run(
        self,
        symbol: str = "XAUUSD",
        candles_res: Optional[CandleFetchResult] = None,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        res = candles_res or self.provider.fetch_candles(mt5_sym, timeframe="15m", count=45, fallback_candles=fallback_candles)
        if len(res.candles) < 15:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="NO_DATA",
                summary=f"{mt5_sym}: insufficient bars for macro/volatility analysis",
                source=res.source,
            )

        closes = [c["close"] for c in res.candles]
        ema9 = _compute_ema(closes, 9)
        ema21 = _compute_ema(closes, 21)
        rsi = _compute_rsi(closes, 14)
        atr = _compute_atr(res.candles, 14)
        ranges = [c["high"] - c["low"] for c in res.candles[-20:]]
        avg_range = sum(ranges) / max(len(ranges), 1)
        vol_ratio = round(atr / max(avg_range, 1e-6), 2)

        bias = "BULLISH" if ema9 > ema21 else ("BEARISH" if ema9 < ema21 else "NEUTRAL")
        regime = "CHOP_LOW_VOL" if vol_ratio < 0.65 else ("SPIKE_HIGH_VOL" if vol_ratio > 1.85 else "NORMAL_VOL")

        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS" if regime == "NORMAL_VOL" else "CAUTION",
            summary=f"{mt5_sym}: {bias} (EMA9={ema9:.2f} vs EMA21={ema21:.2f}) | RSI={rsi} | {regime} ({vol_ratio}x)",
            source=res.source,
            data={"bias": bias, "ema9": round(ema9, 2), "ema21": round(ema21, 2), "rsi": rsi, "vol_ratio": vol_ratio, "regime": regime},
        )


# =====================================================================
# Skill 11: Institutional Liquidity Sweep & Volume Spike Tracker
# =====================================================================
class InstitutionalFlowSkill(BaseSkill):
    skill_id = 11
    key = "pelosi"
    name = "11. Smart Flow & Sweep"

    def run(
        self,
        symbol: str = "XAUUSD",
        candles_res: Optional[CandleFetchResult] = None,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
    ) -> SkillResult:
        mt5_sym = resolve_mt5_symbol(symbol)
        res = candles_res or self.provider.fetch_candles(mt5_sym, timeframe="15m", count=35, fallback_candles=fallback_candles)
        if len(res.candles) < 12:
            return SkillResult(
                skill_id=self.skill_id,
                key=self.key,
                name=self.name,
                status="NO_DATA",
                summary=f"{mt5_sym}: insufficient bars for smart-flow sweep check",
                source=res.source,
            )

        recent = res.candles[:-1]
        last = res.candles[-1]
        vols = [float(c.get("volume", 0.0)) for c in recent[-20:]]
        avg_vol = sum(vols) / max(len(vols), 1)
        vol_ratio = round(float(last.get("volume", 0.0)) / avg_vol, 2) if avg_vol > 0 else 1.0

        prev_high = max(c["high"] for c in recent[-12:])
        prev_low = min(c["low"] for c in recent[-12:])
        bull_sweep = last["low"] < prev_low and last["close"] > prev_low
        bear_sweep = last["high"] > prev_high and last["close"] < prev_high

        flow_bias = "BULL_SWEEP" if bull_sweep else ("BEAR_SWEEP" if bear_sweep else "NEUTRAL")
        return SkillResult(
            skill_id=self.skill_id,
            key=self.key,
            name=self.name,
            status="PASS",
            summary=f"{mt5_sym}: Flow={flow_bias} | VolRatio={vol_ratio:.2f}x",
            source=res.source,
            data={"flow_bias": flow_bias, "vol_ratio": vol_ratio, "prev_high": round(prev_high, 2), "prev_low": round(prev_low, 2)},
        )


# =====================================================================
# Coordinator: Runs all 11 skills independently or as an isolated pipeline
# =====================================================================
class DayTraderSkillSuite:
    """
    Holds all 11 separated Day-Trader skill instances and runs them cleanly
    without touching the Main Strategy or TradingBrain's core internals.
    """

    def __init__(self, provider: MultiSourceCandleProvider, trader_dir: Optional[Path] = None):
        self.provider = provider
        self.trader_dir = trader_dir or (Path.cwd() / "trader")
        self.scanner = ScannerSkill(provider, self.trader_dir)
        self.news = NewsSkill(provider, self.trader_dir)
        self.entry = EntryTimerSkill(provider, self.trader_dir)
        self.exit = ExitPlannerSkill(provider, self.trader_dir)
        self.timemachine = TimeMachineSkill(provider, self.trader_dir)
        self.budget = BudgetSizerSkill(provider, self.trader_dir)
        self.risk = RiskCheckSkill(provider, self.trader_dir)
        self.broker = BrokerTicketSkill(provider, self.trader_dir)
        self.alerts = AlertsClockSkill(provider, self.trader_dir)
        self.analyst = MacroAnalystSkill(provider, self.trader_dir)
        self.flow = InstitutionalFlowSkill(provider, self.trader_dir)
        self.latest_results: Dict[str, Dict[str, Dict[str, Any]]] = {}

    def run_single(
        self,
        key: str,
        symbol: str,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
        replays: int = 2000,
    ) -> SkillResult:
        """Run exactly one of the 11 skills on demand."""
        mt5_sym = resolve_mt5_symbol(symbol)
        if key == "scanner":
            fb_map = {mt5_sym: fallback_candles} if fallback_candles else None
            return self.scanner.run(
                symbols=[mt5_sym, "BTCUSD" if mt5_sym == "XAUUSD" else "XAUUSD"],
                fallback_map=fb_map,
            )
        if key == "news":
            return self.news.run(mt5_sym)
        if key == "entry":
            return self.entry.run(mt5_sym, fallback_candles=fallback_candles)
        if key == "exit":
            return self.exit.run(mt5_sym, fallback_candles=fallback_candles)
        if key == "timemachine":
            return self.timemachine.run(mt5_sym, fallback_candles=fallback_candles, replays=replays)
        if key == "budget":
            return self.budget.run(mt5_sym)
        if key == "risk":
            return self.risk.run(mt5_sym)
        if key == "broker":
            return self.broker.run(mt5_sym)
        if key == "alerts":
            return self.alerts.run(mt5_sym, fallback_candles=fallback_candles)
        if key == "analyst":
            return self.analyst.run(mt5_sym, fallback_candles=fallback_candles)
        if key == "pelosi":
            return self.flow.run(mt5_sym, fallback_candles=fallback_candles)
        return SkillResult(0, key, key, "INFO", f"Unknown skill key: {key}")

    def evaluate_pipeline(
        self,
        symbol: str,
        candles_res: CandleFetchResult,
        account_balance: float = 500.0,
        fixed_lot_size: Optional[float] = None,
        risk_pct: float = 1.8,
        replays: int = 500,
        min_p_target: float = 0.40,
        write_files: bool = True,
        run_news_check: bool = True,
        block_on_high_impact_news: bool = True,
    ) -> Dict[str, Any]:
        """
        Execute the separated 11-skill evaluation for one asset (e.g. XAUUSD or BTCUSD).
        Returns full per-skill results + 'approved' plan dict when all entry/risk gates pass.
        """
        mt5_sym = resolve_mt5_symbol(symbol)
        r_scan = self.scanner.run(
            symbols=[mt5_sym],
            write_files=False,
            fallback_map={mt5_sym: candles_res.candles},
            candles_res_map={mt5_sym: candles_res},
        )
        r_news = self.news.run(mt5_sym) if run_news_check else SkillResult(
            2, "news", self.news.name, "INFO", "Cached/skipped in fast poll", source="YAHOO_RSS"
        )
        now_utc = datetime.now(timezone.utc)
        sess_key, _, sess_label = _session_info(now_utc.timestamp())
        last_px = round(float(candles_res.candles[-1]["close"]), 2) if candles_res.candles else 0.0
        r_alerts = SkillResult(
            9,
            "alerts",
            self.alerts.name,
            "PASS" if last_px > 0 else "CAUTION",
            f"{now_utc.strftime('%H:%M UTC')} {sess_label} | {mt5_sym}={last_px:.2f} [{candles_res.source}]",
            source=candles_res.source,
            data={"utc_time": now_utc.isoformat(), "session": sess_key, "price": last_px, "source": candles_res.source},
        )
        r_analyst = self.analyst.run(mt5_sym, candles_res=candles_res)
        r_flow = self.flow.run(mt5_sym, candles_res=candles_res)
        r_entry = self.entry.run(mt5_sym, candles_res=candles_res, write_files=write_files)

        results: Dict[str, SkillResult] = {
            "scanner": r_scan,
            "news": r_news,
            "entry": r_entry,
            "alerts": r_alerts,
            "analyst": r_analyst,
            "pelosi": r_flow,
        }

        approved_plan: Optional[Dict[str, Any]] = None
        if r_entry.status == "TRIGGERED":
            # Volatility-aware Triple-Barrier horizon target: in quiet low-vol regimes (0.65..0.80x),
            # scale from 2.5R -> 2.0R so TimeMachine paths reach target without timing out in p_neither.
            vol_r = float((r_analyst.data or {}).get("vol_ratio", 1.0) or 1.0)
            adaptive_rr = 2.0 if (0.65 <= vol_r < 0.80) else 2.5
            r_exit = self.exit.run(mt5_sym, entry_data=r_entry.data, candles_res=candles_res, rr_mult=adaptive_rr, write_files=write_files)
            results["exit"] = r_exit
            if r_exit.status == "PASS":
                r_tm = self.timemachine.run(
                    mt5_sym, plan_data=r_exit.data, candles_res=candles_res, replays=replays, write_files=write_files
                )
                r_budget = self.budget.run(
                    mt5_sym,
                    plan_data=r_exit.data,
                    account_balance=account_balance,
                    fixed_lot_size=fixed_lot_size,
                    risk_pct=risk_pct,
                    write_files=write_files,
                )
                r_risk = self.risk.run(
                    mt5_sym,
                    order_data=r_budget.data,
                    timemachine_data=r_tm.data,
                    news_result=r_news,
                    scanner_result=r_scan,
                    analyst_result=r_analyst,
                    flow_result=r_flow,
                    min_p_target=min_p_target,
                    block_on_high_impact_news=block_on_high_impact_news,
                    write_files=write_files,
                )
                snapshot = {
                    "source": candles_res.source,
                    "p_target": r_tm.data.get("monte_carlo", {}).get("p_target", 0.0),
                    "macro_bias": r_analyst.data.get("bias", "NEUTRAL"),
                    "flow_bias": r_flow.data.get("flow_bias", "NEUTRAL"),
                    "news_status": r_news.status,
                }
                r_broker = self.broker.run(
                    mt5_sym, order_data=r_budget.data, risk_result=r_risk, skill_snapshot=snapshot, write_files=write_files
                )
                results["timemachine"] = r_tm
                results["budget"] = r_budget
                results["risk"] = r_risk
                results["broker"] = r_broker

                if r_risk.status == "PASS" and r_broker.status == "PASS":
                    approved_plan = dict(r_exit.data)
                    approved_plan["lot_size"] = r_budget.data.get("lot_size", 0.01)
                    approved_plan["p_target"] = snapshot["p_target"]
                    approved_plan["macro_bias"] = snapshot["macro_bias"]
                    approved_plan["flow_bias"] = snapshot["flow_bias"]
        else:
            for k, sk in (("exit", self.exit), ("timemachine", self.timemachine), ("budget", self.budget), ("risk", self.risk), ("broker", self.broker)):
                results[k] = SkillResult(sk.skill_id, k, sk.name, "WAITING", f"{mt5_sym}: waiting for ORB breakout", source=candles_res.source)

        serialized = {k: v.to_dict() for k, v in sorted(results.items(), key=lambda kv: kv[1].skill_id)}
        self.latest_results[mt5_sym] = serialized
        return {
            "symbol": mt5_sym,
            "source": candles_res.source,
            "skills": serialized,
            "approved_plan": approved_plan,
        }
