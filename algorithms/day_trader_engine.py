"""
Autonomous Day-Trader Engine (Gold XAUUSD & Bitcoin BTCUSD).

Runs the 11 Strictly Separated Day-Trader Skills (Scanner, News, ORB Entry Timer,
Exit SL/TP Planner, Monte Carlo Time Machine, Budget Lot Sizer, Risk Check,
MT5 Broker Ticket, Global Session Clock, Macro/Vol Analyst, Smart Flow Sweep)
using MultiSourceCandleProvider (Exness MT5 -> Bybit -> Coinbase -> Binance -> Yahoo -> Stooq)
so Gold and Bitcoin stay operational even if any single venue is blocked.

Completely isolated from the Main Strategy (Whale/Gold Order Flow) so both systems
remain separated while each can independently generate and execute entries.
"""

from __future__ import annotations
import json
import logging
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config.settings import AppSettings
from algorithms.whale_strategy import TradeSignal
from algorithms.day_trader_data import CandleFetchResult, MultiSourceCandleProvider
from algorithms.day_trader_skills import DayTraderSkillSuite

logger = logging.getLogger("VetegaBot.DayTraderEngine")


class DayTraderAutoEngine:
    """
    24/7 Autonomous Session ORB & 11-Skill Day-Trading Engine for Gold (XAUUSD) & Bitcoin (BTCUSD).
    """

    def __init__(self, settings: AppSettings, bridge: Optional[Any] = None):
        self.settings = settings
        self._consumed_sessions: Dict[str, str] = {}  # mt5_symbol -> "YYYY-MM-DD_SESSION"
        self._last_eval_time: float = 0.0
        self.latest_plans: Dict[str, Dict[str, Any]] = {}
        self.latest_skill_reports: Dict[str, Dict[str, Any]] = {}
        self.provider = MultiSourceCandleProvider(bridge=bridge)
        self.skill_suite = DayTraderSkillSuite(provider=self.provider)

    def attach_bridge(self, bridge: Optional[Any]) -> None:
        """Attach live MT5 bridge so the 11 skills prioritize direct broker candles."""
        self.provider.bridge = bridge

    @staticmethod
    def _session_key(ts: float) -> Tuple[str, int]:
        """Return (YYYY-MM-DD_SESSION, session_start_hour_utc) for Asia/London/NY."""
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        h = dt.hour
        if 0 <= h < 7:
            return f"{dt.strftime('%Y-%m-%d')}_ASIA", 0
        elif 7 <= h < 13:
            return f"{dt.strftime('%Y-%m-%d')}_LONDON", 7
        else:
            return f"{dt.strftime('%Y-%m-%d')}_NY", 13

    @staticmethod
    def _fast_time_machine_odds(
        action: str,
        entry: float,
        sl: float,
        tp: float,
        candles: List[Dict[str, Any]],
        replays: int = 500,
    ) -> float:
        """
        Fast Monte Carlo replay using recent candle returns to estimate P(Target before Stop).
        """
        if len(candles) < 10 or entry <= 0:
            return 0.50
        returns = []
        for c in candles[-40:]:
            o = float(c.get("open", 0.0))
            cl = float(c.get("close", 0.0))
            if o > 0:
                returns.append((cl - o) / o)
        if not returns:
            return 0.50

        rng = random.Random(42)
        wins = 0
        losses = 0
        for _ in range(replays):
            p = entry
            for _step in range(16):  # up to 4 hours on 15m bars
                p = p * (1.0 + rng.choice(returns))
                if action == "BUY":
                    if p <= sl:
                        losses += 1
                        break
                    if p >= tp:
                        wins += 1
                        break
                else:
                    if p >= sl:
                        losses += 1
                        break
                    if p <= tp:
                        wins += 1
                        break
        decided = wins + losses
        return round(wins / decided, 3) if decided > 0 else 0.50

    def evaluate_with_11_skills(
        self,
        crypto_symbol: str,
        mt5_symbol: str,
        fallback_candles: Optional[List[Dict[str, Any]]] = None,
        account_balance: float = 500.0,
        write_plan: bool = True,
        run_news_check: bool = True,
        min_p_target: float = 0.40,
        consume_session: bool = True,
    ) -> Tuple[Optional[TradeSignal], Dict[str, Any], List[Dict[str, float]]]:
        """
        Run the separated 11-skill pipeline with multi-source candle fallback.
        Returns (TradeSignal or None, full 11-skill report dict, candles used).
        """
        candles_res = self.provider.fetch_candles(
            mt5_symbol,
            timeframe="15m",
            count=55,
            fallback_candles=fallback_candles,
        )
        if not candles_res.ok:
            empty_report = {
                "symbol": mt5_symbol,
                "source": "NONE",
                "attempts": candles_res.attempts,
                "skills": {},
                "approved_plan": None,
            }
            self.latest_skill_reports[mt5_symbol] = empty_report
            return None, empty_report, []

        report = self.skill_suite.evaluate_pipeline(
            symbol=mt5_symbol,
            candles_res=candles_res,
            account_balance=account_balance,
            fixed_lot_size=getattr(self.settings.risk, "fixed_lot_size", None),
            risk_pct=float(getattr(self.settings.risk, "risk_per_trade_pct", 1.8) or 1.8),
            replays=500,
            min_p_target=min_p_target,
            write_files=write_plan,
            run_news_check=run_news_check,
        )
        report["attempts"] = candles_res.attempts
        self.latest_skill_reports[mt5_symbol] = report

        plan = report.get("approved_plan")
        if not plan:
            return None, report, candles_res.candles

        sess_key = str(plan.get("session") or "")
        if sess_key and self._consumed_sessions.get(mt5_symbol) == sess_key:
            return None, report, candles_res.candles

        self.latest_plans[mt5_symbol] = plan
        if consume_session and sess_key:
            self._consumed_sessions[mt5_symbol] = sess_key

        action = str(plan["side"]).upper()
        cur_close = float(plan["entry"])
        sl_price = float(plan["stop"])
        tp_price = float(plan["target"])
        atr = float(plan.get("atr") or 1.5)
        p_win = float(plan.get("p_target") or 0.50)

        reason = (
            f"[11-SKILL ORB {sess_key} | {candles_res.source}] {action} {mt5_symbol} @ {cur_close:.2f} | "
            f"OR=[{plan.get('or_low', 0):.2f}, {plan.get('or_high', 0):.2f}] | "
            f"SL={sl_price:.2f} | TP={tp_price:.2f} | WinOdds={p_win:.0%}"
        )
        logger.info(reason)

        sig = TradeSignal(
            signal_type=action,
            symbol=crypto_symbol,
            mt5_symbol=mt5_symbol,
            price=cur_close,
            atr=atr,
            wall_price=sl_price,
            wall_volume=0.0,
            wall_notional=0.0,
            wall_type="BID" if action == "BUY" else "ASK",
            imbalance_ratio=3.0,
            normalized_imbalance=0.45 if action == "BUY" else -0.45,
            reason=reason,
            confidence=min(0.92, 0.55 + p_win * 0.4),
            model="DAY_TRADER_AUTO_ORB",
            move_scale=1.4,
            target_reach_price=tp_price,
            reach_reason=f"11-Skill 2.5R ORB Target ({sess_key}, {candles_res.source})",
        )
        return sig, report, candles_res.candles

    def evaluate_candles(
        self,
        crypto_symbol: str,
        mt5_symbol: str,
        candles: List[Dict[str, Any]],
        atr: float,
        write_plan: bool = True,
    ) -> Optional[TradeSignal]:
        """
        Evaluate supplied candles directly for a Session Opening Range Breakout (BUY or SELL).
        Kept cleanly compatible with direct candle callers and unit tests.
        """
        if not candles or len(candles) < 8 or atr <= 0:
            return None

        last_c = candles[-1]
        cur_ts = float(last_c.get("timestamp", last_c.get("time", time.time())))
        sess_key, sess_start_h = self._session_key(cur_ts)

        # Already traded this session's ORB for this symbol
        if self._consumed_sessions.get(mt5_symbol) == sess_key:
            return None

        # Gather bars from the current session's opening 30-45 mins (first 2-3 bars)
        dt_cur = datetime.fromtimestamp(cur_ts, tz=timezone.utc)
        sess_start_ts = datetime(dt_cur.year, dt_cur.month, dt_cur.day, sess_start_h, 0, tzinfo=timezone.utc).timestamp()

        sess_bars = [
            c for c in candles
            if float(c.get("timestamp", c.get("time", 0.0))) >= sess_start_ts
        ]
        # Need at least 2 OR bars + 1 breakout bar
        if len(sess_bars) < 3:
            or_bars = candles[-10:-7]
        else:
            or_bars = sess_bars[:2]

        or_high = max(float(c.get("high", 0.0)) for c in or_bars)
        or_low = min(float(c.get("low", 0.0)) for c in or_bars)
        or_mid = (or_high + or_low) / 2.0
        cur_close = float(last_c.get("close", 0.0))

        if or_high <= or_low or cur_close <= 0:
            return None

        is_gold = "XAU" in mt5_symbol.upper() or "GOLD" in mt5_symbol.upper()
        min_sl = max(1.2 * atr, 2.00 if is_gold else cur_close * 0.0015)
        max_sl = 5.50 if is_gold else (cur_close * 0.012)

        action = None
        if cur_close > or_high:
            action = "BUY"
            raw_sl_dist = max(cur_close - or_mid, min_sl)
            sl_dist = min(raw_sl_dist, max_sl)
            sl_price = round(cur_close - sl_dist, 2)
            tp_price = round(cur_close + (2.5 * sl_dist), 2)
        elif cur_close < or_low:
            action = "SELL"
            raw_sl_dist = max(or_mid - cur_close, min_sl)
            sl_dist = min(raw_sl_dist, max_sl)
            sl_price = round(cur_close + sl_dist, 2)
            tp_price = round(cur_close - (2.5 * sl_dist), 2)

        if not action:
            return None

        p_win = self._fast_time_machine_odds(action, cur_close, sl_price, tp_price, candles)
        if p_win < 0.38:
            return None

        plan_dict = {
            "symbol": mt5_symbol,
            "yahoo_symbol": "GC=F" if is_gold else "BTC-USD",
            "side": action.lower(),
            "entry": round(cur_close, 2),
            "stop": sl_price,
            "target": tp_price,
            "or_high": round(or_high, 2),
            "or_low": round(or_low, 2),
            "session": sess_key,
            "p_target": p_win,
            "updated_at": time.time(),
        }
        self.latest_plans[mt5_symbol] = plan_dict

        if write_plan:
            try:
                trader_dir = Path.cwd() / "trader"
                trader_dir.mkdir(parents=True, exist_ok=True)
                (trader_dir / "plan.json").write_text(json.dumps(plan_dict, indent=2), encoding="utf-8")
                (trader_dir / "timemachine.json").write_text(json.dumps({
                    "symbol": mt5_symbol,
                    "monte_carlo": {
                        "p_target": p_win,
                        "p_stop": round(1.0 - p_win, 3),
                        "p_neither": 0.0,
                    },
                }, indent=2), encoding="utf-8")
            except Exception:
                pass

        self._consumed_sessions[mt5_symbol] = sess_key
        reason = (
            f"[DAY TRADER ORB {sess_key}] {action} {mt5_symbol} @ {cur_close:.2f} | "
            f"OR=[{or_low:.2f}, {or_high:.2f}] | SL={sl_price:.2f} | TP={tp_price:.2f} | WinOdds={p_win:.0%}"
        )
        logger.info(reason)

        return TradeSignal(
            signal_type=action,
            symbol=crypto_symbol,
            mt5_symbol=mt5_symbol,
            price=cur_close,
            atr=atr,
            wall_price=sl_price,
            wall_volume=0.0,
            wall_notional=0.0,
            wall_type="BID" if action == "BUY" else "ASK",
            imbalance_ratio=3.0,
            normalized_imbalance=0.45 if action == "BUY" else -0.45,
            reason=reason,
            confidence=min(0.92, 0.55 + p_win * 0.4),
            model="DAY_TRADER_AUTO_ORB",
            move_scale=1.4,
            target_reach_price=tp_price,
            reach_reason=f"DayTrader 2.5R ORB Target ({sess_key})",
        )
