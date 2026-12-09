"""
MetaTrader 5 Native Execution Bridge & Broker API Interface.
Connects directly to MetaTrader 5 on Windows (Exness / Broker accounts)
with transparent fallback to MT5MockEngine for paper-trading or cross-platform execution.
"""

from __future__ import annotations
import asyncio
import logging
import sys
from datetime import datetime, timedelta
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
        self._terminal_initialized = False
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

        # --- SMART SESSION BYPASS ---
        # If MT5 is already open and logged in, REUSE the existing authenticated session!
        # This prevents Exness from dropping the active connection due to concurrent API logins.
        current_acc = mt5.account_info()
        if current_acc is not None and current_acc.login > 0:
            if self.config.login == 0 or current_acc.login == self.config.login:
                self.is_connected = True
                self.config.login = current_acc.login
                self.config.server = current_acc.server
                logger.info(
                    f"BYPASS ACTIVE: Reusing active MT5 session for Account #{current_acc.login} "
                    f"on {current_acc.server}. Zero-disconnect bypass enabled!"
                )
                return True

        # Only attempt explicit login if MT5 is NOT already on this account and password provided
        if self.config.login > 0 and self.config.password:
            logger.info(f"Switching MT5 to Account {self.config.login} on {self.config.server}...")
            authorized = mt5.login(
                login=self.config.login,
                password=self.config.password,
                server=self.config.server,
            )
            if not authorized:
                err = mt5.last_error()
                logger.error(f"MT5 login failed for account {self.config.login}: {err}")
                # Check if current session can be retained
                fallback_acc = mt5.account_info()
                if fallback_acc is not None and fallback_acc.login > 0:
                    self.is_connected = True
                    logger.warning(f"Login failed, retaining active MT5 session for Account #{fallback_acc.login}.")
                    return True
                return False

        # Validate final account connection
        account = mt5.account_info()
        if account is None or account.login == 0:
            logger.error("MT5 terminal is not logged into any trading account.")
            return False

        self.is_connected = True
        logger.info(f"Successfully connected to MT5 Account {account.login} on {account.server}")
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

        # --- SMART SESSION BYPASS ---
        # If MT5 is already logged in, use active session immediately without sending mt5.login()
        current_acc = mt5.account_info()
        if current_acc is not None and current_acc.login > 0:
            if self.config.login == 0 or current_acc.login == self.config.login:
                acc_dict = {
                    "balance": round(current_acc.balance, 2),
                    "equity": round(current_acc.equity, 2),
                    "currency": current_acc.currency,
                    "leverage": current_acc.leverage,
                }
                return {
                    "success": True,
                    "is_native": True,
                    "login": current_acc.login,
                    "server": current_acc.server,
                    "balance": acc_dict.get("balance", 0.0),
                    "equity": acc_dict.get("equity", 0.0),
                    "currency": acc_dict.get("currency", "USD"),
                    "leverage": acc_dict.get("leverage", 100.0),
                    "message": f"Successfully attached to active MT5 session! Account #{current_acc.login} on {current_acc.server} (Bypass active - no disconnect).",
                }

        # Only attempt explicit login if MT5 is on a different account
        if self.config.login > 0 and self.config.password:
            authorized = mt5.login(
                login=self.config.login,
                password=self.config.password,
                server=self.config.server,
            )
            if not authorized:
                err = mt5.last_error()
                fallback_acc = mt5.account_info()
                if fallback_acc is not None and fallback_acc.login > 0:
                    return {
                        "success": True,
                        "is_native": True,
                        "login": fallback_acc.login,
                        "server": fallback_acc.server,
                        "balance": round(fallback_acc.balance, 2),
                        "equity": round(fallback_acc.equity, 2),
                        "currency": fallback_acc.currency,
                        "leverage": fallback_acc.leverage,
                        "message": f"Login switch failed, but active MT5 session Account #{fallback_acc.login} is usable.",
                    }
                return {
                    "success": False,
                    "is_native": True,
                    "login": self.config.login,
                    "server": self.config.server,
                    "error": f"MT5 login failed for account {self.config.login}: {err}. Please check Login ID, Password, and Server.",
                }

        account = mt5.account_info()
        if account is None or account.login == 0:
            return {
                "success": False,
                "is_native": True,
                "login": self.config.login,
                "server": self.config.server,
                "error": "MT5 terminal is open but not logged into any account. Please log into Exness inside MetaTrader 5.",
            }

        acc_dict = {
            "balance": round(account.balance, 2),
            "equity": round(account.equity, 2),
            "currency": account.currency,
            "leverage": account.leverage,
        }

        return {
            "success": True,
            "is_native": True,
            "login": account.login,
            "server": account.server,
            "balance": acc_dict.get("balance", 0.0),
            "equity": acc_dict.get("equity", 0.0),
            "currency": acc_dict.get("currency", "USD"),
            "leverage": acc_dict.get("leverage", 100.0),
            "message": f"Successfully connected to MetaTrader 5! Account #{account.login} on {account.server}",
        }

    async def disconnect(self) -> None:
        await asyncio.to_thread(self._sync_disconnect)

    def _sync_disconnect(self) -> None:
        self.is_connected = False
        if self.use_mock and self._mock_engine:
            self._mock_engine.shutdown()
        # Keep native MT5 terminal alive without calling mt5.shutdown() so broker connection never resets
        logger.info("MT5 Terminal disconnected from Secret Trading")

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
        Auto-detect and resolve broker-specific symbol names (e.g. 'PAXGUSDT' -> 'XAUUSD' / 'XAUUSDm',
        'BTCUSDT' / 'BTCUSDm' -> active tradable broker symbol).
        Prefers symbols with trade_mode != 0 (actually tradable on the account).
        """
        raw = (symbol or "").strip()
        up = raw.upper().replace("/", "").replace("_", "").replace("-", "")
        if self.use_mock or not MT5_AVAILABLE:
            if "PAXG" in up or up == "GOLD":
                return "XAUUSD"
            if up in ("BTCUSDT", "BTCUSD"):
                return "BTCUSD"
            return raw
        if not self.is_connected and not self._terminal_initialized:
            if not mt5.initialize():
                return raw
            self._terminal_initialized = True

        def _is_tradable(cand_name: str) -> bool:
            info = mt5.symbol_info(cand_name)
            return info is not None and getattr(info, "trade_mode", 4) != 0

        # 1. Exact match test (only accept immediately if actually tradable)
        if _is_tradable(raw):
            return raw

        # Strip common broker suffixes to determine clean base root
        base_sym = up
        for sfx in [".RAW", ".PRO", ".M", ".C", "USDT", "M", "C", "Z", "+", "#", "_I"]:
            if base_sym.endswith(sfx) and len(base_sym) > len(sfx) + 2:
                base_sym = base_sym[:-len(sfx)]
                break

        # 2. Check candidate list from base and raw symbol
        candidates = [
            raw,
            base_sym,
            f"{base_sym}m",
            f"{base_sym}c",
            f"{base_sym}z",
            f"{base_sym}.m",
            f"{base_sym}.c",
            f"{base_sym}.raw",
            f"{base_sym}.pro",
            f"{base_sym}+",
            f"{base_sym}#",
            f"{base_sym}_i",
        ]
        if any(tok in up for tok in ("XAU", "GOLD", "PAXG")):
            candidates.extend(["XAUUSD", "XAUUSDm", "XAUUSDc", "XAUUSDz", "GOLD", "GOLDm"])
        elif "BTC" in up:
            candidates.extend(["BTCUSD", "BTCUSDm", "BTCUSDc", "BTCUSDT"])

        seen_cands = set()
        for cand in candidates:
            if cand in seen_cands:
                continue
            seen_cands.add(cand)
            if _is_tradable(cand):
                logger.info(f"Auto-resolved MT5 symbol: '{symbol}' -> '{cand}'")
                return cand

        # 3. Search in all available broker Market Watch symbols (prefer tradable match)
        all_syms = mt5.symbols_get()
        if all_syms:
            search_root = "XAUUSD" if "PAXG" in up else base_sym
            for s in all_syms:
                s_clean = s.name.replace("/", "").replace("_", "").upper()
                if (s_clean == search_root or s_clean.startswith(search_root) or search_root in s_clean) and getattr(s, "trade_mode", 4) != 0:
                    logger.info(f"Auto-resolved MT5 symbol from Market Watch: '{symbol}' -> '{s.name}'")
                    return s.name

        return raw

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

        if not self._terminal_initialized and not self.is_connected:
            if not mt5.initialize():
                return []
            self._terminal_initialized = True

        resolved_sym = self.resolve_symbol(symbol)
        tf_map = {
            "1m": mt5.TIMEFRAME_M1,
            "5m": mt5.TIMEFRAME_M5,
            "15m": getattr(mt5, "TIMEFRAME_M15", mt5.TIMEFRAME_M5),
            "30m": getattr(mt5, "TIMEFRAME_M30", mt5.TIMEFRAME_M15 if hasattr(mt5, "TIMEFRAME_M15") else mt5.TIMEFRAME_M5),
            "1h": mt5.TIMEFRAME_H1,
            "4h": getattr(mt5, "TIMEFRAME_H4", mt5.TIMEFRAME_H1),
            "1d": getattr(mt5, "TIMEFRAME_D1", mt5.TIMEFRAME_H1),
        }
        mt5_tf = tf_map.get(timeframe.lower(), getattr(mt5, "TIMEFRAME_M15", mt5.TIMEFRAME_M1))

        mt5.symbol_select(resolved_sym, True)
        rates = mt5.copy_rates_from_pos(resolved_sym, mt5_tf, 0, count)
        if rates is None or len(rates) == 0:
            # First call triggers MT5 history download from broker. Retry after brief yield.
            time.sleep(0.06)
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
        if not self._terminal_initialized and not self.is_connected:
            if not mt5.initialize():
                return {}
            self._terminal_initialized = True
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
        price: float = 0.0,
    ) -> Dict[str, Any]:
        resolved = self.resolve_symbol(symbol)
        return await asyncio.to_thread(
            self._sync_open_position, resolved, action, volume, sl, tp, comment, price
        )

    def _sync_open_position(
        self,
        symbol: str,
        action: str,
        volume: float,
        sl: float,
        tp: float,
        comment: str,
        price: float = 0.0,
    ) -> Dict[str, Any]:
        symbol = self.resolve_symbol(symbol)
        action_upper = action.upper()
        if self.use_mock and self._mock_engine:
            mock_price = float(price) if price and price > 0 else 0.0
            return self._mock_engine.order_send(
                symbol=symbol,
                action=action_upper,
                volume=volume,
                price=mock_price,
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
        sym_info = mt5.symbol_info(pos.symbol)
        tick = mt5.symbol_info_tick(pos.symbol)
        digits = sym_info.digits if sym_info else 2
        point = sym_info.point if sym_info else 0.01

        final_sl = float(sl) if sl > 0 else 0.0
        final_tp = float(tp) if tp > 0 else 0.0
        if tick is not None:
            stops_lvl = getattr(sym_info, "trade_stops_level", 0) if sym_info else 0
            spread_dist = max(0.0, float(tick.ask) - float(tick.bid))
            min_dist = max(float(stops_lvl) * float(point), spread_dist * 1.15, float(point) * 2.0)
            if pos.type == mt5.ORDER_TYPE_BUY:
                if final_sl > 0 and final_sl >= (tick.bid - min_dist):
                    final_sl = tick.bid - min_dist
                if final_tp > 0 and final_tp <= (tick.ask + min_dist):
                    final_tp = tick.ask + min_dist
            else:
                if final_sl > 0 and final_sl <= (tick.ask + min_dist):
                    final_sl = tick.ask + min_dist
                if final_tp > 0 and final_tp >= (tick.bid - min_dist):
                    final_tp = tick.bid - min_dist

        final_sl = round(final_sl, digits) if final_sl > 0 else 0.0
        final_tp = round(final_tp, digits) if final_tp > 0 else 0.0

        # Skip redundant broker round-trips if position already carries matching stops
        if abs(float(pos.sl) - final_sl) <= float(point) and abs(float(pos.tp) - final_tp) <= float(point):
            return {"retcode": mt5.TRADE_RETCODE_DONE, "comment": "Already at target", "sl": final_sl, "tp": final_tp}

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": pos.symbol,
            "sl": final_sl,
            "tp": final_tp,
        }

        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            retcode = result.retcode if result else -1
            comment = result.comment if result else str(mt5.last_error())
            logger.warning(f"MT5 modify_position #{ticket} failed: retcode={retcode}, comment={comment}")
            return {"retcode": retcode, "comment": comment}

        logger.info(f"MT5 Position #{ticket} Modified: SL -> {final_sl:.2f}, TP -> {final_tp:.2f}")
        return {"retcode": result.retcode, "comment": result.comment, "sl": final_sl, "tp": final_tp}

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

        if not MT5_AVAILABLE or (not self.is_connected and not self._terminal_initialized):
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

    async def get_performance_stats(self) -> Dict[str, Any]:
        """Fetch account balance, daily P&L, total P&L, profit ratio, and active loss."""
        return await asyncio.to_thread(self._sync_get_performance_stats)

    def _sync_get_performance_stats(self) -> Dict[str, Any]:
        if self.use_mock and self._mock_engine:
            return self._mock_engine.get_performance_stats()

        default_stats = {
            "balance": 0.0,
            "equity": 0.0,
            "margin": 0.0,
            "daily_pnl": 0.0,
            "total_pnl": 0.0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "win_count": 0,
            "loss_count": 0,
            "total_trades": 0,
            "active_loss": 0.0,
            "connected": False,
        }

        if not MT5_AVAILABLE:
            return default_stats

        if not self.is_connected and not self._terminal_initialized:
            if not mt5.initialize():
                return default_stats
            self._terminal_initialized = True

        account = mt5.account_info()
        if account is None:
            return default_stats

        balance = float(account.balance)
        equity = float(account.equity)
        margin = float(account.margin)

        raw_positions = mt5.positions_get() or []
        floating_pnl = 0.0
        active_loss = 0.0
        for p in raw_positions:
            pos_net = float(p.profit) + float(getattr(p, "swap", 0.0))
            floating_pnl += pos_net
            if pos_net < 0:
                active_loss += pos_net

        now_dt = datetime.now()
        start_of_day_ts = datetime(now_dt.year, now_dt.month, now_dt.day).timestamp()
        from_dt = datetime(2020, 1, 1)
        to_dt = now_dt + timedelta(days=1)

        deals = mt5.history_deals_get(from_dt, to_dt) or []
        daily_realized = 0.0
        total_realized = 0.0
        win_count = 0
        loss_count = 0
        gross_profit = 0.0
        gross_loss = 0.0

        deal_type_buy = getattr(mt5, "DEAL_TYPE_BUY", 0)
        deal_type_sell = getattr(mt5, "DEAL_TYPE_SELL", 1)
        deal_entry_out = getattr(mt5, "DEAL_ENTRY_OUT", 1)
        deal_entry_inout = getattr(mt5, "DEAL_ENTRY_INOUT", 2)

        for d in deals:
            if d.type not in (deal_type_buy, deal_type_sell):
                continue
            if d.entry not in (deal_entry_out, deal_entry_inout):
                continue
            net = float(d.profit) + float(d.swap) + float(d.commission)
            total_realized += net
            if d.time >= start_of_day_ts:
                daily_realized += net
            if net > 0:
                win_count += 1
                gross_profit += net
            elif net < 0:
                loss_count += 1
                gross_loss += abs(net)

        total_trades = win_count + loss_count
        win_rate = round((win_count / total_trades) * 100.0, 1) if total_trades > 0 else 0.0
        profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.99 if gross_profit > 0 else 0.0)

        return {
            "balance": round(balance, 2),
            "equity": round(equity, 2),
            "margin": round(margin, 2),
            "daily_pnl": round(daily_realized + floating_pnl, 2),
            "total_pnl": round(total_realized + floating_pnl, 2),
            "win_rate": win_rate,
            "profit_factor": profit_factor,
            "win_count": win_count,
            "loss_count": loss_count,
            "total_trades": total_trades,
            "active_loss": round(active_loss, 2),
            "connected": True,
        }

    async def get_recent_deals(self, days: int = 7) -> List[Dict[str, Any]]:
        """Fetch recent MT5 trade deals for Brain forensic auditing."""
        return await asyncio.to_thread(self._sync_get_recent_deals, days)

    def _sync_get_recent_deals(self, days: int = 7) -> List[Dict[str, Any]]:
        if self.use_mock and self._mock_engine:
            return [
                {
                    "position_id": t["ticket"],
                    "order": t["ticket"],
                    "symbol": t.get("symbol", ""),
                    "entry": 1,
                    "type": 0,
                    "time": t["close_time"],
                    "price": 0.0,
                    "profit": t["profit"],
                    "swap": 0.0,
                    "commission": 0.0,
                    "comment": "Mock Close",
                }
                for t in self._mock_engine.closed_trades
            ]

        if not MT5_AVAILABLE:
            return []
        if not self.is_connected and not self._terminal_initialized:
            if not mt5.initialize():
                return []
            self._terminal_initialized = True

        now_dt = datetime.now()
        from_dt = now_dt - timedelta(days=days)
        to_dt = now_dt + timedelta(days=1)
        deals = mt5.history_deals_get(from_dt, to_dt) or []

        out: List[Dict[str, Any]] = []
        for d in deals:
            if d.type not in (getattr(mt5, "DEAL_TYPE_BUY", 0), getattr(mt5, "DEAL_TYPE_SELL", 1)):
                continue
            out.append({
                "position_id": getattr(d, "position_id", d.order),
                "order": d.order,
                "symbol": str(getattr(d, "symbol", "") or ""),
                "entry": d.entry,
                "type": d.type,
                "time": float(d.time),
                "price": float(d.price),
                "profit": float(d.profit),
                "swap": float(d.swap),
                "commission": float(d.commission),
                "comment": getattr(d, "comment", ""),
            })
        return out
