"""
Dynamic Risk Management Engine (The Shield).
Enforces:
1. Configured ATR SL / Fixed SL & 1:2+ Risk/Reward TP
2. Whale Order Block Anchoring (SL safely behind wall; never tighter than required SL room)
3. Break-Even Shift on Demand (move SL to entry at profit threshold)
4. Trailing Stop (activates at profit threshold, trails by configured ATR)
5. Position sizing based on Account Risk % and Max Drawdown Circuit Breaker
6. Single-entry position tracking
"""

from __future__ import annotations
import time
import logging
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field

from config.settings import RiskConfig, AppSettings
from algorithms.whale_strategy import TradeSignal
from algorithms.liquidity_walls import LiquidityWall

logger = logging.getLogger("VetegaBot.RiskManager")


@dataclass
class ManagedTrade:
    ticket: int
    symbol: str
    action: str  # 'BUY' or 'SELL'
    entry_price: float
    volume: float
    atr: float
    initial_sl: float
    initial_tp: float
    current_sl: float
    current_tp: float
    anchored_wall_price: Optional[float] = None
    anchored_wall_id: Optional[str] = None
    break_even_activated: bool = False
    trailing_activated: bool = False
    peak_profit_atr: float = 0.0
    highest_price: float = field(default=0.0)
    lowest_price: float = field(default=0.0)
    open_time: float = field(default_factory=time.time)
    sensor_entry_price: float = field(default=0.0)

    def __post_init__(self):
        self.highest_price = self.entry_price
        self.lowest_price = self.entry_price


class RiskManager:
    """
    Monitors all open positions and coordinates SL/TP calculations,
    break-even shifts, and ATR trailing stops.
    """

    def __init__(self, settings: AppSettings):
        self.settings = settings
        self.active_trades: Dict[int, ManagedTrade] = {}
        self.initial_balance: float = 0.0
        self.peak_balance: float = 0.0
        self._last_equity: float = 0.0
        self.is_circuit_breaker_tripped: bool = False

    @property
    def has_open_positions(self) -> bool:
        """Returns True if there is currently any open managed position."""
        return len(self.active_trades) > 0

    def update_account_state(self, balance: float, equity: float) -> bool:
        """
        Check drawdown against maximum drawdown limit.
        Returns True if trading is permitted, False if circuit breaker is tripped.
        """
        if self.initial_balance <= 0:
            self.initial_balance = balance
            self.peak_balance = max(balance, equity)
            self._last_equity = equity
            return True

        self.peak_balance = max(self.peak_balance, balance, equity)
        self._last_equity = equity
        if self.peak_balance > 0:
            current_drawdown_pct = ((self.peak_balance - equity) / self.peak_balance) * 100.0
            if current_drawdown_pct >= self.settings.risk.max_drawdown_pct:
                if not self.is_circuit_breaker_tripped:
                    logger.critical(
                        f"CIRCUIT BREAKER TRIPPED! Drawdown {current_drawdown_pct:.2f}% "
                        f"exceeded max allowed {self.settings.risk.max_drawdown_pct:.2f}%. Halting new trades!"
                    )
                    self.is_circuit_breaker_tripped = True
                return False

        self.is_circuit_breaker_tripped = False
        return True

    def calculate_trade_parameters(
        self,
        signal: TradeSignal,
        account_balance: float,
    ) -> Dict[str, Any]:
        """
        Calculate Stop Loss, Take Profit, and Lot Size for an incoming signal.
        Ensures BUY/SELL Stop Loss is never too small / squeezed, respecting user-fixed SL.
        """
        entry_price = signal.price

        # Detect symbol characteristics
        sym = (getattr(signal, "mt5_symbol", "") or getattr(signal, "symbol", "")).upper()
        is_gold = "XAU" in sym or "GOLD" in sym or "PAXG" in sym

        # ATR fallback (Gold 1m/5m ATR is typically $1.50 - $4.00, whereas BTC is 0.2% = ~$120)
        atr_fallback = 1.50 if is_gold else (entry_price * 0.0020)
        atr = max(signal.atr, atr_fallback)
        sl_mult = self.settings.risk.sl_atr_mult
        tp_mult = self.settings.risk.tp_atr_mult
        move_scale = max(0.85, min(2.4, float(getattr(signal, "move_scale", 1.0))))

        # Dynamic SL & TP scaling based on potential move scale
        sl_scale = min(1.35, 0.85 + 0.30 * move_scale) if move_scale > 1.0 else 1.0
        target_tp_distance = tp_mult * move_scale * atr
        if is_gold and float(getattr(signal, "target_reach_price", 0.0) or 0.0) <= 0:
            # Cap extreme uncalibrated multi-ATR Gold targets so TP stays intraday-achievable
            target_tp_distance = min(target_tp_distance, max(14.0, atr * 6.0))

        # Check for user-fixed SL distance in points/USD
        fixed_sl_dist = getattr(self.settings.risk, "fixed_sl_distance", None)
        if fixed_sl_dist is not None and fixed_sl_dist > 0:
            target_sl_distance = float(fixed_sl_dist)
        else:
            target_sl_distance = sl_mult * sl_scale * atr

        # Safety minimum & maximum SL distance (prevents 5s noise stop-outs AND excessive blowouts;
        # scales cleanly from $5.50 on 1m Gold up to ~2.2x 15m ATR capped at 0.45% of spot)
        min_safe_sl_distance = max(0.6 * atr, 1.50 if is_gold else entry_price * 0.0010)
        gold_max_cap = min(max(entry_price * 0.0045, 5.50), max(5.50, 2.2 * atr)) if entry_price > 0 else max(5.50, 2.2 * atr)
        max_safe_sl_distance = gold_max_cap if is_gold else (entry_price * 0.012)
        target_sl_distance = max(target_sl_distance, min_safe_sl_distance)
        if fixed_sl_dist is None or fixed_sl_dist <= 0:
            target_sl_distance = min(target_sl_distance, max_safe_sl_distance)

        action = getattr(signal, "signal_type", getattr(signal, "action", "BUY")).upper()
        abs_extreme = float(getattr(signal, "absorption_extreme_price", 0.0) or 0.0)
        sig_model = str(getattr(signal, "model", "") or "")
        wall_p = float(getattr(signal, "wall_price", 0.0) or 0.0)
        target_reach = float(getattr(signal, "target_reach_price", 0.0) or 0.0)
        use_day_trader_bracket = (
            sig_model == "DAY_TRADER_AUTO_ORB"
            and (not fixed_sl_dist or fixed_sl_dist <= 0)
            and (
                (action == "BUY" and 0 < wall_p < entry_price < target_reach)
                or (action == "SELL" and 0 < target_reach < entry_price < wall_p)
            )
        )

        if use_day_trader_bracket:
            # Honor 11-Skill DayTrader ExitPlanner/TimeMachine validated SL & 2.5R TP exact bracket
            final_sl = wall_p
            final_tp = target_reach
            sl_distance = abs(entry_price - final_sl)
        else:
            if action == "BUY":
                base_sl = entry_price - target_sl_distance
                final_tp = entry_price + target_tp_distance

                # V3 Absorption Wick SL: P_absorption_low - (0.5 * ATR14)
                if abs_extreme > 0 and abs_extreme < entry_price:
                    abs_sl = abs_extreme - (0.5 * atr)
                    base_sl = max(min(abs_sl, base_sl), entry_price - (3.5 * atr))

                # Anchored to wall: place SL below Bid Wall
                # CRITICAL FIX: The SL must NEVER be squeezed tighter than target_sl_distance!
                if self.settings.risk.anchor_sl_to_wall and signal.wall_price > 0 and signal.wall_price < entry_price:
                    wall_sl = signal.wall_price - (0.2 * atr)
                    # If wall is deeper than base_sl, anchor safely behind the wall (capped at max_safe_sl_distance)
                    final_sl = max(min(wall_sl, base_sl), entry_price - min(3.5 * atr, max_safe_sl_distance))
                else:
                    final_sl = base_sl

            else:  # SELL
                base_sl = entry_price + target_sl_distance
                final_tp = entry_price - target_tp_distance

                # V3 Absorption Wick SL: P_absorption_high + (0.5 * ATR14)
                if abs_extreme > entry_price:
                    abs_sl = abs_extreme + (0.5 * atr)
                    base_sl = min(max(abs_sl, base_sl), entry_price + (3.5 * atr))

                # Anchored to wall: place SL above Ask Wall
                # CRITICAL FIX: The SL must NEVER be squeezed tighter than target_sl_distance!
                if self.settings.risk.anchor_sl_to_wall and signal.wall_price > 0 and signal.wall_price > entry_price:
                    wall_sl = signal.wall_price + (0.2 * atr)
                    # If wall is higher than base_sl, anchor safely behind the wall (capped at max_safe_sl_distance)
                    final_sl = min(max(wall_sl, base_sl), entry_price + min(3.5 * atr, max_safe_sl_distance))
                else:
                    final_sl = base_sl

            # Calculate lot size
            sl_distance = abs(entry_price - final_sl)
            if sl_distance <= 0:
                sl_distance = target_sl_distance

            # Optimize TP using structural market reach (opposing liquidity wall / liquidation pool)
            min_rr_dist = max(1.8 * sl_distance, target_sl_distance * 1.5)
            if action == "BUY" and target_reach > entry_price:
                reach_dist = target_reach - entry_price
                if min_rr_dist <= reach_dist <= (8.5 * atr):
                    final_tp = target_reach
            elif action == "SELL" and 0 < target_reach < entry_price:
                reach_dist = entry_price - target_reach
                if min_rr_dist <= reach_dist <= (8.5 * atr):
                    final_tp = target_reach

            # Guarantee minimum Risk:Reward distance
            if action == "BUY" and (final_tp - entry_price) < min_rr_dist:
                final_tp = entry_price + min_rr_dist
            elif action == "SELL" and (entry_price - final_tp) < min_rr_dist:
                final_tp = entry_price - min_rr_dist

        if self.settings.risk.fixed_lot_size is not None and self.settings.risk.fixed_lot_size > 0:
            lot_size = self.settings.risk.fixed_lot_size
        else:
            # Dynamic position sizing: Fractional Kelly + Smooth Institutional Drawdown Brake
            # For Gold (XAUUSD) on MT5: 1 standard lot = 100 troy oz (contract_size = 100)
            # For Crypto CFDs (e.g. BTCUSD): contract_size is typically 1.0
            contract_size = 100.0 if is_gold else 1.0
            risk_usd = account_balance * (self.settings.risk.risk_per_trade_pct / 100.0)
            if self.peak_balance > 0:
                ref_eq = min(account_balance, self._last_equity) if self._last_equity > 0 else account_balance
                dd_pct = max(0.0, ((self.peak_balance - ref_eq) / self.peak_balance) * 100.0)
                if dd_pct > 1.0:
                    max_dd = max(float(self.settings.risk.max_drawdown_pct or 10.0), 1.0)
                    dd_scale = max(0.25, 1.0 - (dd_pct / max_dd))
                    risk_usd *= dd_scale
            loss_per_lot = sl_distance * contract_size
            lot_size = risk_usd / loss_per_lot if loss_per_lot > 0 else 0.01

            # Clamp to broker limits
            lot_size = max(0.01, round(lot_size, 2))
            # Safety cap
            max_cap = 5.0 if is_gold else 1.0
            lot_size = min(lot_size, max_cap)

        rr_ratio = round(abs(final_tp - entry_price) / sl_distance, 2) if sl_distance > 0 else 2.0

        # No SL / No TP / No Break-Even mode: keep lot_size calculation, send 0.0 stops to MT5
        if getattr(self.settings.risk, "no_sl_no_tp_mode", False):
            return {
                "sl": 0.0,
                "tp": 0.0,
                "lot_size": lot_size,
                "atr": atr,
                "sl_distance": round(sl_distance, 2),
                "target_reach": 0.0,
                "rr_ratio": 0.0,
                "anchored_wall_price": None,
                "anchored_wall_id": None,
            }

        allow_wall_anchor = self.settings.risk.anchor_sl_to_wall and not use_day_trader_bracket
        return {
            "sl": round(final_sl, 2),
            "tp": round(final_tp, 2),
            "lot_size": lot_size,
            "atr": atr,
            "sl_distance": round(sl_distance, 2),
            "target_reach": round(final_tp, 2),
            "rr_ratio": rr_ratio,
            "anchored_wall_price": signal.wall_price if allow_wall_anchor else None,
            "anchored_wall_id": signal.anchored_wall_id if allow_wall_anchor else None,
        }


    def register_trade(
        self,
        ticket: int,
        symbol: str,
        action: str,
        entry_price: float,
        volume: float,
        atr: float,
        sl: float,
        tp: float,
        anchored_wall_price: Optional[float] = None,
        anchored_wall_id: Optional[str] = None,
        sensor_entry_price: float = 0.0,
    ) -> ManagedTrade:
        trade = ManagedTrade(
            ticket=ticket,
            symbol=symbol,
            action=action.upper(),
            entry_price=entry_price,
            volume=volume,
            atr=atr,
            initial_sl=sl,
            initial_tp=tp,
            current_sl=sl,
            current_tp=tp,
            anchored_wall_price=anchored_wall_price,
            anchored_wall_id=anchored_wall_id,
            sensor_entry_price=sensor_entry_price if sensor_entry_price > 0 else entry_price,
        )
        self.active_trades[ticket] = trade
        logger.info(f"Registered trade #{ticket} ({action} {volume} {symbol} @ {entry_price}) into Risk Manager (SL: {sl}, TP: {tp})")
        return trade

    def remove_trade(self, ticket: int) -> Optional[ManagedTrade]:
        return self.active_trades.pop(ticket, None)

    @staticmethod
    def _asset_family(symbol: str) -> str:
        s = (symbol or "").upper().strip()
        if any(tok in s for tok in ("XAU", "GOLD", "PAXG", "GC=F")):
            return "GOLD"
        if "BTC" in s:
            return "BTC"
        return s

    def evaluate_price_tick(
        self,
        current_price: float,
        symbol: Optional[str] = None,
        prices_by_symbol: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Evaluate active positions against:
        1. Break-even shift at configured ATR profit (if enabled)
        2. Trailing stop update at configured ATR profit
        Matches each trade strictly to its own symbol's price when symbol/prices_by_symbol is supplied.
        """
        modifications: List[Dict[str, Any]] = []

        # In No-SL / No-TP / No-BE mode, positions stay open without SL/TP/BE/Trailing until trend-cross exit
        if getattr(self.settings.risk, "no_sl_no_tp_mode", False):
            return modifications

        enable_be = getattr(self.settings.risk, "enable_break_even", True)
        target_family = self._asset_family(symbol) if symbol else None

        for ticket, trade in list(self.active_trades.items()):
            atr = trade.atr
            if atr <= 0:
                continue

            if prices_by_symbol is not None:
                tick_price = float(prices_by_symbol.get(trade.symbol, 0.0) or 0.0)
                if tick_price <= 0:
                    continue
            else:
                if target_family is not None and self._asset_family(trade.symbol) != target_family:
                    continue
                tick_price = current_price
                if tick_price <= 0:
                    continue

            be_mult = self.settings.risk.be_shift_atr_mult
            trail_start_mult = self.settings.risk.trail_start_atr_mult
            trail_dist_mult = self.settings.risk.trail_distance_atr_mult

            if trade.action == "BUY":
                trade.highest_price = max(trade.highest_price, tick_price)
                profit_distance = tick_price - trade.entry_price
                profit_in_atr = profit_distance / atr
                trade.peak_profit_atr = max(trade.peak_profit_atr, profit_in_atr)

                # Profit-securing close on deep pullback after solid gain (protects banked profit)
                if (
                    (trade.peak_profit_atr >= 2.0 and profit_in_atr >= 0.8 and profit_in_atr <= (trade.peak_profit_atr * 0.62))
                    or (enable_be and trade.break_even_activated and trade.peak_profit_atr >= 1.45 and 0.40 <= profit_in_atr <= (trade.peak_profit_atr * 0.48))
                ):
                    modifications.append({
                        "action": "CLOSE_PROFIT",
                        "ticket": ticket,
                        "eval_price": tick_price,
                        "new_sl": trade.current_sl,
                        "new_tp": trade.current_tp,
                        "reason": f"Profit secured & closed on pullback (Peak: +{trade.peak_profit_atr:.1f}x ATR -> Now: +{profit_in_atr:.1f}x ATR)",
                    })
                    continue

                prev_sl = trade.current_sl
                prev_be = trade.break_even_activated
                prev_trail = trade.trailing_activated
                best_sl = trade.current_sl
                mod_reason = ""

                # Rule 3: Break-even shift (only if enable_break_even is True)
                be_lock = getattr(self.settings.risk, "be_profit_lock_atr", 0.0)
                if enable_be and profit_in_atr >= be_mult and not trade.break_even_activated:
                    new_sl = trade.entry_price + (be_lock * atr)
                    if new_sl > best_sl:
                        trade.break_even_activated = True
                        best_sl = new_sl
                        mod_reason = f"Break-Even shift (+{profit_in_atr:.1f}x ATR profit reached)"

                # Rule 3b: Tiered intermediate profit lock (+0.45x ATR) before trailing engages
                if enable_be and trade.break_even_activated and profit_in_atr >= max(1.4, be_mult + 0.45):
                    step_sl = trade.entry_price + (max(be_lock, 0.45) * atr)
                    if step_sl > best_sl and step_sl < tick_price:
                        best_sl = step_sl
                        mod_reason = mod_reason or f"Step Profit Lock (+{profit_in_atr:.1f}x ATR profit)"

                # Rule 4: Dynamic Trailing stop (tightens when capturing big trends >= 3.5x ATR)
                if profit_in_atr >= trail_start_mult:
                    trade.trailing_activated = True
                    eff_dist = max(0.45, trail_dist_mult * 0.70) if profit_in_atr >= 3.5 else trail_dist_mult
                    trail_sl = trade.highest_price - (eff_dist * atr)
                    if trail_sl > best_sl:
                        best_sl = trail_sl
                        mod_reason = f"Trailing stop updated (Price: {tick_price:.2f}, High: {trade.highest_price:.2f})"

                if best_sl > prev_sl:
                    trade.current_sl = best_sl
                    modifications.append({
                        "action": "MODIFY",
                        "ticket": ticket,
                        "eval_price": tick_price,
                        "new_sl": round(best_sl, 2),
                        "new_tp": trade.current_tp,
                        "prev_sl": prev_sl,
                        "prev_be": prev_be,
                        "prev_trail": prev_trail,
                        "reason": mod_reason,
                    })

            elif trade.action == "SELL":
                trade.lowest_price = min(trade.lowest_price, tick_price)
                profit_distance = trade.entry_price - tick_price
                profit_in_atr = profit_distance / atr
                trade.peak_profit_atr = max(trade.peak_profit_atr, profit_in_atr)

                # Profit-securing close on deep pullback after solid gain
                if (
                    (trade.peak_profit_atr >= 2.0 and profit_in_atr >= 0.8 and profit_in_atr <= (trade.peak_profit_atr * 0.62))
                    or (enable_be and trade.break_even_activated and trade.peak_profit_atr >= 1.45 and 0.40 <= profit_in_atr <= (trade.peak_profit_atr * 0.48))
                ):
                    modifications.append({
                        "action": "CLOSE_PROFIT",
                        "ticket": ticket,
                        "eval_price": tick_price,
                        "new_sl": trade.current_sl,
                        "new_tp": trade.current_tp,
                        "reason": f"Profit secured & closed on pullback (Peak: +{trade.peak_profit_atr:.1f}x ATR -> Now: +{profit_in_atr:.1f}x ATR)",
                    })
                    continue

                prev_sl = trade.current_sl
                prev_be = trade.break_even_activated
                prev_trail = trade.trailing_activated
                best_sl = trade.current_sl
                mod_reason = ""

                # Rule 3: Break-even shift (only if enable_break_even is True)
                be_lock = getattr(self.settings.risk, "be_profit_lock_atr", 0.0)
                if enable_be and profit_in_atr >= be_mult and not trade.break_even_activated:
                    new_sl = trade.entry_price - (be_lock * atr)
                    if new_sl < best_sl or best_sl == 0:
                        trade.break_even_activated = True
                        best_sl = new_sl
                        mod_reason = f"Break-Even shift (+{profit_in_atr:.1f}x ATR profit reached)"

                # Rule 3b: Tiered intermediate profit lock (+0.45x ATR) before trailing engages
                if enable_be and trade.break_even_activated and profit_in_atr >= max(1.4, be_mult + 0.45):
                    step_sl = trade.entry_price - (max(be_lock, 0.45) * atr)
                    if (step_sl < best_sl or best_sl == 0) and step_sl > tick_price:
                        best_sl = step_sl
                        mod_reason = mod_reason or f"Step Profit Lock (+{profit_in_atr:.1f}x ATR profit)"

                # Rule 4: Dynamic Trailing stop (tightens when capturing big trends >= 3.5x ATR)
                if profit_in_atr >= trail_start_mult:
                    trade.trailing_activated = True
                    eff_dist = max(0.45, trail_dist_mult * 0.70) if profit_in_atr >= 3.5 else trail_dist_mult
                    trail_sl = trade.lowest_price + (eff_dist * atr)
                    if trail_sl < best_sl or best_sl == 0:
                        best_sl = trail_sl
                        mod_reason = f"Trailing stop updated (Price: {tick_price:.2f}, Low: {trade.lowest_price:.2f})"

                if best_sl != prev_sl and (best_sl < prev_sl or prev_sl == 0):
                    trade.current_sl = best_sl
                    modifications.append({
                        "action": "MODIFY",
                        "ticket": ticket,
                        "eval_price": tick_price,
                        "new_sl": round(best_sl, 2),
                        "new_tp": trade.current_tp,
                        "prev_sl": prev_sl,
                        "prev_be": prev_be,
                        "prev_trail": prev_trail,
                        "reason": mod_reason,
                    })

        return modifications

    def check_wall_cancellation(
        self,
        pulled_wall: LiquidityWall,
    ) -> List[int]:
        """
        Check if any open trade was anchored to this pulled/cancelled wall.
        Returns list of tickets that must be closed immediately.
        """
        if not self.settings.whale.exit_on_wall_pull:
            return []

        tickets_to_close: List[int] = []
        wall_id = f"{pulled_wall.wall_type}_{pulled_wall.price}"

        for ticket, trade in list(self.active_trades.items()):
            if trade.anchored_wall_id == wall_id or (
                trade.anchored_wall_price and abs(trade.anchored_wall_price - pulled_wall.price) < 1.0
            ):
                logger.warning(
                    f"ANCHORED WALL CANCELLED! Wall @ {pulled_wall.price} pulled. "
                    f"Triggering protective emergency exit for ticket #{ticket}!"
                )
                tickets_to_close.append(ticket)

        return tickets_to_close
