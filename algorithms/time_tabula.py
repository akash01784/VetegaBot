"""
Time Tabula Engine — Pre-Planned Institutional Market Roadmap & Post-Entry Behavior Watchdog.

Unlike pure Monte Carlo forward simulation (Time Machine), Time Tabula maps:
1. Pre-Armed Buy & Sell Roadmap Zones ahead of current price (before market arrives),
   fusing Coinbase resting Big Orders, Live Chart Swing S/R Levels, Liquidation Clusters,
   and Historical Zone Behavior Recall.
2. Explicit If-Then Behavioral Playbooks per zone:
   - What order-flow / absorption / candle behaviors confirm the move in OUR direction (EXECUTE)
   - What adverse behaviors warn of trap/breakout AGAINST us (ABORT / HOLD)
3. Continuous Post-Entry Movement Watchdog:
   Evaluates active open trades tick-by-tick for favorable vs adverse thesis shifts and
   recommends defense tightening (LOCK_TIGHT_DEFENSE) or early exit (EARLY_DEFENSIVE_EXIT)
   before full Stop-Loss hits.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from data.order_book import OrderBook

logger = logging.getLogger("VetegaBot.TimeTabula")


def _asset_family(symbol: str) -> str:
    up = (symbol or "").upper()
    if "XAU" in up or "GOLD" in up or "PAXG" in up or "GC=F" in up:
        return "GOLD"
    if "BTC" in up:
        return "BTC"
    return up or "UNKNOWN"


def compute_cross_venue_offset(src_mid: float, target_mid: float) -> float:
    """Return cross-venue basis offset (target_mid - src_mid) for tokenized/spot vs broker CFD."""
    if src_mid <= 0 or target_mid <= 0:
        return 0.0
    diff = target_mid - src_mid
    if max(2.0, src_mid * 0.001) <= abs(diff) <= (src_mid * 0.05):
        return diff
    return 0.0


def rebase_roadmap_payload(rm_dict: Dict[str, Any], target_mid: float) -> Dict[str, Any]:
    """Translate serialized TimeTabula roadmap prices onto target_mid scale when cross-venue basis differs."""
    if not isinstance(rm_dict, dict) or target_mid <= 0:
        return rm_dict
    src_mid = float(rm_dict.get("mid_price", 0.0) or 0.0)
    offset = compute_cross_venue_offset(src_mid, target_mid)
    if offset == 0.0:
        return rm_dict

    out = dict(rm_dict)
    out["mid_price"] = round(src_mid + offset, 2)
    if float(out.get("vwap", 0.0) or 0.0) > 0:
        out["vwap"] = round(float(out["vwap"]) + offset, 2)

    for key in ("buy_zones", "sell_zones"):
        zones = out.get(key)
        if isinstance(zones, list):
            shifted_zones = []
            for z in zones:
                if not isinstance(z, dict):
                    shifted_zones.append(z)
                    continue
                zc = dict(z)
                for pf in ("target_price", "zone_low", "zone_high", "planned_sl", "planned_tp"):
                    v = float(zc.get(pf, 0.0) or 0.0)
                    if v > 0:
                        zc[pf] = round(v + offset, 2)
                shifted_zones.append(zc)
            out[key] = shifted_zones

    pe = out.get("post_entry")
    if isinstance(pe, dict):
        pec = dict(pe)
        for pf in ("current_price", "suggested_sl"):
            v = pec.get(pf)
            if v is not None and float(v) > 0:
                pec[pf] = round(float(v) + offset, 2)
        out["post_entry"] = pec
    return out


def _step_for_asset(asset: str, price: float, atr: float) -> float:
    if asset == "GOLD":
        return 5.0
    if asset == "BTC":
        return 250.0
    return max(atr * 0.75, price * 0.0025, 0.01)


@dataclass
class ZoneMemoryRecord:
    """Historical reaction & behavior memory stored for a structural price neighborhood."""

    zone_key: str
    asset: str
    center_price: float
    bin_width: float
    visit_count: int = 0
    buy_wins: int = 0
    buy_losses: int = 0
    sell_wins: int = 0
    sell_losses: int = 0
    winning_behaviors: Dict[str, int] = field(default_factory=dict)
    failing_behaviors: Dict[str, int] = field(default_factory=dict)
    last_visit_ts: float = 0.0
    last_outcome: str = ""

    def favor_probability(self, side: str) -> float:
        act = side.upper()
        w = self.buy_wins if act == "BUY" else self.sell_wins
        l = self.buy_losses if act == "BUY" else self.sell_losses
        return round((w + 1.5) / (w + l + 3.0), 4)

    def side_visits(self, side: str) -> int:
        act = side.upper()
        return (self.buy_wins + self.buy_losses) if act == "BUY" else (self.sell_wins + self.sell_losses)

    def top_winning_tags(self, limit: int = 3) -> List[str]:
        items = sorted(self.winning_behaviors.items(), key=lambda kv: kv[1], reverse=True)
        return [k for k, v in items[:limit] if v > 0]

    def top_failing_tags(self, limit: int = 3) -> List[str]:
        items = sorted(self.failing_behaviors.items(), key=lambda kv: kv[1], reverse=True)
        return [k for k, v in items[:limit] if v > 0]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "zone_key": self.zone_key,
            "asset": self.asset,
            "center_price": self.center_price,
            "bin_width": self.bin_width,
            "visit_count": self.visit_count,
            "buy_wins": self.buy_wins,
            "buy_losses": self.buy_losses,
            "sell_wins": self.sell_wins,
            "sell_losses": self.sell_losses,
            "winning_behaviors": dict(self.winning_behaviors),
            "failing_behaviors": dict(self.failing_behaviors),
            "last_visit_ts": self.last_visit_ts,
            "last_outcome": self.last_outcome,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ZoneMemoryRecord:
        return cls(
            zone_key=str(data.get("zone_key", "")),
            asset=str(data.get("asset", "UNKNOWN")),
            center_price=float(data.get("center_price", 0.0)),
            bin_width=float(data.get("bin_width", 5.0)),
            visit_count=int(data.get("visit_count", 0)),
            buy_wins=int(data.get("buy_wins", 0)),
            buy_losses=int(data.get("buy_losses", 0)),
            sell_wins=int(data.get("sell_wins", 0)),
            sell_losses=int(data.get("sell_losses", 0)),
            winning_behaviors={str(k): int(v) for k, v in (data.get("winning_behaviors") or {}).items()},
            failing_behaviors={str(k): int(v) for k, v in (data.get("failing_behaviors") or {}).items()},
            last_visit_ts=float(data.get("last_visit_ts", 0.0)),
            last_outcome=str(data.get("last_outcome", "")),
        )


@dataclass
class TabulaZonePlan:
    """A pre-planned future Buy/Sell entry zone with explicit favor & adverse rules."""

    zone_id: str
    symbol: str
    mt5_symbol: str
    asset: str
    side: str  # "BUY" or "SELL"
    target_price: float
    zone_low: float
    zone_high: float
    distance_usd: float
    distance_atr: float
    status: str = "WAITING"  # WAITING, APPROACHING, ARRIVED, TRIGGERED, ABORTED_ADVERSE, COOLDOWN
    sources: List[str] = field(default_factory=list)
    coinbase_order_usd: float = 0.0
    z_score: float = 0.0
    chart_touches: int = 0
    chart_bounce_rate: float = 0.5
    memory_visits: int = 0
    memory_favor_prob: float = 0.5
    combined_confidence: float = 0.5
    planned_sl: float = 0.0
    planned_tp: float = 0.0
    planned_rr: float = 2.5
    expected_r: float = 0.0
    in_favor_rules: List[str] = field(default_factory=list)
    against_us_rules: List[str] = field(default_factory=list)
    behavior_score: float = 0.0
    matched_favor: List[str] = field(default_factory=list)
    matched_adverse: List[str] = field(default_factory=list)
    arrival_verdict: str = "WAITING"  # WAITING, EXECUTE, ABORT_ADVERSE, HOLD_WAIT

    def to_dict(self) -> Dict[str, Any]:
        return {
            "zone_id": self.zone_id,
            "symbol": self.symbol,
            "mt5_symbol": self.mt5_symbol,
            "asset": self.asset,
            "side": self.side,
            "target_price": round(self.target_price, 2),
            "zone_low": round(self.zone_low, 2),
            "zone_high": round(self.zone_high, 2),
            "distance_usd": round(self.distance_usd, 2),
            "distance_atr": round(self.distance_atr, 2),
            "status": self.status,
            "sources": list(self.sources),
            "coinbase_order_usd": round(self.coinbase_order_usd, 0),
            "z_score": round(self.z_score, 2),
            "chart_touches": self.chart_touches,
            "chart_bounce_rate": round(self.chart_bounce_rate, 3),
            "memory_visits": self.memory_visits,
            "memory_favor_prob": round(self.memory_favor_prob, 3),
            "combined_confidence": round(self.combined_confidence, 3),
            "planned_sl": round(self.planned_sl, 2),
            "planned_tp": round(self.planned_tp, 2),
            "planned_rr": round(self.planned_rr, 2),
            "expected_r": round(self.expected_r, 3),
            "in_favor_rules": list(self.in_favor_rules),
            "against_us_rules": list(self.against_us_rules),
            "behavior_score": round(self.behavior_score, 3),
            "matched_favor": list(self.matched_favor),
            "matched_adverse": list(self.matched_adverse),
            "arrival_verdict": self.arrival_verdict,
        }


@dataclass
class TabulaPostEntryState:
    """Continuous post-entry behavioral thesis assessment for an active trade."""

    ticket: int
    symbol: str
    action: str
    entry_price: float
    current_price: float
    pnl_atr: float
    thesis_score: float
    adverse_streak: int
    in_favor_reasons: List[str] = field(default_factory=list)
    against_us_reasons: List[str] = field(default_factory=list)
    recommended_action: str = "HOLD_FAVORABLE"  # HOLD_FAVORABLE, MONITOR_NEUTRAL, LOCK_TIGHT_DEFENSE, EARLY_DEFENSIVE_EXIT
    suggested_sl: Optional[float] = None
    rationale: str = ""
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ticket": self.ticket,
            "symbol": self.symbol,
            "action": self.action,
            "entry_price": round(self.entry_price, 2),
            "current_price": round(self.current_price, 2),
            "pnl_atr": round(self.pnl_atr, 2),
            "thesis_score": round(self.thesis_score, 3),
            "adverse_streak": self.adverse_streak,
            "in_favor_reasons": list(self.in_favor_reasons),
            "against_us_reasons": list(self.against_us_reasons),
            "recommended_action": self.recommended_action,
            "suggested_sl": round(self.suggested_sl, 2) if self.suggested_sl is not None else None,
            "rationale": self.rationale,
            "updated_at": self.updated_at,
        }


@dataclass
class MarketRoadmap:
    """Complete pre-planned Buy & Sell roadmap plus post-entry watchdog state."""

    asset: str
    symbol: str
    mt5_symbol: str
    mid_price: float
    atr: float
    vwap: float = 0.0
    trend_direction: str = "NEUTRAL"
    buy_zones: List[TabulaZonePlan] = field(default_factory=list)
    sell_zones: List[TabulaZonePlan] = field(default_factory=list)
    post_entry: Optional[TabulaPostEntryState] = None
    active_alerts: List[str] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "asset": self.asset,
            "symbol": self.symbol,
            "mt5_symbol": self.mt5_symbol,
            "mid_price": round(self.mid_price, 2),
            "atr": round(self.atr, 2),
            "vwap": round(self.vwap, 2),
            "trend_direction": self.trend_direction,
            "buy_zones": [z.to_dict() for z in self.buy_zones],
            "sell_zones": [z.to_dict() for z in self.sell_zones],
            "post_entry": self.post_entry.to_dict() if self.post_entry else None,
            "active_alerts": list(self.active_alerts),
            "updated_at": self.updated_at,
        }


class TimeTabulaEngine:
    """
    Maintains persistent zone memory, constructs forward Buy/Sell Roadmaps from
    Coinbase Big Orders + Chart History + Liquidation Clusters, validates arrival
    behavior, and guards open trades continuously against thesis breakdown.
    """

    def __init__(self, storage_path: Optional[Union[str, Path]] = None):
        self.storage_path: Optional[Path] = Path(storage_path) if storage_path else None
        self.zone_memory: Dict[str, ZoneMemoryRecord] = {}
        self.roadmaps: Dict[str, MarketRoadmap] = {}
        self._zone_cooldowns: Dict[str, float] = {}
        self._adverse_streaks: Dict[int, int] = {}
        self._last_defense_sl_ts: Dict[int, float] = {}
        self._last_adverse_first_ts: Dict[int, float] = {}
        self._basis_cache: Dict[str, float] = {}
        self._dirty_updates: int = 0
        self.load_memory()

    # ------------------------------------------------------------------
    # Persistence & Zone Memory
    # ------------------------------------------------------------------
    def _bin_key(self, symbol: str, price: float, atr: float) -> Tuple[str, str, float, float]:
        asset = _asset_family(symbol)
        step = _step_for_asset(asset, price, atr)
        center = round(round(price / step) * step, 4)
        return f"{asset}:{center:.2f}", asset, center, step

    def load_memory(self) -> None:
        if not self.storage_path or not self.storage_path.exists():
            return
        try:
            raw = json.loads(self.storage_path.read_text(encoding="utf-8"))
            zm = raw.get("zone_memory", {})
            if isinstance(zm, dict):
                self.zone_memory = {k: ZoneMemoryRecord.from_dict(v) for k, v in zm.items() if isinstance(v, dict)}
        except Exception as e:
            logger.debug(f"TimeTabula load_memory skipped: {e}")

    def save_memory(self) -> None:
        if not self.storage_path:
            return
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "updated_at": time.time(),
                "zone_memory": {k: rec.to_dict() for k, rec in self.zone_memory.items()},
            }
            tmp = self.storage_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.storage_path)
        except Exception as e:
            logger.debug(f"TimeTabula save_memory skipped: {e}")

    def record_zone_outcome(
        self,
        symbol: str,
        price: float,
        side: str,
        won: bool,
        atr: float = 0.0,
        behaviors: Optional[List[str]] = None,
        outcome_label: str = "",
        save: bool = True,
    ) -> ZoneMemoryRecord:
        """Record real trade or trap outcome at a price zone into persistent Brain recall."""
        key, asset, center, step = self._bin_key(symbol, price, atr)
        rec = self.zone_memory.get(key) or ZoneMemoryRecord(
            zone_key=key,
            asset=asset,
            center_price=center,
            bin_width=step,
        )
        act = side.upper()
        rec.visit_count += 1
        rec.last_visit_ts = time.time()
        rec.last_outcome = outcome_label or ("WIN" if won else "LOSS")

        if act == "BUY":
            if won:
                rec.buy_wins += 1
            else:
                rec.buy_losses += 1
        else:
            if won:
                rec.sell_wins += 1
            else:
                rec.sell_losses += 1

        target_map = rec.winning_behaviors if won else rec.failing_behaviors
        for tag in behaviors or []:
            if tag:
                target_map[tag] = target_map.get(tag, 0) + 1

        self.zone_memory[key] = rec
        if save:
            self.save_memory()
        return rec

    # ------------------------------------------------------------------
    # Historical Chart Level Behavior Analysis
    # ------------------------------------------------------------------
    @staticmethod
    def analyze_chart_level_behavior(
        candles: List[Dict[str, Any]],
        level_price: float,
        side: str,
        atr: float,
    ) -> Tuple[int, float, List[str], List[str]]:
        """
        Inspect prior chart candles to measure how price behaved on previous visits to `level_price`.
        Returns (touches, favor_rate, winning_tags, failing_tags).
        """
        if not candles or len(candles) < 8 or level_price <= 0 or atr <= 0:
            return 0, 0.5, [], []

        act = side.upper()
        tol = max(0.55 * atr, level_price * 0.0006)
        vols = [float(c.get("volume", c.get("tick_volume", 0.0)) or 0.0) for c in candles]
        avg_vol = (sum(vols) / len(vols)) if vols else 0.0

        touches = 0
        favor_count = 0
        win_tags: Dict[str, int] = {}
        fail_tags: Dict[str, int] = {}
        last_touch_idx = -10

        # Stop 4 bars before present so every touch has an observable forward resolution
        limit_idx = max(0, len(candles) - 4)
        for i in range(limit_idx):
            if (i - last_touch_idx) < 4:
                continue
            bar = candles[i]
            h = float(bar.get("high", 0.0))
            l = float(bar.get("low", 0.0))
            o = float(bar.get("open", 0.0))
            cl = float(bar.get("close", 0.0))
            vol = float(bar.get("volume", bar.get("tick_volume", 0.0)) or 0.0)
            bar_rng = max(h - l, 1e-9)

            if act == "BUY":
                touched = l <= (level_price + tol) and h >= (level_price - tol * 1.5)
            else:
                touched = h >= (level_price - tol) and l <= (level_price + tol * 1.5)
            if not touched:
                continue

            last_touch_idx = i
            touches += 1

            # Evaluate forward path over next 1..6 bars
            fwd_end = min(len(candles), i + 7)
            fwd = candles[i + 1 : fwd_end]
            max_fwd_h = max(float(x.get("high", cl)) for x in fwd) if fwd else cl
            min_fwd_l = min(float(x.get("low", cl)) for x in fwd) if fwd else cl

            if act == "BUY":
                favor_move = max_fwd_h - level_price
                adverse_move = level_price - min_fwd_l
                lower_wick = max(0.0, min(o, cl) - l) / bar_rng
                won_touch = favor_move >= (0.75 * atr) and (favor_move > adverse_move * 1.1 or adverse_move < 0.55 * atr)
                if won_touch:
                    favor_count += 1
                    if lower_wick >= 0.30:
                        win_tags["REJECTION_WICK"] = win_tags.get("REJECTION_WICK", 0) + 1
                    if cl >= o:
                        win_tags["BULLISH_CLOSE"] = win_tags.get("BULLISH_CLOSE", 0) + 1
                    if avg_vol > 0 and vol >= 1.2 * avg_vol:
                        win_tags["VOLUME_ABSORPTION"] = win_tags.get("VOLUME_ABSORPTION", 0) + 1
                else:
                    if cl < (level_price - 0.35 * atr):
                        fail_tags["FULL_BODY_BREAKDOWN"] = fail_tags.get("FULL_BODY_BREAKDOWN", 0) + 1
                    if cl < o:
                        fail_tags["SELL_PRESSURE_CLOSE"] = fail_tags.get("SELL_PRESSURE_CLOSE", 0) + 1
            else:
                favor_move = level_price - min_fwd_l
                adverse_move = max_fwd_h - level_price
                upper_wick = max(0.0, h - max(o, cl)) / bar_rng
                won_touch = favor_move >= (0.75 * atr) and (favor_move > adverse_move * 1.1 or adverse_move < 0.55 * atr)
                if won_touch:
                    favor_count += 1
                    if upper_wick >= 0.30:
                        win_tags["REJECTION_WICK"] = win_tags.get("REJECTION_WICK", 0) + 1
                    if cl <= o:
                        win_tags["BEARISH_CLOSE"] = win_tags.get("BEARISH_CLOSE", 0) + 1
                    if avg_vol > 0 and vol >= 1.2 * avg_vol:
                        win_tags["VOLUME_ABSORPTION"] = win_tags.get("VOLUME_ABSORPTION", 0) + 1
                else:
                    if cl > (level_price + 0.35 * atr):
                        fail_tags["FULL_BODY_BREAKOUT"] = fail_tags.get("FULL_BODY_BREAKOUT", 0) + 1
                    if cl > o:
                        fail_tags["BUY_PRESSURE_CLOSE"] = fail_tags.get("BUY_PRESSURE_CLOSE", 0) + 1

        if touches == 0:
            return 0, 0.5, [], []

        favor_rate = round((favor_count + 1.0) / (touches + 2.0), 3)
        top_w = [k for k, _ in sorted(win_tags.items(), key=lambda kv: kv[1], reverse=True)[:3]]
        top_f = [k for k, _ in sorted(fail_tags.items(), key=lambda kv: kv[1], reverse=True)[:3]]
        return touches, favor_rate, top_w, top_f

    # ------------------------------------------------------------------
    # Roadmap Generation (Pre-Planned Buy & Sell Levels Ahead of Price)
    # ------------------------------------------------------------------
    def _build_zone_rules(
        self,
        side: str,
        target_price: float,
        zone_low: float,
        zone_high: float,
        mem_rec: Optional[ZoneMemoryRecord],
        hist_win_tags: List[str],
        hist_fail_tags: List[str],
    ) -> Tuple[List[str], List[str]]:
        if side == "BUY":
            favor = [
                f"Bid wall holds around ${target_price:,.2f} (no spoof pull)",
                "CKS_OFI_norm >= +0.10 & Top5/Composite Bid Imbalance",
                "BULLISH_ABSORPTION or Buyer Delta >= 0.52",
                f"Rejection wick / close >= ${zone_low:,.2f} without breakdown",
            ]
            against = [
                f"Bid wall vanishes / cancel_churn >= 0.45 at ${target_price:,.2f}",
                "CKS_OFI_norm <= -0.15 with Ask stacking above",
                "Heavy sell Delta <= 0.40 or VPIN >= 0.85 toxic drop",
                f"Candle body closes cleanly below ${zone_low:,.2f}",
            ]
        else:
            favor = [
                f"Ask wall holds around ${target_price:,.2f} (no spoof pull)",
                "CKS_OFI_norm <= -0.10 & Top5/Composite Ask Imbalance",
                "BEARISH_ABSORPTION or Seller Delta <= 0.48",
                f"Upper rejection wick / close <= ${zone_high:,.2f} without breakout",
            ]
            against = [
                f"Ask wall vanishes / cancel_churn >= 0.45 at ${target_price:,.2f}",
                "CKS_OFI_norm >= +0.15 with aggressive Bid lifting",
                "Buyer Delta >= 0.60 or VPIN >= 0.85 squeeze breakout",
                f"Candle body closes cleanly above ${zone_high:,.2f}",
            ]

        extra_win = (mem_rec.top_winning_tags(2) if mem_rec else []) + hist_win_tags
        for tag in extra_win:
            note = f"Historical winner trait: {tag}"
            if note not in favor:
                favor.append(note)

        extra_fail = (mem_rec.top_failing_tags(2) if mem_rec else []) + hist_fail_tags
        for tag in extra_fail:
            note = f"Historical trap warning: {tag}"
            if note not in against:
                against.append(note)

        return favor[:6], against[:6]

    @staticmethod
    def _compute_math_levels(
        candles: List[Dict[str, Any]],
        mid: float,
        atr: float,
    ) -> Dict[str, float]:
        """
        Compute institutional mathematical anchor levels from candle OHLCV:
        - Volume-Weighted Average Price (VWAP) & volume-weighted std-dev (sigma)
        - Classic Floor Pivots (PP, S1, R1, S2, R2) over the recent swing window
        """
        if not candles or mid <= 0:
            return {"vwap": mid, "sigma": atr, "pp": mid, "s1": mid - atr, "r1": mid + atr, "s2": mid - 2 * atr, "r2": mid + 2 * atr}

        window = candles[-80:]
        tp_vols: List[Tuple[float, float]] = []
        for c in window:
            h = float(c.get("high", 0.0) or 0.0)
            l = float(c.get("low", 0.0) or 0.0)
            cl = float(c.get("close", 0.0) or 0.0)
            vol = float(c.get("volume", c.get("tick_volume", 1.0)) or 1.0)
            if h > 0 and l > 0 and cl > 0:
                tp = (h + l + cl) / 3.0
                tp_vols.append((tp, max(vol, 1.0)))

        if tp_vols:
            sum_v = sum(v for _, v in tp_vols)
            vwap = sum(tp * v for tp, v in tp_vols) / sum_v
            var_w = sum(v * ((tp - vwap) ** 2) for tp, v in tp_vols) / sum_v
            sigma = max(math.sqrt(var_w), atr * 0.75)
        else:
            vwap = mid
            sigma = atr

        piv_win = candles[-48:]
        hi_w = max((float(c.get("high", mid) or mid) for c in piv_win), default=mid)
        lo_w = min((float(c.get("low", mid) or mid) for c in piv_win), default=mid)
        cl_w = float(piv_win[-1].get("close", mid) or mid)
        pp = (hi_w + lo_w + cl_w) / 3.0
        rng = max(hi_w - lo_w, atr)
        return {
            "vwap": vwap,
            "sigma": sigma,
            "pp": pp,
            "s1": (2.0 * pp) - hi_w,
            "r1": (2.0 * pp) - lo_w,
            "s2": pp - rng,
            "r2": pp + rng,
        }

    def build_roadmap(
        self,
        symbol: str,
        mt5_symbol: str,
        mid: float,
        atr: float,
        coinbase_book: Optional[OrderBook] = None,
        global_book: Optional[OrderBook] = None,
        candles: Optional[List[Dict[str, Any]]] = None,
        flow_map: Optional[Dict[str, Any]] = None,
        trend_direction: str = "NEUTRAL",
        sl_atr_mult: float = 1.8,
        tp_atr_mult: float = 4.5,
        active_post_entry: Optional[TabulaPostEntryState] = None,
    ) -> MarketRoadmap:
        """
        Generate the complete forward-looking Market Roadmap (Buy Zones below &
        Sell Zones above) plus historical zone recall and behavioral playbooks.
        """
        asset = _asset_family(mt5_symbol or symbol)
        eff_atr = max(atr, 1.50 if asset == "GOLD" else (mid * 0.0020 if mid > 0 else 1.0))
        if mid <= 0:
            rm = MarketRoadmap(asset=asset, symbol=symbol, mt5_symbol=mt5_symbol, mid_price=0.0, atr=eff_atr, trend_direction=trend_direction)
            self.roadmaps[asset] = rm
            return rm

        # Gather raw candidates: list of (side, price, source_label, usd_notional, z_score)
        raw_candidates: List[Tuple[str, float, str, float, float]] = []

        # 1. Order book candidates (Coinbase prioritized, global book fallback)
        # Translate cross-venue token basis (e.g. PAXG-USD @ 3749 -> Exness XAUUSD @ 3795) cleanly.
        cb_valid = coinbase_book is not None and coinbase_book.mid_price > 0
        src_book = coinbase_book if cb_valid else global_book
        book_tag = "CB" if cb_valid else "BOOK"
        if src_book is not None and src_book.mid_price > 0:
            basis_offset = self._smoothed_basis_offset(asset, mid, src_book, eff_atr)
            ref_mid = src_book.mid_price if basis_offset != 0.0 else mid
            bids = src_book.get_top_bids(50)
            asks = src_book.get_top_asks(50)
            notionals = [p * q for p, q in (bids + asks) if p > 0 and q > 0]
            if notionals:
                mean_n = sum(notionals) / len(notionals)
                var_n = sum((x - mean_n) ** 2 for x in notionals) / len(notionals)
                std_n = math.sqrt(var_n) if var_n > 1e-9 else max(mean_n * 0.25, 1.0)
                bid_picks = sorted(
                    [(p + basis_offset, p * q, (p * q - mean_n) / std_n) for p, q in bids if p <= ref_mid + 0.25 * eff_atr],
                    key=lambda x: x[1],
                    reverse=True,
                )
                for p, usd, z in bid_picks[:4]:
                    if z >= 1.1 or usd >= mean_n * 1.4:
                        raw_candidates.append(("BUY", p, f"{book_tag}_BIG_BID (${usd:,.0f})", usd, max(0.0, z)))

                ask_picks = sorted(
                    [(p + basis_offset, p * q, (p * q - mean_n) / std_n) for p, q in asks if p >= ref_mid - 0.25 * eff_atr],
                    key=lambda x: x[1],
                    reverse=True,
                )
                for p, usd, z in ask_picks[:4]:
                    if z >= 1.1 or usd >= mean_n * 1.4:
                        raw_candidates.append(("SELL", p, f"{book_tag}_BIG_ASK (${usd:,.0f})", usd, max(0.0, z)))

        # 2. Live Chart Swing Lows (Support -> BUY) & Swing Highs (Resistance -> SELL)
        candle_list = candles or []
        if len(candle_list) >= 9:
            scan_bars = candle_list[-120:]
            for i in range(2, len(scan_bars) - 2):
                lo = float(scan_bars[i].get("low", 0.0))
                hi = float(scan_bars[i].get("high", 0.0))
                is_swing_low = (
                    lo > 0
                    and lo <= float(scan_bars[i - 1].get("low", lo))
                    and lo <= float(scan_bars[i - 2].get("low", lo))
                    and lo <= float(scan_bars[i + 1].get("low", lo))
                    and lo <= float(scan_bars[i + 2].get("low", lo))
                )
                if is_swing_low and lo <= mid + 0.25 * eff_atr and (mid - lo) <= 10.0 * eff_atr:
                    raw_candidates.append(("BUY", lo, "CHART_SWING_LOW", 0.0, 0.0))

                is_swing_high = (
                    hi > 0
                    and hi >= float(scan_bars[i - 1].get("high", hi))
                    and hi >= float(scan_bars[i - 2].get("high", hi))
                    and hi >= float(scan_bars[i + 1].get("high", hi))
                    and hi >= float(scan_bars[i + 2].get("high", hi))
                )
                if is_swing_high and hi >= mid - 0.25 * eff_atr and (hi - mid) <= 10.0 * eff_atr:
                    raw_candidates.append(("SELL", hi, "CHART_SWING_HIGH", 0.0, 0.0))

        # 3. Liquidation Pool Clusters (100x / 50x Squeeze Levels)
        if flow_map:
            for lz in flow_map.get("liquidation_zones", []):
                cp = float(lz.get("center_price", 0.0) or 0.0)
                tier = str(lz.get("leverage_tier", ""))
                ztype = str(lz.get("zone_type", ""))
                if cp <= 0 or tier not in ("100x", "50x"):
                    continue
                if "LONG" in ztype and cp <= mid + 0.25 * eff_atr and (mid - cp) <= 10.0 * eff_atr:
                    raw_candidates.append(("BUY", cp, f"LIQ_SWEEP_{tier}", 0.0, 0.0))
                elif "SHORT" in ztype and cp >= mid - 0.25 * eff_atr and (cp - mid) <= 10.0 * eff_atr:
                    raw_candidates.append(("SELL", cp, f"SQUEEZE_ZONE_{tier}", 0.0, 0.0))

        # 4. Prior Persistent Zone Memory (known historical active areas near market)
        for rec in self.zone_memory.values():
            if rec.asset != asset or rec.visit_count <= 0:
                continue
            p = rec.center_price
            if abs(p - mid) > 8.0 * eff_atr:
                continue
            if p <= mid + 0.25 * eff_atr and rec.buy_wins > rec.buy_losses:
                raw_candidates.append(("BUY", p, f"MEMORY_BUY_ZONE ({rec.buy_wins}W/{rec.buy_losses}L)", 0.0, 0.0))
            if p >= mid - 0.25 * eff_atr and rec.sell_wins > rec.sell_losses:
                raw_candidates.append(("SELL", p, f"MEMORY_SELL_ZONE ({rec.sell_wins}W/{rec.sell_losses}L)", 0.0, 0.0))

        # 5. Mathematical VWAP-Sigma & Floor Pivot Structural Bands (for confluence & coverage)
        math_lvls = self._compute_math_levels(candle_list, mid, eff_atr) if len(candle_list) >= 10 else {"vwap": mid}
        if len(candle_list) >= 10:
            vwap = math_lvls["vwap"]
            sigma = math_lvls["sigma"]
            for p_lvl, tag_lbl in (
                (vwap - 1.25 * sigma, "MATH_VWAP_-1.25σ"),
                (math_lvls["s1"], "MATH_PIVOT_S1"),
            ):
                if p_lvl > 0 and p_lvl <= mid - 0.35 * eff_atr and (mid - p_lvl) <= 8.0 * eff_atr:
                    raw_candidates.append(("BUY", p_lvl, tag_lbl, 0.0, 0.0))
            for p_lvl, tag_lbl in (
                (vwap + 1.25 * sigma, "MATH_VWAP_+1.25σ"),
                (math_lvls["r1"], "MATH_PIVOT_R1"),
            ):
                if p_lvl >= mid + 0.35 * eff_atr and (p_lvl - mid) <= 8.0 * eff_atr:
                    raw_candidates.append(("SELL", p_lvl, tag_lbl, 0.0, 0.0))

            # Fallback structural ATR envelope if one side still lacks any swing/book level
            if not any(c[0] == "BUY" for c in raw_candidates):
                raw_candidates.append(("BUY", mid - 1.50 * eff_atr, "MATH_ATR_SUPPORT", 0.0, 0.0))
            if not any(c[0] == "SELL" for c in raw_candidates):
                raw_candidates.append(("SELL", mid + 1.50 * eff_atr, "MATH_ATR_RESISTANCE", 0.0, 0.0))

        # Cluster nearby levels of the same side within 0.65 * eff_atr
        cluster_gap = max(0.65 * eff_atr, mid * 0.0005)
        clustered: Dict[str, List[Dict[str, Any]]] = {"BUY": [], "SELL": []}

        for side in ("BUY", "SELL"):
            items = [c for c in raw_candidates if c[0] == side]
            # Anchor clusters on institutional order-book size first, then distance to mid
            items.sort(key=lambda c: (-c[3], abs(c[1] - mid)))
            for _, price, src_label, usd, z in items:
                merged = False
                for cl in clustered[side]:
                    if abs(cl["price"] - price) <= cluster_gap:
                        if usd > cl["cb_usd"]:
                            cl["price"] = price
                            cl["cb_usd"] = usd
                        cl["z_score"] = max(cl["z_score"], z)
                        if src_label not in cl["sources"]:
                            cl["sources"].append(src_label)
                        merged = True
                        break
                if not merged:
                    clustered[side].append({
                        "price": price,
                        "cb_usd": usd,
                        "z_score": z,
                        "sources": [src_label],
                    })

        now = time.time()
        half_zone = max(0.32 * eff_atr, mid * 0.00035)
        buy_plans: List[TabulaZonePlan] = []
        sell_plans: List[TabulaZonePlan] = []

        for side, out_list in (("BUY", buy_plans), ("SELL", sell_plans)):
            for cl in clustered[side]:
                p = float(cl["price"])
                z_low = p - half_zone
                z_high = p + half_zone
                dist_usd = abs(mid - p)
                dist_atr = dist_usd / eff_atr

                key, _, _, _ = self._bin_key(mt5_symbol or symbol, p, eff_atr)
                mem_rec = self.zone_memory.get(key)
                mem_visits = mem_rec.side_visits(side) if mem_rec else 0
                mem_prob = mem_rec.favor_probability(side) if mem_rec else 0.50

                touches, bounce_rate, hist_w, hist_f = self.analyze_chart_level_behavior(candle_list, p, side, eff_atr)
                src_bonus = min(0.18, 0.07 * max(0, len(cl["sources"]) - 1))
                cb_bonus = 0.08 if cl["cb_usd"] > 0 else 0.0
                # Combine chart historical bounce probability & persistent zone memory
                base_prob = (mem_prob * 0.5 + bounce_rate * 0.5) if (mem_visits > 0 and touches > 0) else (mem_prob if mem_visits > 0 else bounce_rate)
                conf = round(max(0.15, min(0.95, base_prob + src_bonus + cb_bonus)), 3)

                # Upfront Bracket Plan (planned before arrival)
                if side == "BUY":
                    sl_dist = min(sl_atr_mult * eff_atr, 5.50 if asset == "GOLD" else p * 0.012)
                    sl_dist = max(sl_dist, max(0.6 * eff_atr, 1.50 if asset == "GOLD" else p * 0.001))
                    planned_sl = p - sl_dist
                    planned_tp = p + max(tp_atr_mult * eff_atr, 2.2 * sl_dist)
                    zone_id = f"TAB_{asset}_BUY_{p:.1f}"
                else:
                    sl_dist = min(sl_atr_mult * eff_atr, 5.50 if asset == "GOLD" else p * 0.012)
                    sl_dist = max(sl_dist, max(0.6 * eff_atr, 1.50 if asset == "GOLD" else p * 0.001))
                    planned_sl = p + sl_dist
                    planned_tp = p - max(tp_atr_mult * eff_atr, 2.2 * sl_dist)
                    zone_id = f"TAB_{asset}_SELL_{p:.1f}"

                planned_rr = abs(planned_tp - p) / max(abs(p - planned_sl), 1e-9)
                expected_r = (conf * planned_rr) - (1.0 - conf)

                cd_until = self._zone_cooldowns.get(zone_id, 0.0)
                if cd_until > now:
                    status = "COOLDOWN"
                elif dist_atr <= 0.45:
                    status = "ARRIVED"
                elif dist_atr <= 1.15:
                    status = "APPROACHING"
                else:
                    status = "WAITING"

                favor_rules, against_rules = self._build_zone_rules(
                    side=side,
                    target_price=p,
                    zone_low=z_low,
                    zone_high=z_high,
                    mem_rec=mem_rec,
                    hist_win_tags=hist_w,
                    hist_fail_tags=hist_f,
                )

                out_list.append(TabulaZonePlan(
                    zone_id=zone_id,
                    symbol=symbol,
                    mt5_symbol=mt5_symbol,
                    asset=asset,
                    side=side,
                    target_price=round(p, 2),
                    zone_low=round(z_low, 2),
                    zone_high=round(z_high, 2),
                    distance_usd=round(dist_usd, 2),
                    distance_atr=round(dist_atr, 2),
                    status=status,
                    sources=list(cl["sources"]),
                    coinbase_order_usd=float(cl["cb_usd"]),
                    z_score=float(cl["z_score"]),
                    chart_touches=touches,
                    chart_bounce_rate=bounce_rate,
                    memory_visits=mem_visits,
                    memory_favor_prob=mem_prob,
                    combined_confidence=conf,
                    planned_sl=round(planned_sl, 2),
                    planned_tp=round(planned_tp, 2),
                    planned_rr=round(planned_rr, 2),
                    expected_r=round(expected_r, 3),
                    in_favor_rules=favor_rules,
                    against_us_rules=against_rules,
                ))

        # Retain top 5 highest-conviction levels per side while enforcing non-inverted market structure:
        # BUY zones strictly at/below market, SELL zones strictly at/above market.
        buy_plans = [z for z in buy_plans if z.target_price <= mid + 0.10 * eff_atr]
        sell_plans = [z for z in sell_plans if z.target_price >= mid - 0.10 * eff_atr]

        buy_plans.sort(key=lambda z: (1 if z.coinbase_order_usd > 0 else 0, len(z.sources), z.combined_confidence, -z.distance_atr), reverse=True)
        buy_plans = buy_plans[:5]
        buy_plans.sort(key=lambda z: z.distance_usd)

        sell_plans.sort(key=lambda z: (1 if z.coinbase_order_usd > 0 else 0, len(z.sources), z.combined_confidence, -z.distance_atr), reverse=True)
        sell_plans = sell_plans[:5]
        sell_plans.sort(key=lambda z: z.distance_usd)

        if buy_plans and sell_plans:
            min_sep = 0.25 * eff_atr
            sell_plans = [sz for sz in sell_plans if sz.target_price >= buy_plans[0].target_price + min_sep]
            if not sell_plans:
                sell_plans = [sz for sz in buy_plans if False]  # empty until rebuilt below if needed
                p_res = round(max(mid + 1.25 * eff_atr, buy_plans[0].target_price + 1.50 * eff_atr), 2)
                sell_plans = [TabulaZonePlan(
                    zone_id=f"TAB_{asset}_SELL_{p_res:.1f}",
                    symbol=symbol,
                    mt5_symbol=mt5_symbol,
                    asset=asset,
                    side="SELL",
                    target_price=p_res,
                    zone_low=round(p_res - half_zone, 2),
                    zone_high=round(p_res + half_zone, 2),
                    distance_usd=round(abs(p_res - mid), 2),
                    distance_atr=round(abs(p_res - mid) / eff_atr, 2),
                    status="WAITING",
                    sources=["MATH_ATR_RESISTANCE"],
                    combined_confidence=0.55,
                    planned_sl=round(p_res + max(sl_atr_mult * eff_atr, 1.50 if asset == "GOLD" else p_res * 0.001), 2),
                    planned_tp=round(p_res - max(tp_atr_mult * eff_atr, 2.2 * eff_atr), 2),
                    planned_rr=2.5,
                    expected_r=0.925,
                    in_favor_rules=["Ask wall / bearish rejection holds at resistance"],
                    against_us_rules=["Full-body breakout above resistance"],
                )]

        # Refine opposite-zone TP when a strong opposite level lies reasonably ahead
        for bz in buy_plans:
            if sell_plans:
                opp = sell_plans[0].target_price
                risk = abs(bz.target_price - bz.planned_sl)
                if opp > bz.target_price + 1.8 * risk and (opp - bz.target_price) <= 8.0 * eff_atr:
                    bz.planned_tp = round(opp - 0.15 * eff_atr, 2)
                    bz.planned_rr = round((bz.planned_tp - bz.target_price) / max(risk, 1e-9), 2)
                    bz.expected_r = round((bz.combined_confidence * bz.planned_rr) - (1.0 - bz.combined_confidence), 3)
        for sz in sell_plans:
            if buy_plans:
                opp = buy_plans[0].target_price
                risk = abs(sz.planned_sl - sz.target_price)
                if 0 < opp < sz.target_price - 1.8 * risk and (sz.target_price - opp) <= 8.0 * eff_atr:
                    sz.planned_tp = round(opp + 0.15 * eff_atr, 2)
                    sz.planned_rr = round((sz.target_price - sz.planned_tp) / max(risk, 1e-9), 2)
                    sz.expected_r = round((sz.combined_confidence * sz.planned_rr) - (1.0 - sz.combined_confidence), 3)

        # Stabilize persistent Buy/Sell levels against 1-tick micro-jitter when structural cluster hasn't shifted
        prev_rm = self.roadmaps.get(asset)
        if prev_rm is not None:
            for side_name, plans, prev_plans in (("BUY", buy_plans, prev_rm.buy_zones), ("SELL", sell_plans, prev_rm.sell_zones)):
                if plans and prev_plans:
                    p0 = plans[0]
                    old0 = prev_plans[0]
                    valid_side = (old0.target_price <= mid + 0.10 * eff_atr) if side_name == "BUY" else (old0.target_price >= mid - 0.10 * eff_atr)
                    if (
                        valid_side
                        and p0.status == old0.status
                        and abs(p0.target_price - old0.target_price) <= (0.22 * eff_atr)
                        and abs(p0.target_price - mid) > (0.35 * eff_atr)
                    ):
                        p0.target_price = old0.target_price
                        p0.zone_low = old0.zone_low
                        p0.zone_high = old0.zone_high
                        p0.planned_sl = old0.planned_sl
                        p0.planned_tp = old0.planned_tp
                        p0.planned_rr = old0.planned_rr
                        p0.expected_r = old0.expected_r

        alerts: List[str] = []
        for z in (buy_plans[:2] + sell_plans[:2]):
            if z.status in ("ARRIVED", "APPROACHING"):
                alerts.append(f"{z.status}: {z.side} Zone @ ${z.target_price:,.2f} ({z.distance_atr:.2f}x ATR) [{', '.join(z.sources[:2])}]")

        roadmap = MarketRoadmap(
            asset=asset,
            symbol=symbol,
            mt5_symbol=mt5_symbol,
            mid_price=mid,
            atr=eff_atr,
            vwap=round(float(math_lvls.get("vwap", mid) or mid), 2),
            trend_direction=trend_direction,
            buy_zones=buy_plans,
            sell_zones=sell_plans,
            post_entry=active_post_entry,
            active_alerts=alerts,
        )
        self.roadmaps[asset] = roadmap
        return roadmap

    @staticmethod
    def _compute_basis_offset(mid: float, src_book: Optional[OrderBook], atr: float) -> float:
        """Align cross-venue token prices (e.g. PAXG-USD vs Exness XAUUSD) when basis differs cleanly."""
        if src_book is None or src_book.mid_price <= 0 or mid <= 0:
            return 0.0
        diff = abs(mid - src_book.mid_price)
        if max(1.0 * atr, mid * 0.0025) <= diff <= (mid * 0.05):
            return mid - src_book.mid_price
        return 0.0

    def _smoothed_basis_offset(self, asset: str, mid: float, src_book: Optional[OrderBook], atr: float) -> float:
        """Cache cross-venue basis offset with hysteresis so micro-ticks do not wobble planned zones."""
        raw = self._compute_basis_offset(mid, src_book, atr)
        if raw == 0.0:
            return 0.0
        cached = self._basis_cache.get(asset)
        hyst = max(0.30 * atr, mid * 0.0004)
        if cached is None or abs(raw - cached) >= hyst:
            self._basis_cache[asset] = raw
            return raw
        return cached

    # ------------------------------------------------------------------
    # Arrival Verification: Execute vs Abort on Adverse Behavior
    # ------------------------------------------------------------------
    def evaluate_arrival_and_behavior(
        self,
        roadmap: MarketRoadmap,
        top_imbalance: Dict[str, Any],
        macro_imbalance: Dict[str, Any],
        delta_ratio: float,
        hyper_math: Optional[Dict[str, Any]] = None,
        vpin: float = 0.0,
        candles: Optional[List[Dict[str, Any]]] = None,
        coinbase_book: Optional[OrderBook] = None,
        global_book: Optional[OrderBook] = None,
    ) -> Optional[TabulaZonePlan]:
        """
        Inspect any ARRIVED planned zone (`distance_atr <= 0.45`) and determine
        whether live market behavior favors entry (EXECUTE), warns against it
        (ABORT_ADVERSE), or stays waiting (HOLD_WAIT). Returns the first EXECUTE zone.
        """
        mid = roadmap.mid_price
        atr = roadmap.atr
        if mid <= 0 or atr <= 0:
            return None

        hm = hyper_math or {}
        top5_norm = float(top_imbalance.get("top5_norm", 0.0))
        composite = float(top_imbalance.get("composite_score", 0.0))
        macro_norm = float(macro_imbalance.get("normalized_imbalance", 0.0))
        micro_bias = float(top_imbalance.get("micro_bias_usd", 0.0))
        cks_ofi_norm = float(top_imbalance.get("cks_ofi_norm", hm.get("cks_ofi_norm", 0.0)))
        cancel_churn = float(top_imbalance.get("cancel_churn_ratio", hm.get("cancel_churn_ratio", 0.0)))
        absorption = str(hm.get("absorption", "NONE"))
        kyle_ratio = float(hm.get("kyle_lambda_ratio", 1.0) or 1.0)
        iceberg_refills = int(hm.get("iceberg_refills", 0) or 0)
        rej_pt = hm.get("rejection_point") if isinstance(hm.get("rejection_point"), dict) else None
        eff_vpin = max(float(vpin or 0.0), float(hm.get("vpin", 0.0) or 0.0))

        last_c = candles[-1] if candles else None
        src_book = coinbase_book if (coinbase_book is not None and coinbase_book.mid_price > 0) else global_book
        basis_offset = self._smoothed_basis_offset(roadmap.asset, mid, src_book, atr)
        now = time.time()

        all_zones = roadmap.buy_zones + roadmap.sell_zones
        execute_candidate: Optional[TabulaZonePlan] = None

        for z in all_zones:
            if z.status != "ARRIVED":
                continue

            # Check whether Coinbase/Global big order near target price still holds (if initially >0)
            wall_holds = True
            if src_book is not None and z.coinbase_order_usd > 0:
                levels = src_book.get_top_bids(50) if z.side == "BUY" else src_book.get_top_asks(50)
                nearby_usd = sum(p * q for p, q in levels if abs((p + basis_offset) - z.target_price) <= max(0.5 * atr, 2.0))
                if nearby_usd < z.coinbase_order_usd * 0.25:
                    wall_holds = False

            favor: List[str] = []
            adverse: List[str] = []

            if z.side == "BUY":
                if wall_holds and z.coinbase_order_usd > 0:
                    favor.append(f"Support wall holds near ${z.target_price:,.2f}")
                elif not wall_holds:
                    adverse.append(f"Support wall pulled/depleted near ${z.target_price:,.2f}")

                if cks_ofi_norm >= 0.10:
                    favor.append(f"CKS OFI bullish ({cks_ofi_norm:+.2f})")
                elif cks_ofi_norm <= -0.15:
                    adverse.append(f"CKS OFI bearish ({cks_ofi_norm:+.2f})")

                if top5_norm >= 0.10 or composite >= 0.08:
                    favor.append(f"Book Buy Imbalance (top5={top5_norm:+.2f}, comp={composite:+.2f})")
                elif top5_norm <= -0.12 or macro_norm <= -0.15:
                    adverse.append(f"Book skewed bearish (top5={top5_norm:+.2f}, macro={macro_norm:+.2f})")

                if absorption == "BULLISH_ABSORPTION" or delta_ratio >= 0.52:
                    favor.append("Bullish Absorption / Buyer Tape" if absorption == "BULLISH_ABSORPTION" else f"Buyer tape delta ({delta_ratio:.2f})")
                elif delta_ratio <= 0.40 or absorption == "BEARISH_ABSORPTION":
                    adverse.append(f"Heavy sell tape ({delta_ratio:.2f}) / Bearish absorption")

                if absorption == "BULLISH_ABSORPTION" and (kyle_ratio <= 0.48 or iceberg_refills >= 2):
                    favor.append(f"Kyle λ={kyle_ratio:.2f} / Iceberg x{iceberg_refills} support defense")
                if rej_pt and rej_pt.get("action") == "BUY" and float(rej_pt.get("score", 0.0) or 0.0) >= 0.70:
                    favor.append(f"Top-Class Rejection Bounce ({float(rej_pt['score']):.2f})")

                if micro_bias > 0:
                    favor.append(f"Micro-price premium (+{micro_bias:.3f})")

                if cancel_churn >= 0.50 and cks_ofi_norm < 0:
                    adverse.append(f"High cancel churn ({cancel_churn:.2f})")
                if eff_vpin >= 0.85 and cks_ofi_norm <= -0.20 and absorption != "BULLISH_ABSORPTION":
                    adverse.append(f"Toxic VPIN drop ({eff_vpin:.2f})")
                if last_c is not None:
                    co = float(last_c.get("open", mid))
                    cc = float(last_c.get("close", mid))
                    cl = float(last_c.get("low", mid))
                    ch = float(last_c.get("high", mid))
                    rng = max(ch - cl, 1e-9)
                    lower_wick = max(0.0, min(co, cc) - cl) / rng
                    if cc >= co or lower_wick >= 0.35:
                        favor.append("Candle rejection / green confirmation")
                    elif cc < z.zone_low - 0.15 * atr and cc < co:
                        adverse.append("Candle broke down below zone")

            else:  # SELL
                if wall_holds and z.coinbase_order_usd > 0:
                    favor.append(f"Resistance wall holds near ${z.target_price:,.2f}")
                elif not wall_holds:
                    adverse.append(f"Resistance wall pulled/eaten near ${z.target_price:,.2f}")

                if cks_ofi_norm <= -0.10:
                    favor.append(f"CKS OFI bearish ({cks_ofi_norm:+.2f})")
                elif cks_ofi_norm >= 0.15:
                    adverse.append(f"CKS OFI bullish ({cks_ofi_norm:+.2f})")

                if top5_norm <= -0.10 or composite <= -0.08:
                    favor.append(f"Book Sell Imbalance (top5={top5_norm:+.2f}, comp={composite:+.2f})")
                elif top5_norm >= 0.12 or macro_norm >= 0.15:
                    adverse.append(f"Book skewed bullish (top5={top5_norm:+.2f}, macro={macro_norm:+.2f})")

                if absorption == "BEARISH_ABSORPTION" or delta_ratio <= 0.48:
                    favor.append("Bearish Absorption / Seller Tape" if absorption == "BEARISH_ABSORPTION" else f"Seller tape delta ({delta_ratio:.2f})")
                elif delta_ratio >= 0.60 or absorption == "BULLISH_ABSORPTION":
                    adverse.append(f"Heavy buy tape ({delta_ratio:.2f}) / Bullish absorption")

                if absorption == "BEARISH_ABSORPTION" and (kyle_ratio <= 0.48 or iceberg_refills >= 2):
                    favor.append(f"Kyle λ={kyle_ratio:.2f} / Iceberg x{iceberg_refills} resistance defense")
                if rej_pt and rej_pt.get("action") == "SELL" and float(rej_pt.get("score", 0.0) or 0.0) >= 0.70:
                    favor.append(f"Top-Class Rejection Drop ({float(rej_pt['score']):.2f})")

                if micro_bias < 0:
                    favor.append(f"Micro-price discount ({micro_bias:.3f})")

                if cancel_churn >= 0.50 and cks_ofi_norm > 0:
                    adverse.append(f"High cancel churn ({cancel_churn:.2f})")
                if eff_vpin >= 0.85 and cks_ofi_norm >= 0.20 and absorption != "BEARISH_ABSORPTION":
                    adverse.append(f"Toxic VPIN squeeze ({eff_vpin:.2f})")
                if last_c is not None:
                    co = float(last_c.get("open", mid))
                    cc = float(last_c.get("close", mid))
                    cl = float(last_c.get("low", mid))
                    ch = float(last_c.get("high", mid))
                    rng = max(ch - cl, 1e-9)
                    upper_wick = max(0.0, ch - max(co, cc)) / rng
                    if cc <= co or upper_wick >= 0.35:
                        favor.append("Candle rejection / red confirmation")
                    elif cc > z.zone_high + 0.15 * atr and cc > co:
                        adverse.append("Candle broke out above zone")

            z.matched_favor = favor
            z.matched_adverse = adverse
            z.behavior_score = round(max(-1.0, min(1.0, (len(favor) - 1.35 * len(adverse)) / 4.5)), 3)

            # Structural strength & trend discipline gates so weak/counter-trend squeezes stay visual
            has_rej_conf = bool(rej_pt and rej_pt.get("action") == z.side and float(rej_pt.get("score", 0.0) or 0.0) >= 0.70)
            has_zone_strength = (
                z.coinbase_order_usd > 0
                or len(z.sources) >= 2
                or has_rej_conf
                or (z.chart_touches >= 2 and z.chart_bounce_rate >= 0.55)
                or (z.memory_visits >= 1 and z.memory_favor_prob >= 0.55)
            )
            counter_trend = (
                (z.side == "SELL" and roadmap.trend_direction == "UP" and absorption != "BEARISH_ABSORPTION")
                or (z.side == "BUY" and roadmap.trend_direction == "DOWN" and absorption != "BULLISH_ABSORPTION")
            )
            proven_loser_zone = (z.memory_visits >= 2 and z.memory_favor_prob < 0.35 and absorption == "NONE")

            if len(adverse) >= 2 or (not wall_holds and len(adverse) >= 1) or z.behavior_score <= -0.15:
                z.arrival_verdict = "ABORT_ADVERSE"
                z.status = "ABORTED_ADVERSE"
                self._zone_cooldowns[z.zone_id] = now + 180.0
                # Record failed trap warning so future visits remember why
                trap_tags = ["WALL_PULLED" if not wall_holds else "ADVERSE_FLOW_BREAKOUT"]
                self.record_zone_outcome(
                    symbol=z.mt5_symbol or z.symbol,
                    price=z.target_price,
                    side=z.side,
                    won=False,
                    atr=atr,
                    behaviors=trap_tags,
                    outcome_label="ABORTED_ADVERSE",
                )
            elif counter_trend and not (z.coinbase_order_usd > 0 and z.behavior_score >= 0.65):
                z.arrival_verdict = "HOLD_WAIT"
            elif proven_loser_zone or not has_zone_strength or z.expected_r < 0.15:
                z.arrival_verdict = "HOLD_WAIT"
            elif len(favor) >= 3 and len(adverse) == 0 and z.behavior_score >= 0.50:
                z.arrival_verdict = "EXECUTE"
                z.status = "TRIGGERED"
                self._zone_cooldowns[z.zone_id] = now + 240.0
                if execute_candidate is None or z.combined_confidence > execute_candidate.combined_confidence:
                    execute_candidate = z
            else:
                z.arrival_verdict = "HOLD_WAIT"

        return execute_candidate

    # ------------------------------------------------------------------
    # Post-Entry Movement Watchdog
    # ------------------------------------------------------------------
    def evaluate_post_entry_behavior(
        self,
        ticket: int,
        symbol: str,
        action: str,
        entry_price: float,
        current_price: float,
        current_sl: float,
        atr: float,
        open_time: float,
        min_hold_seconds: float = 45.0,
        anchored_wall_price: Optional[float] = None,
        top_imbalance: Optional[Dict[str, Any]] = None,
        macro_imbalance: Optional[Dict[str, Any]] = None,
        delta_ratio: float = 0.5,
        hyper_math: Optional[Dict[str, Any]] = None,
        vpin: float = 0.0,
        candles: Optional[List[Dict[str, Any]]] = None,
        order_book: Optional[OrderBook] = None,
        no_sl_no_tp_mode: bool = False,
    ) -> TabulaPostEntryState:
        """
        Monitor an open trade movement-by-movement after entry:
        identifies why price is moving in our favor vs why it may turn against us,
        and emits HOLD_FAVORABLE, MONITOR_NEUTRAL, LOCK_TIGHT_DEFENSE, or EARLY_DEFENSIVE_EXIT.
        """
        act = action.upper()
        eff_atr = max(atr, 1e-6)
        pnl_dist = (current_price - entry_price) if act == "BUY" else (entry_price - current_price)
        pnl_atr = pnl_dist / eff_atr

        top = top_imbalance or {}
        macro = macro_imbalance or {}
        hm = hyper_math or {}

        top5_norm = float(top.get("top5_norm", 0.0))
        composite = float(top.get("composite_score", 0.0))
        micro_bias = float(top.get("micro_bias_usd", 0.0))
        cks_ofi_norm = float(top.get("cks_ofi_norm", hm.get("cks_ofi_norm", 0.0)))
        cancel_churn = float(top.get("cancel_churn_ratio", hm.get("cancel_churn_ratio", 0.0)))
        absorption = str(hm.get("absorption", "NONE"))
        kyle_ratio = float(hm.get("kyle_lambda_ratio", 1.0) or 1.0)
        iceberg_refills = int(hm.get("iceberg_refills", 0) or 0)
        rej_pt = hm.get("rejection_point") if isinstance(hm.get("rejection_point"), dict) else None
        eff_vpin = max(float(vpin or 0.0), float(hm.get("vpin", 0.0) or 0.0))
        last_c = candles[-1] if candles else None

        favor: List[str] = []
        against: List[str] = []

        # 1. Price trajectory
        if pnl_atr >= 0.25:
            favor.append(f"Price progressing +{pnl_atr:.2f}x ATR in favor")
        elif pnl_atr <= -0.35:
            against.append(f"Drawdown {pnl_atr:.2f}x ATR against entry")

        # 2. Check Anchored Wall integrity if available
        wall_broken = False
        if anchored_wall_price and anchored_wall_price > 0 and order_book is not None:
            if act == "BUY":
                wall_lvl_vol = sum(q for p, q in order_book.get_top_bids(50) if abs(p - anchored_wall_price) <= 0.4 * eff_atr)
                if wall_lvl_vol <= 0 and current_price < anchored_wall_price:
                    wall_broken = True
                    against.append(f"Anchored Bid Wall @ ${anchored_wall_price:,.2f} broken/pulled")
                elif wall_lvl_vol > 0:
                    favor.append(f"Anchored Bid Wall @ ${anchored_wall_price:,.2f} still defending")
            else:
                wall_lvl_vol = sum(q for p, q in order_book.get_top_asks(50) if abs(p - anchored_wall_price) <= 0.4 * eff_atr)
                if wall_lvl_vol <= 0 and current_price > anchored_wall_price:
                    wall_broken = True
                    against.append(f"Anchored Ask Wall @ ${anchored_wall_price:,.2f} broken/pulled")
                elif wall_lvl_vol > 0:
                    favor.append(f"Anchored Ask Wall @ ${anchored_wall_price:,.2f} still defending")

        # 3. Directional order flow alignment
        if act == "BUY":
            if cks_ofi_norm >= 0.12:
                favor.append(f"CKS OFI positive ({cks_ofi_norm:+.2f})")
            elif cks_ofi_norm <= -0.18:
                against.append(f"CKS OFI flipped bearish ({cks_ofi_norm:+.2f})")

            if top5_norm >= 0.10 or composite >= 0.08:
                favor.append(f"Book Bid Imbalance (top5={top5_norm:+.2f})")
            elif top5_norm <= -0.15 or composite <= -0.15:
                against.append(f"Book Imbalance flipped Ask-heavy (top5={top5_norm:+.2f})")

            if micro_bias > 0:
                favor.append(f"Micro-price bias bullish (+{micro_bias:.3f})")
            elif micro_bias < -0.15 * eff_atr:
                against.append(f"Micro-price skewed below mid ({micro_bias:.3f})")

            if absorption == "BULLISH_ABSORPTION" or delta_ratio >= 0.54:
                favor.append("Bullish Absorption" if absorption == "BULLISH_ABSORPTION" else f"Buyer Delta ({delta_ratio:.2f})")
            elif absorption == "BEARISH_ABSORPTION" or delta_ratio <= 0.38:
                against.append("Bearish Absorption overhead" if absorption == "BEARISH_ABSORPTION" else f"Heavy Seller Delta ({delta_ratio:.2f})")

            if eff_vpin >= 0.82 and cks_ofi_norm <= -0.20:
                against.append(f"Toxic VPIN sell flow ({eff_vpin:.2f})")
            if cancel_churn >= 0.55 and cks_ofi_norm <= -0.15:
                against.append(f"Spoof churn ({cancel_churn:.2f}) against BUY")

            if last_c is not None:
                co = float(last_c.get("open", current_price))
                cc = float(last_c.get("close", current_price))
                if cc > co:
                    favor.append("Current bar bullish body")
                elif (co - cc) >= 0.45 * eff_atr:
                    against.append("Strong bearish counter-candle forming")

        else:  # SELL
            if cks_ofi_norm <= -0.12:
                favor.append(f"CKS OFI negative ({cks_ofi_norm:+.2f})")
            elif cks_ofi_norm >= 0.18:
                against.append(f"CKS OFI flipped bullish ({cks_ofi_norm:+.2f})")

            if top5_norm <= -0.10 or composite <= -0.08:
                favor.append(f"Book Ask Imbalance (top5={top5_norm:+.2f})")
            elif top5_norm >= 0.15 or composite >= 0.15:
                against.append(f"Book Imbalance flipped Bid-heavy (top5={top5_norm:+.2f})")

            if micro_bias < 0:
                favor.append(f"Micro-price bias bearish ({micro_bias:.3f})")
            elif micro_bias > 0.15 * eff_atr:
                against.append(f"Micro-price skewed above mid (+{micro_bias:.3f})")

            if absorption == "BEARISH_ABSORPTION" or delta_ratio <= 0.46:
                favor.append("Bearish Absorption" if absorption == "BEARISH_ABSORPTION" else f"Seller Delta ({delta_ratio:.2f})")
            elif absorption == "BULLISH_ABSORPTION" or delta_ratio >= 0.62:
                against.append("Bullish Absorption below" if absorption == "BULLISH_ABSORPTION" else f"Heavy Buyer Delta ({delta_ratio:.2f})")

            if eff_vpin >= 0.82 and cks_ofi_norm >= 0.20:
                against.append(f"Toxic VPIN buy squeeze ({eff_vpin:.2f})")
            if cancel_churn >= 0.55 and cks_ofi_norm >= 0.15:
                against.append(f"Spoof churn ({cancel_churn:.2f}) against SELL")

            if last_c is not None:
                co = float(last_c.get("open", current_price))
                cc = float(last_c.get("close", current_price))
                if cc < co:
                    favor.append("Current bar bearish body")
                elif (cc - co) >= 0.45 * eff_atr:
                    against.append("Strong bullish counter-candle forming")

        denom = max(float(len(favor) + len(against)), 4.0)
        thesis_score = round(max(-1.0, min(1.0, (len(favor) - 1.25 * len(against)) / denom)), 3)

        now = time.time()
        is_sustained_adverse = (len(against) >= 3 and thesis_score <= -0.45)
        if is_sustained_adverse:
            self._adverse_streaks[ticket] = self._adverse_streaks.get(ticket, 0) + 1
            if ticket not in self._last_adverse_first_ts:
                self._last_adverse_first_ts[ticket] = now
        else:
            self._adverse_streaks[ticket] = 0
            self._last_adverse_first_ts.pop(ticket, None)

        streak = self._adverse_streaks.get(ticket, 0)
        hold_secs = max(0.0, now - open_time) if open_time > 0 else 999.0

        rec_action = "MONITOR_NEUTRAL"
        suggested_sl: Optional[float] = None
        rationale = "Mixed post-entry microstructure; maintaining standard SL/TP plan."
        asset = _asset_family(symbol)

        # 1. In profit (+0.25x+ ATR) while opposing pressure builds -> shift SL to BE/profit-lock & wait
        if not no_sl_no_tp_mode and pnl_atr >= 0.25 and len(against) >= 2 and thesis_score < 0.0:
            if act == "BUY":
                target_lock = entry_price + (0.08 * eff_atr if pnl_atr < 1.1 else max(0.15 * eff_atr, pnl_dist - 0.55 * eff_atr))
                if target_lock < current_price and (current_sl <= 0 or target_lock > current_sl + 1e-6):
                    suggested_sl = round(target_lock, 2)
            else:
                target_lock = entry_price - (0.08 * eff_atr if pnl_atr < 1.1 else max(0.15 * eff_atr, pnl_dist - 0.55 * eff_atr))
                if target_lock > current_price and (current_sl <= 0 or target_lock < current_sl - 1e-6):
                    suggested_sl = round(target_lock, 2)

            if suggested_sl is not None:
                rec_action = "LOCK_TIGHT_DEFENSE"
                rationale = f"In profit (+{pnl_atr:.2f}x ATR) with {len(against)} warnings -> shifting SL to {suggested_sl:.2f} & waiting"

        # 2. Sustained total thesis breakdown (min hold + 3 consecutive checks + broken flow) -> Early Defensive Exit
        if (
            rec_action == "MONITOR_NEUTRAL"
            and hold_secs >= max(45.0, min_hold_seconds)
            and streak >= 3
            and len(against) >= 3
            and thesis_score <= -0.45
            and (pnl_atr <= -0.60 or (wall_broken and pnl_atr <= -0.35))
        ):
            rec_action = "EARLY_DEFENSIVE_EXIT"
            rationale = f"Thesis broken ({len(against)} opposing behaviors, streak={streak}, score={thesis_score:+.2f}): {', '.join(against[:2])}"

        # 3. Market unhealthy near flat or mild drawdown -> tighten SL closer defensively & wait calmly
        elif (
            rec_action == "MONITOR_NEUTRAL"
            and not no_sl_no_tp_mode
            and len(against) >= 2
            and thesis_score <= -0.25
            and pnl_atr < 0.25
        ):
            tight_room = max(0.90 * eff_atr, 2.50 if asset == "GOLD" else current_price * 0.0020)
            if act == "BUY":
                cand_sl = round(current_price - tight_room, 2)
                if cand_sl < current_price - 0.25 * eff_atr and (current_sl <= 0 or cand_sl > current_sl + 0.12 * eff_atr):
                    suggested_sl = cand_sl
            else:
                cand_sl = round(current_price + tight_room, 2)
                if cand_sl > current_price + 0.25 * eff_atr and (current_sl <= 0 or cand_sl < current_sl - 0.12 * eff_atr):
                    suggested_sl = cand_sl

            if suggested_sl is not None:
                rec_action = "SHIFT_SL_WAIT"
                rationale = f"Market looks unhealthy ({len(against)} warnings, score={thesis_score:+.2f}) -> shifting SL to {suggested_sl:.2f} & waiting"

        if rec_action == "MONITOR_NEUTRAL" and thesis_score >= 0.15:
            rec_action = "HOLD_FAVORABLE"
            rationale = f"Thesis intact (+{thesis_score:.2f}): {', '.join(favor[:2])}"

        state = TabulaPostEntryState(
            ticket=ticket,
            symbol=symbol,
            action=act,
            entry_price=entry_price,
            current_price=current_price,
            pnl_atr=pnl_atr,
            thesis_score=thesis_score,
            adverse_streak=streak,
            in_favor_reasons=favor,
            against_us_reasons=against,
            recommended_action=rec_action,
            suggested_sl=suggested_sl,
            rationale=rationale,
            updated_at=now,
        )

        # Attach to active asset roadmap if present
        if asset in self.roadmaps:
            self.roadmaps[asset].post_entry = state

        return state

    def clear_trade_tracking(self, ticket: int) -> None:
        self._adverse_streaks.pop(ticket, None)
        self._last_defense_sl_ts.pop(ticket, None)
        self._last_adverse_first_ts.pop(ticket, None)
