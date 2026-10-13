"""
High-fidelity MetaTrader 5 Simulation Engine (Mock Bridge).
Used on macOS/Linux and for paper trading / backtesting on Windows.
Tracks virtual account balance, margin, positions, ticket IDs, and simulated fills.
"""

from __future__ import annotations
import time
import logging
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field

logger = logging.getLogger("VetegaBot.MT5Mock")


@dataclass
class MockPosition:
    ticket: int
    symbol: str
    order_type: int  # 0: BUY, 1: SELL
    volume: float
    price_open: float
    sl: float
    tp: float
    price_current: float
    profit: float = 0.0
    comment: str = ""
    time_setup: float = field(default_factory=time.time)
    magic: int = 100888


class MT5MockEngine:
    """
    Simulates MT5 terminal execution in-memory.
    """

    def __init__(self, initial_balance: float = 10000.0, leverage: float = 100.0):
        self.initial_balance = initial_balance
        self.balance = initial_balance
        self.equity = initial_balance
        self.margin = 0.0
        self.free_margin = initial_balance
        self.leverage = leverage
        self.login = 12345678
        self.server = "Mock-Demo"

        self.positions: Dict[int, MockPosition] = {}
        self._next_ticket: int = 500001
        self.is_connected: bool = True

    def initialize(self, login: int = 0, password: str = "", server: str = "", path: str = "") -> bool:
        if login:
            self.login = login
        if server:
            self.server = server
        self.is_connected = True
        logger.info(f"[SIMULATION] MT5 Mock Initialized successfully for account {self.login} on {self.server}")
        return True

    def shutdown(self) -> None:
        self.is_connected = False
        logger.info("[SIMULATION] MT5 Mock Terminal shutdown")

    def get_account_info(self) -> Dict[str, Any]:
        self._recalculate_equity()
        return {
            "login": self.login,
            "server": self.server,
            "balance": round(self.balance, 2),
            "equity": round(self.equity, 2),
            "margin": round(self.margin, 2),
            "free_margin": round(self.free_margin, 2),
            "leverage": self.leverage,
            "currency": "USD",
            "is_mock": True,
        }

    def _recalculate_equity(self) -> None:
        unrealized = sum(p.profit for p in self.positions.values())
        self.equity = self.balance + unrealized
        self.free_margin = self.equity - self.margin

    def update_market_price(self, symbol: str, bid: float, ask: float) -> None:
        """Update current prices and unrealized PnL for active positions."""
        for p in list(self.positions.values()):
            if p.symbol == symbol:
                if p.order_type == 0:  # BUY
                    p.price_current = bid
                    p.profit = (p.price_current - p.price_open) * p.volume
                else:  # SELL
                    p.price_current = ask
                    p.profit = (p.price_open - p.price_current) * p.volume
        self._recalculate_equity()

    def order_send(
        self,
        symbol: str,
        action: str,  # 'BUY' or 'SELL'
        volume: float,
        price: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "VetegaBot Institutional",
    ) -> Dict[str, Any]:
        """Execute simulated market order."""
        ticket = self._next_ticket
        self._next_ticket += 1
        order_type_int = 0 if action.upper() == "BUY" else 1

        pos = MockPosition(
            ticket=ticket,
            symbol=symbol,
            order_type=order_type_int,
            volume=volume,
            price_open=price,
            sl=sl,
            tp=tp,
            price_current=price,
            profit=0.0,
            comment=comment,
        )
        self.positions[ticket] = pos
        logger.info(
            f"[SIMULATION] MT5 Order Opened: Ticket #{ticket} | {action} {volume} {symbol} @ {price:.2f} | "
            f"SL: {sl:.2f} | TP: {tp:.2f}"
        )
        return {
            "retcode": 10009,  # TRADE_RETCODE_DONE
            "ticket": ticket,
            "volume": volume,
            "price": price,
            "comment": "Done (Simulated)",
        }

    def order_modify(self, ticket: int, sl: float, tp: float) -> Dict[str, Any]:
        """Modify SL and TP for an open position."""
        if ticket in self.positions:
            pos = self.positions[ticket]
            pos.sl = sl
            pos.tp = tp
            logger.info(f"[SIMULATION] MT5 Order #{ticket} Modified: SL -> {sl:.2f}, TP -> {tp:.2f}")
            return {"retcode": 10009, "comment": "Modified"}
        return {"retcode": 10013, "comment": "Position not found"}

    def order_close(self, ticket: int, close_price: Optional[float] = None) -> Dict[str, Any]:
        """Close an open position."""
        if ticket in self.positions:
            pos = self.positions.pop(ticket)
            price = close_price or pos.price_current
            if pos.order_type == 0:
                pnl = (price - pos.price_open) * pos.volume
            else:
                pnl = (pos.price_open - price) * pos.volume

            self.balance += pnl
            self._recalculate_equity()
            logger.info(
                f"[SIMULATION] MT5 Order #{ticket} Closed @ {price:.2f} | PnL: ${pnl:+.2f} | New Balance: ${self.balance:,.2f}"
            )
            return {"retcode": 10009, "ticket": ticket, "profit": pnl, "comment": "Closed"}
        return {"retcode": 10013, "comment": "Position not found"}

    def positions_get(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        self._recalculate_equity()
        result = []
        for p in self.positions.values():
            if symbol is None or p.symbol == symbol:
                result.append({
                    "ticket": p.ticket,
                    "symbol": p.symbol,
                    "type": p.order_type,
                    "volume": p.volume,
                    "price_open": p.price_open,
                    "sl": p.sl,
                    "tp": p.tp,
                    "price_current": p.price_current,
                    "profit": p.profit,
                    "comment": p.comment,
                })
        return result
