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
            return True

        self.peak_balance = max(self.peak_balance, balance, equity)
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

        # ATR fallback (Gold 1m/5m ATR is typically $1.20 - $4.00, whereas BTC is 0.2% = ~$120)
        atr_fallback = 1.20 if is_gold else (entry_price * 0.0020)
        atr = max(signal.atr, atr_fallback)
        sl_mult = self.settings.risk.sl_atr_mult
        tp_mult = self.settings.risk.tp_atr_mult

        # Check for user-fixed SL distance in points/USD
        fixed_sl_dist = getattr(self.settings.risk, "fixed_sl_distance", None)
        if fixed_sl_dist is not None and fixed_sl_dist > 0:
            target_sl_distance = float(fixed_sl_dist)
        else:
            target_sl_distance = sl_mult * atr

        # Safety minimum distance
        min_safe_sl_distance = max(0.4 * atr, 0.50 if is_gold else entry_price * 0.0010)
        target_sl_distance = max(target_sl_distance, min_safe_sl_distance)

        action = getattr(signal, "signal_type", getattr(signal, "action", "BUY")).upper()

        if action == "BUY":
            base_sl = entry_price - target_sl_distance
            final_tp = entry_price + (tp_mult * atr)

            # Anchored to wall: place SL below Bid Wall
            # CRITICAL FIX: The SL must NEVER be squeezed tighter than target_sl_distance!
            if self.settings.risk.anchor_sl_to_wall and signal.wall_price > 0 and signal.wall_price < entry_price:
                wall_sl = signal.wall_price - (0.2 * atr)
                # If wall is deeper than base_sl, anchor safely behind the wall (with a 3.5x ATR max cap)
                final_sl = max(min(wall_sl, base_sl), entry_price - (3.5 * atr))
            else:
                final_sl = base_sl

        else:  # SELL
            base_sl = entry_price + target_sl_distance
            final_tp = entry_price - (tp_mult * atr)

            # Anchored to wall: place SL above Ask Wall
            # CRITICAL FIX: The SL must NEVER be squeezed tighter than target_sl_distance!
            if self.settings.risk.anchor_sl_to_wall and signal.wall_price > 0 and signal.wall_price > entry_price:
                wall_sl = signal.wall_price + (0.2 * atr)
                # If wall is higher than base_sl, anchor safely behind the wall (with a 3.5x ATR max cap)
                final_sl = min(max(wall_sl, base_sl), entry_price + (3.5 * atr))
            else:
                final_sl = base_sl

        # Calculate lot size
        sl_distance = abs(entry_price - final_sl)
        if sl_distance <= 0:
            sl_distance = target_sl_distance

        if self.settings.risk.fixed_lot_size is not None and self.settings.risk.fixed_lot_size > 0:
            lot_size = self.settings.risk.fixed_lot_size
        else:
            # Dynamic position sizing: Risk % of balance
            # For Gold (XAUUSD) on MT5: 1 standard lot = 100 troy oz (contract_size = 100)
            # For Crypto CFDs (e.g. BTCUSD): contract_size is typically 1.0
            contract_size = 100.0 if is_gold else 1.0
            risk_usd = account_balance * (self.settings.risk.risk_per_trade_pct / 100.0)
            loss_per_lot = sl_distance * contract_size
            lot_size = risk_usd / loss_per_lot if loss_per_lot > 0 else 0.01

            # Clamp to broker limits
            lot_size = max(0.01, round(lot_size, 2))
            # Safety cap
            max_cap = 5.0 if is_gold else 1.0
            lot_size = min(lot_size, max_cap)

        return {
            "sl": round(final_sl, 2),
            "tp": round(final_tp, 2),
            "lot_size": lot_size,
            "atr": atr,
            "sl_distance": round(sl_distance, 2),
            "anchored_wall_price": signal.wall_price if self.settings.risk.anchor_sl_to_wall else None,
            "anchored_wall_id": signal.anchored_wall_id if self.settings.risk.anchor_sl_to_wall else None,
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
        )
        self.active_trades[ticket] = trade
        logger.info(f"Registered trade #{ticket} ({action} {volume} {symbol} @ {entry_price}) into Risk Manager (SL: {sl}, TP: {tp})")
        return trade

    def remove_trade(self, ticket: int) -> Optional[ManagedTrade]:
        return self.active_trades.pop(ticket, None)

    def evaluate_price_tick(
        self,
        current_price: float,
    ) -> List[Dict[str, Any]]:
        """
        Evaluate all active positions against:
        1. Break-even shift at configured ATR profit
        2. Trailing stop update at configured ATR profit
        Returns list of modification actions: [{'ticket': int, 'new_sl': float, 'new_tp': float, 'reason': str}]
        """
        modifications: List[Dict[str, Any]] = []

        for ticket, trade in list(self.active_trades.items()):
            atr = trade.atr
            if atr <= 0:
                continue

            be_mult = self.settings.risk.be_shift_atr_mult
            trail_start_mult = self.settings.risk.trail_start_atr_mult
            trail_dist_mult = self.settings.risk.trail_distance_atr_mult

            if trade.action == "BUY":
                trade.highest_price = max(trade.highest_price, current_price)
                profit_distance = current_price - trade.entry_price
                profit_in_atr = profit_distance / atr

                # Rule 3: Break-even shift
                if profit_in_atr >= be_mult and not trade.break_even_activated:
                    new_sl = trade.entry_price
                    if new_sl > trade.current_sl:
                        trade.break_even_activated = True
                        trade.current_sl = new_sl
                        modifications.append({
                            "ticket": ticket,
                            "new_sl": round(new_sl, 2),
                            "new_tp": trade.current_tp,
                            "reason": f"Break-Even shift (+{profit_in_atr:.1f}x ATR profit reached)",
                        })

                # Rule 4: Trailing stop
                if profit_in_atr >= trail_start_mult:
                    trade.trailing_activated = True
                    trail_sl = trade.highest_price - (trail_dist_mult * atr)
                    if trail_sl > trade.current_sl:
                        trade.current_sl = trail_sl
                        modifications.append({
                            "ticket": ticket,
                            "new_sl": round(trail_sl, 2),
                            "new_tp": trade.current_tp,
                            "reason": f"Trailing stop updated (Price: {current_price:.2f}, High: {trade.highest_price:.2f})",
                        })

            elif trade.action == "SELL":
                trade.lowest_price = min(trade.lowest_price, current_price)
                profit_distance = trade.entry_price - current_price
                profit_in_atr = profit_distance / atr

                # Rule 3: Break-even shift
                if profit_in_atr >= be_mult and not trade.break_even_activated:
                    new_sl = trade.entry_price
                    if new_sl < trade.current_sl or trade.current_sl == 0:
                        trade.break_even_activated = True
                        trade.current_sl = new_sl
                        modifications.append({
                            "ticket": ticket,
                            "new_sl": round(new_sl, 2),
                            "new_tp": trade.current_tp,
                            "reason": f"Break-Even shift (+{profit_in_atr:.1f}x ATR profit reached)",
                        })

                # Rule 4: Trailing stop
                if profit_in_atr >= trail_start_mult:
                    trade.trailing_activated = True
                    trail_sl = trade.lowest_price + (trail_dist_mult * atr)
                    if trail_sl < trade.current_sl or trade.current_sl == 0:
                        trade.current_sl = trail_sl
                        modifications.append({
                            "ticket": ticket,
                            "new_sl": round(trail_sl, 2),
                            "new_tp": trade.current_tp,
                            "reason": f"Trailing stop updated (Price: {current_price:.2f}, Low: {trade.lowest_price:.2f})",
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
