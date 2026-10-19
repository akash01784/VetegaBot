"""
MetaTrader 5 Native Execution Bridge & Broker API Interface.
Connects directly to MetaTrader 5 on Windows (Exness / Broker accounts)
with transparent fallback to MT5MockEngine for paper-trading or cross-platform execution.
"""

from __future__ import annotations
import asyncio
import logging
import sys
from typing import Dict, List, Optional, Any, Tuple

from config.settings import MT5Config
from execution.mt5_mock import MT5MockEngine

logger = logging.getLogger("VetegaBot.MT5Bridge")

# Attempt native MT5 import (Windows only)
MT5_AVAILABLE = False
try:
    import MetaTrader5 as mt5
    MT5_AVAILABLE = True
except (ImportError, Exception):
    mt5 = None
    MT5_AVAILABLE = False


class MT5ExecutionBridge:
    """
    Execution bridge interfacing with MetaTrader 5 terminal.
    All blocking I/O calls are dispatched through asyncio threads to maintain GUI responsiveness.
    """

    MAGIC_NUMBER = 100888

    def __init__(self, config: MT5Config):
        self.config = config
        self.is_connected = False
        self.use_mock = not MT5_AVAILABLE or config.simulation_mode
        self._mock_engine: Optional[MT5MockEngine] = MT5MockEngine() if self.use_mock else None

        if self.use_mock:
            logger.info("MT5 Bridge initialized in SIMULATION / MOCK mode (Native MT5 not active or simulation requested)")
        else:
            logger.info("MT5 Bridge initialized in NATIVE Windows MetaTrader5 mode")

    async def connect(self) -> bool:
        """Initialize and authenticate connection to MT5 terminal."""
        return await asyncio.to_thread(self._sync_connect)

    def _sync_connect(self) -> bool:
        if self.use_mock:
            self._mock_engine.initialize(
                login=self.config.login,
                password=self.config.password,
                server=self.config.server,
                path=self.config.path or "",
            )
            self.is_connected = True
            return True

        # Native Windows MT5
        init_kwargs = {}
        if self.config.path:
            init_kwargs["path"] = self.config.path
        if self.config.timeout_ms:
            init_kwargs["timeout"] = self.config.timeout_ms

        logger.info(f"Connecting to MetaTrader5 terminal... (Server: {self.config.server}, Login: {self.config.login})")
        if not mt5.initialize(**init_kwargs):
            err = mt5.last_error()
            logger.error(f"MT5 initialize failed: {err}")
            return False

        if self.config.login > 0:
            authorized = mt5.login(
                login=self.config.login,
                password=self.config.password,
                server=self.config.server,
            )
            if not authorized:
                err = mt5.last_error()
                logger.error(f"MT5 login failed for account {self.config.login}: {err}")
                mt5.shutdown()
                return False

        self.is_connected = True
        logger.info(f"Successfully authenticated to MT5 Account {self.config.login} on {self.config.server}")
        return True

    async def test_connection(self) -> Dict[str, Any]:
        """Test authentication and return detailed diagnostics for UI feedback."""
        return await asyncio.to_thread(self._sync_test_connection)

    def _sync_test_connection(self) -> Dict[str, Any]:
        if self.use_mock:
            self._mock_engine.initialize(
                login=self.config.login,
                password=self.config.password,
                server=self.config.server,
                path=self.config.path or "",
            )
            acc = self._mock_engine.get_account_info()
            msg = (
                f"Simulation / Trial Bridge active for Account #{self.config.login or 'Demo'}.\n"
                f"• Platform: macOS (Darwin)\n"
                f"• Note: Official MetaTrader 5 terminal is a Windows application. On macOS, VetegaBot operates in "
                f"high-fidelity paper trading simulation with live real-time crypto order flow and tick execution.\n"
                f"• To connect directly to your installed Windows MT5 Exness terminal, copy this folder to your Windows PC and run."
            ) if sys.platform != 'win32' else (
                f"Paper-Trading Simulation Mode active for Account #{self.config.login} on {self.config.server}."
            )
            return {
                "success": True,
                "is_native": False,
                "login": self.config.login,
                "server": self.config.server,
                "balance": acc.get("balance", 10000.0),
                "equity": acc.get("equity", 10000.0),
                "currency": acc.get("currency", "USD"),
                "leverage": acc.get("leverage", 100.0),
                "message": msg,
            }

        # Native Windows MT5
        init_kwargs = {}
        if self.config.path:
            init_kwargs["path"] = self.config.path
        if self.config.timeout_ms:
            init_kwargs["timeout"] = self.config.timeout_ms

        if not mt5.initialize(**init_kwargs):
            err = mt5.last_error()
            return {
                "success": False,
                "is_native": True,
                "login": self.config.login,
                "server": self.config.server,
                "error": f"Failed to initialize MT5 terminal: {err}. Please ensure MetaTrader 5 is installed and running.",
            }

        if self.config.login > 0:
            authorized = mt5.login(
                login=self.config.login,
                password=self.config.password,
                server=self.config.server,
            )
            if not authorized:
                err = mt5.last_error()
                mt5.shutdown()
                return {
                    "success": False,
                    "is_native": True,
                    "login": self.config.login,
                    "server": self.config.server,
                    "error": f"MT5 login failed for account {self.config.login}: {err}. Please check Login ID, Password, and exact Server name (e.g. Exness-MT5Real or Exness-MT5Trial).",
                }

        account = mt5.account_info()
        acc_dict = {}
        if account is not None:
            acc_dict = {
                "balance": round(account.balance, 2),
                "equity": round(account.equity, 2),
                "currency": account.currency,
                "leverage": account.leverage,
            }

        return {
            "success": True,
            "is_native": True,
            "login": self.config.login,
            "server": self.config.server,
            "balance": acc_dict.get("balance", 0.0),
            "equity": acc_dict.get("equity", 0.0),
            "currency": acc_dict.get("currency", "USD"),
            "leverage": acc_dict.get("leverage", 100.0),
            "message": f"Successfully connected to MetaTrader 5! Account #{self.config.login} on {self.config.server}",
        }

    async def disconnect(self) -> None:
        await asyncio.to_thread(self._sync_disconnect)

    def _sync_disconnect(self) -> None:
        self.is_connected = False
        if self.use_mock and self._mock_engine:
            self._mock_engine.shutdown()
        elif MT5_AVAILABLE and mt5:
            mt5.shutdown()
        logger.info("MT5 Terminal disconnected")

    async def get_account_info(self) -> Dict[str, Any]:
        return await asyncio.to_thread(self._sync_get_account_info)

    def _sync_get_account_info(self) -> Dict[str, Any]:
        if self.use_mock and self._mock_engine:
            return self._mock_engine.get_account_info()

        if not MT5_AVAILABLE or not self.is_connected:
            return {"error": "Not connected to MT5"}

        account = mt5.account_info()
        if account is None:
            return {"error": str(mt5.last_error())}

        return {
            "login": account.login,
            "server": account.server,
            "balance": round(account.balance, 2),
            "equity": round(account.equity, 2),
            "margin": round(account.margin, 2),
            "free_margin": round(account.margin_free, 2),
            "leverage": account.leverage,
            "currency": account.currency,
            "is_mock": False,
        }

    def resolve_symbol(self, symbol: str) -> str:
        """
        Auto-detect and resolve broker-specific symbol names (e.g. Exness 'BTCUSDm', 'BTCUSDc').
        If exact symbol not found in MT5, tries common broker suffixes and Market Watch search.
        """
        if self.use_mock or not MT5_AVAILABLE or not self.is_connected:
            return symbol

        # 1. Exact match test
        if mt5.symbol_info(symbol) is not None:
            return symbol

        # 2. Check common broker suffixes (Exness 'm' for Standard, 'c' for Cent, etc.)
        candidates = [
            f"{symbol}m",
            f"{symbol}c",
            f"{symbol}.m",
            f"{symbol}.c",
            f"{symbol}.raw",
            f"{symbol}.pro",
            f"{symbol}+",
            f"{symbol}#",
        ]
        for cand in candidates:
            if mt5.symbol_info(cand) is not None:
                logger.info(f"Auto-resolved MT5 symbol: '{symbol}' -> '{cand}'")
                return cand

        # 3. Fuzzy search in all available broker symbols
        all_syms = mt5.symbols_get()
        if all_syms:
            sym_clean = symbol.replace("/", "").replace("_", "").upper()
            for s in all_syms:
                if s.name.upper().startswith(sym_clean):
                    logger.info(f"Auto-resolved MT5 symbol from Market Watch: '{symbol}' -> '{s.name}'")
                    return s.name

        return symbol

    async def get_symbol_price(self, symbol: str) -> Tuple[float, float]:
        """Returns (bid, ask) for the given symbol."""
        resolved = self.resolve_symbol(symbol)
        return await asyncio.to_thread(self._sync_get_symbol_price, resolved)

    def _sync_get_symbol_price(self, symbol: str) -> Tuple[float, float]:
        if self.use_mock:
            # Mock uses current tick
            return (0.0, 0.0)

        if not MT5_AVAILABLE or not self.is_connected:
            return (0.0, 0.0)

        symbol = self.resolve_symbol(symbol)
        tick = mt5.symbol_info_tick(symbol)
        if tick is not None:
            return (float(tick.bid), float(tick.ask))
        return (0.0, 0.0)

    async def get_rates(
        self,
        symbol: str,
        timeframe: str = "1m",
        count: int = 100,
    ) -> List[Dict[str, Any]]:
        """Fetch historical candle rates directly from Exness MT5."""
        return await asyncio.to_thread(self._sync_get_rates, symbol, timeframe, count)

    def _sync_get_rates(
        self,
        symbol: str,
        timeframe: str = "1m",
        count: int = 100,
    ) -> List[Dict[str, Any]]:
        if self.use_mock or not MT5_AVAILABLE:
            return []

        if not self.is_connected:
            if not mt5.initialize():
                return []

        resolved_sym = self.resolve_symbol(symbol)
        tf_map = {
            "1m": mt5.TIMEFRAME_M1,
            "5m": mt5.TIMEFRAME_M5,
            "1h": mt5.TIMEFRAME_H1,
        }
        mt5_tf = tf_map.get(timeframe.lower(), mt5.TIMEFRAME_M1)

        mt5.symbol_select(resolved_sym, True)
        rates = mt5.copy_rates_from_pos(resolved_sym, mt5_tf, 0, count)
        if rates is None or len(rates) == 0:
            return []

        result = []
        for r in rates:
            result.append({
                "timestamp": float(r[0]),
                "open": float(r[1]),
                "high": float(r[2]),
                "low": float(r[3]),
                "close": float(r[4]),
                "volume": float(r[5]),
                "spread": float(r[6]),
            })
        return result

    def get_live_tick(self, symbol: str) -> Dict[str, Any]:
        """Fetch live bid, ask, and spread directly from Exness MT5."""
        if self.use_mock or not MT5_AVAILABLE:
            return {}
        if not self.is_connected:
            if not mt5.initialize():
                return {}
        resolved_sym = self.resolve_symbol(symbol)
        tick = mt5.symbol_info_tick(resolved_sym)
        if tick is None:
            return {}
        return {
            "bid": float(tick.bid),
            "ask": float(tick.ask),
            "spread": round(float(tick.ask - tick.bid), 5),
            "time": float(tick.time),
        }

    async def open_position(
        self,
        symbol: str,
        action: str,  # 'BUY' or 'SELL'
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "SecretTrading Institutional",
    ) -> Dict[str, Any]:
        resolved = self.resolve_symbol(symbol)
        return await asyncio.to_thread(
            self._sync_open_position, resolved, action, volume, sl, tp, comment
        )

    def _sync_open_position(
        self,
        symbol: str,
        action: str,
        volume: float,
        sl: float,
        tp: float,
        comment: str,
    ) -> Dict[str, Any]:
        symbol = self.resolve_symbol(symbol)
        action_upper = action.upper()
        if self.use_mock and self._mock_engine:
            # Price fallback
            price = 0.0
            return self._mock_engine.order_send(
                symbol=symbol,
                action=action_upper,
                volume=volume,
                price=price,
                sl=sl,
                tp=tp,
                comment=comment,
            )

        if not MT5_AVAILABLE or not self.is_connected:
            return {"retcode": -1, "error": "Not connected to MT5"}

        # Ensure symbol is selected in Market Watch
        mt5.symbol_select(symbol, True)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return {"retcode": -2, "error": f"Failed to get price tick for {symbol}"}

        sym_info = mt5.symbol_info(symbol)
        digits = sym_info.digits if sym_info else 2
        is_gold = "XAU" in symbol.upper() or "GOLD" in symbol.upper() or "PAXG" in symbol.upper()
        spread = (tick.ask - tick.bid) if (tick.ask and tick.bid) else (0.35 if is_gold else 5.0)
        stops_level = sym_info.trade_stops_level * sym_info.point if sym_info else 0.0
        min_abs_dist = 0.50 if is_gold else 15.0
        min_stop_distance = max(stops_level, spread * 2.0, min_abs_dist)


        price = tick.ask if action_upper == "BUY" else tick.bid
        order_type = mt5.ORDER_TYPE_BUY if action_upper == "BUY" else mt5.ORDER_TYPE_SELL

        # Sanitize Stop Loss and Take Profit against actual broker tick
        final_sl = float(sl) if sl > 0 else 0.0
        final_tp = float(tp) if tp > 0 else 0.0

        if action_upper == "BUY":
            if final_sl > 0 and final_sl >= (tick.bid - min_stop_distance):
                final_sl = tick.bid - min_stop_distance
            if final_tp > 0 and final_tp <= (tick.ask + min_stop_distance):
                final_tp = tick.ask + min_stop_distance
        else:  # SELL
            if final_sl > 0 and final_sl <= (tick.ask + min_stop_distance):
                final_sl = tick.ask + min_stop_distance
            if final_tp > 0 and final_tp >= (tick.bid - min_stop_distance):
                final_tp = tick.bid - min_stop_distance

        final_sl = round(final_sl, digits) if final_sl > 0 else 0.0
        final_tp = round(final_tp, digits) if final_tp > 0 else 0.0

        # Clamp volume to broker limits
        exec_vol = float(volume)
        if sym_info:
            exec_vol = min(exec_vol, sym_info.volume_max)
            exec_vol = max(exec_vol, sym_info.volume_min)
            exec_vol = round(exec_vol, 2)

        # Determine filling mode dynamically from broker symbol info
        filling_mode = mt5.ORDER_FILLING_IOC
        if sym_info:
            f_modes = sym_info.filling_mode
            if f_modes & 2 != 0:
                filling_mode = mt5.ORDER_FILLING_IOC
            elif f_modes & 1 != 0:
                filling_mode = mt5.ORDER_FILLING_FOK
            else:
                filling_mode = mt5.ORDER_FILLING_RETURN

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": exec_vol,
            "type": order_type,
            "price": float(price),
            "sl": final_sl,
            "tp": final_tp,
            "deviation": 50,
            "magic": self.MAGIC_NUMBER,
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": filling_mode,
        }

        result = mt5.order_send(request)
        if result is None:
            err = mt5.last_error()
            logger.error(f"MT5 order_send returned None: {err}")
            return {"retcode": -3, "error": str(err)}

        # Retry 1: If unsupported filling mode rejected by broker (10030), fallback through alternate modes
        if result.retcode == 10030:
            for alt_fill in [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_IOC]:
                if alt_fill == filling_mode:
                    continue
                logger.warning(f"MT5 unsupported filling mode, retrying with filling mode {alt_fill}...")
                request["type_filling"] = alt_fill
                result = mt5.order_send(request)
                if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                    break

        # Retry 2: If requote or price off, re-fetch live price tick and retry
        if result.retcode in [mt5.TRADE_RETCODE_REQUOTE, mt5.TRADE_RETCODE_PRICE_OFF]:
            fresh_tick = mt5.symbol_info_tick(symbol)
            if fresh_tick:
                new_price = fresh_tick.ask if action_upper == "BUY" else fresh_tick.bid
                logger.warning(f"MT5 requote/price-off, refreshing price to {new_price:.2f} and retrying...")
                request["price"] = float(new_price)
                request["deviation"] = 80
                result = mt5.order_send(request)

        # Retry 3: If invalid stops rejected by broker, retry market fill without stops and modify position
        if result.retcode == mt5.TRADE_RETCODE_INVALID_STOPS and (final_sl > 0 or final_tp > 0):
            logger.warning("MT5 rejected stops, retrying market fill without stops and modifying...")
            request["sl"] = 0.0
            request["tp"] = 0.0
            result = mt5.order_send(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                ticket = result.order
                # Apply safe stops via position modification
                self._sync_modify_position(ticket, final_sl, final_tp)

        if result.retcode != mt5.TRADE_RETCODE_DONE:
            logger.warning(f"MT5 order_send failed: retcode={result.retcode}, comment={result.comment}")
            return {"retcode": result.retcode, "comment": result.comment}

        logger.info(
            f"MT5 Position Opened: Order #{result.order} | {action_upper} {exec_vol} {symbol} @ {price:.2f} | "
            f"SL: {final_sl:.2f} | TP: {final_tp:.2f}"
        )
        return {
            "retcode": result.retcode,
            "ticket": result.order,
            "volume": exec_vol,
            "price": price,
            "comment": result.comment,
        }

    async def modify_position(self, ticket: int, sl: float, tp: float) -> Dict[str, Any]:
        return await asyncio.to_thread(self._sync_modify_position, ticket, sl, tp)

    def _sync_modify_position(self, ticket: int, sl: float, tp: float) -> Dict[str, Any]:
        if self.use_mock and self._mock_engine:
            return self._mock_engine.order_modify(ticket=ticket, sl=sl, tp=tp)

        if not MT5_AVAILABLE or not self.is_connected:
            return {"retcode": -1, "error": "Not connected to MT5"}

        # Find position
        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            return {"retcode": -4, "error": f"Position ticket {ticket} not found"}

        pos = positions[0]
        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": pos.symbol,
            "sl": float(sl) if sl > 0 else 0.0,
            "tp": float(tp) if tp > 0 else 0.0,
        }

        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            retcode = result.retcode if result else -1
            comment = result.comment if result else str(mt5.last_error())
            logger.warning(f"MT5 modify_position #{ticket} failed: retcode={retcode}, comment={comment}")
            return {"retcode": retcode, "comment": comment}

        logger.info(f"MT5 Position #{ticket} Modified: SL -> {sl:.2f}, TP -> {tp:.2f}")
        return {"retcode": result.retcode, "comment": result.comment}

    async def close_position(self, ticket: int) -> Dict[str, Any]:
        return await asyncio.to_thread(self._sync_close_position, ticket)

    def _sync_close_position(self, ticket: int) -> Dict[str, Any]:
        if self.use_mock and self._mock_engine:
            return self._mock_engine.order_close(ticket=ticket)

        if not MT5_AVAILABLE or not self.is_connected:
            return {"retcode": -1, "error": "Not connected to MT5"}

        positions = mt5.positions_get(ticket=ticket)
        if not positions:
            return {"retcode": -4, "error": f"Position #{ticket} not found"}

        pos = positions[0]
        tick = mt5.symbol_info_tick(pos.symbol)
        if tick is None:
            return {"retcode": -2, "error": f"Failed to get price for {pos.symbol}"}

        close_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
        price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "position": ticket,
            "symbol": pos.symbol,
            "volume": pos.volume,
            "type": close_type,
            "price": price,
            "deviation": 20,
            "magic": self.MAGIC_NUMBER,
            "comment": "SecretTrading Close Position",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }

        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            retcode = result.retcode if result else -1
            comment = result.comment if result else str(mt5.last_error())
            return {"retcode": retcode, "comment": comment}

        logger.info(f"MT5 Position #{ticket} Closed @ {price:.2f}")
        return {"retcode": result.retcode, "comment": result.comment}

    async def get_open_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        return await asyncio.to_thread(self._sync_get_open_positions, symbol)

    def _sync_get_open_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        if self.use_mock and self._mock_engine:
            return self._mock_engine.positions_get(symbol=symbol)

        if not MT5_AVAILABLE or not self.is_connected:
            return []

        raw_positions = mt5.positions_get(symbol=symbol) if symbol else mt5.positions_get()
        if raw_positions is None:
            return []

        result = []
        for p in raw_positions:
            result.append({
                "ticket": p.ticket,
                "symbol": p.symbol,
                "type": p.type,  # 0: BUY, 1: SELL
                "volume": p.volume,
                "price_open": p.price_open,
                "sl": p.sl,
                "tp": p.tp,
                "price_current": p.price_current,
                "profit": p.profit,
                "comment": p.comment,
                "magic": p.magic,
            })
        return result
