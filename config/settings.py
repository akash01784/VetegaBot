"""
Configuration and settings management for Autonomous Institutional Order Flow Trading Terminal (VetegaBot).
"""

from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "user_settings.json"


class MT5Config(BaseModel):
    login: int = Field(default=0, description="MetaTrader 5 Account Login ID")
    password: str = Field(default="", description="MetaTrader 5 Account Password")
    server: str = Field(default="Exness-MT5Real", description="MetaTrader 5 Broker Server")
    path: Optional[str] = Field(default="", description="Path to terminal64.exe (optional)")
    simulation_mode: bool = Field(
        default=False, 
        description="Run in paper-trading simulation mode (active on non-Windows or for dry runs)"
    )
    timeout_ms: int = Field(default=60000, description="MT5 connection timeout in ms")


class ExchangeConfig(BaseModel):
    exchange: str = Field(default="binance", description="Exchange: 'binance' or 'bybit'")
    market_type: str = Field(default="linear", description="Market type: 'linear' (USDT futures) or 'spot'")
    crypto_symbol: str = Field(default="BTCUSDT", description="Source crypto symbol to ingest")
    mt5_symbol: str = Field(default="BTCUSDm", description="Target MT5 symbol to execute (e.g. BTCUSDm on Exness)")
    api_key: str = Field(default="", description="Exchange API Key (optional for public L2/trades)")
    api_secret: str = Field(default="", description="Exchange API Secret (optional)")
    testnet: bool = Field(default=False, description="Use testnet WebSocket/REST")


class WhaleDetectionConfig(BaseModel):
    imbalance_depth_pct: float = Field(
        default=0.01, 
        description="Depth range as fraction of current price (0.01 = 1%)"
    )
    imbalance_threshold_ratio: float = Field(
        default=1.6, 
        description="Bid/Ask ratio threshold to trigger imbalance bias"
    )
    wall_std_multiplier: float = Field(
        default=3.0, 
        description="Z-score multiplier for liquidity wall detection (> 3 std dev)"
    )
    min_wall_notional_usd: float = Field(
        default=250000.0, 
        description="Minimum order book level USD value to qualify as a Whale Wall"
    )
    aggressive_trade_threshold_usd: float = Field(
        default=75000.0, 
        description="Aggressive market trade size in USD to trigger whale tape alert"
    )
    rolling_window_seconds: int = Field(
        default=60, 
        description="Rolling window in seconds for mean/std book volume calculation"
    )
    exit_on_wall_pull: bool = Field(
        default=True, 
        description="Exit position if anchored liquidity wall is pulled/cancelled"
    )


class RiskConfig(BaseModel):
    risk_per_trade_pct: float = Field(
        default=1.0, 
        description="Risk per trade as percentage of account balance (e.g. 1.0%)"
    )
    max_drawdown_pct: float = Field(
        default=5.0, 
        description="Maximum daily drawdown percentage before circuit breaker halts trading"
    )
    fixed_lot_size: Optional[float] = Field(
        default=None, 
        description="Optional fixed lot size; if None, lot size is auto-calculated from ATR SL"
    )
    fixed_sl_distance: Optional[float] = Field(
        default=None,
        description="Optional fixed Stop Loss distance in price points/USD (e.g. 500.0). Enforces exact SL distance."
    )
    max_open_positions: int = Field(
        default=1, 
        description="Strict maximum simultaneous open positions (default 1 to prevent double entries)"
    )
    allow_double_entries: bool = Field(
        default=False,
        description="Strict lock: If any position is open, reject all new entries until closed"
    )
    atr_period: int = Field(
        default=14, 
        description="ATR period for volatility calculation"
    )
    atr_timeframe: str = Field(
        default="5m", 
        description="ATR timeframe: '5m' or '15m'"
    )
    sl_atr_mult: float = Field(
        default=1.5, 
        description="Initial Stop Loss multiplier of ATR (1.5x ATR)"
    )
    tp_atr_mult: float = Field(
        default=3.0, 
        description="Take Profit multiplier of ATR (3.0x ATR for 1:2 R:R)"
    )
    be_shift_atr_mult: float = Field(
        default=1.0, 
        description="Shift Stop Loss to entry Break-Even once profit reaches this ATR multiple"
    )
    trail_start_atr_mult: float = Field(
        default=2.0, 
        description="Activate Trailing Stop once profit reaches this ATR multiple"
    )
    trail_distance_atr_mult: float = Field(
        default=1.0, 
        description="Trailing Stop distance behind price in ATR multiples"
    )
    anchor_sl_to_wall: bool = Field(
        default=True, 
        description="Anchor SL beyond Whale Liquidity wall when wall is valid and safe"
    )


class GoldStrategyConfig(BaseModel):
    enabled: bool = Field(
        default=True, 
        description="Enable specialized Gold Strategy"
    )
    min_wall_notional_usd: float = Field(
        default=12000.0, 
        description="Minimum order book level USD value to qualify as a Gold Liquidity Wall (~5 oz)"
    )
    wall_std_multiplier: float = Field(
        default=1.8, 
        description="Z-score multiplier for Gold wall detection"
    )
    imbalance_depth_pct: float = Field(
        default=0.0025, 
        description="Near-market depth range for Gold order book imbalance (0.0025 = 0.25%)"
    )
    top_book_levels: int = Field(
        default=10, 
        description="Number of top bid/ask levels for Top-Class Imbalance analysis"
    )
    imbalance_threshold_ratio: float = Field(
        default=1.25, 
        description="Bid/Ask ratio threshold for Gold imbalance bias"
    )
    aggressive_trade_threshold_usd: float = Field(
        default=7500.0, 
        description="Aggressive Gold market trade size in USD (~3 oz) to trigger tape momentum"
    )
    bounce_min_usd: float = Field(
        default=0.40, 
        description="Minimum dollar bounce from Gold Wall to trigger entry"
    )
    bounce_max_usd: float = Field(
        default=3.50, 
        description="Maximum dollar distance from Gold Wall for entry"
    )
    cooldown_seconds: float = Field(
        default=20.0, 
        description="Signal cooldown seconds for Gold strategy"
    )


class AppSettings(BaseModel):
    mt5: MT5Config = Field(default_factory=MT5Config)
    exchange: ExchangeConfig = Field(default_factory=ExchangeConfig)
    whale: WhaleDetectionConfig = Field(default_factory=WhaleDetectionConfig)
    gold: GoldStrategyConfig = Field(default_factory=GoldStrategyConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    active_strategy: str = Field(
        default="auto", 
        description="Active algorithmic strategy: 'auto', 'whale', or 'gold'"
    )
    theme: str = Field(default="dark", description="GUI Theme")
    log_level: str = Field(default="INFO", description="Logging verbosity")

    def is_gold_active(self) -> bool:
        """Determines if the specialized Gold strategy should be active."""
        if self.active_strategy.lower() == "gold":
            return True
        if self.active_strategy.lower() == "whale":
            return False
        # 'auto' detection
        syms = f"{self.exchange.crypto_symbol} {self.exchange.mt5_symbol}".upper()
        return "XAU" in syms or "GOLD" in syms or "PAXG" in syms

    def apply_preset(self, preset_name: str) -> None:
        """Apply pre-configured institutional parameters for specific assets."""
        preset = preset_name.lower()
        if "gold" in preset or "xau" in preset:
            self.exchange.crypto_symbol = "PAXGUSDT"
            self.exchange.mt5_symbol = "XAUUSDm"
            self.exchange.exchange = "binance"
            self.exchange.market_type = "linear"
            self.active_strategy = "gold"
            self.risk.atr_timeframe = "1m"
            self.risk.sl_atr_mult = 1.3
            self.risk.tp_atr_mult = 2.6
        elif "btc" in preset or "bitcoin" in preset:
            self.exchange.crypto_symbol = "BTCUSDT"
            self.exchange.mt5_symbol = "BTCUSDm"
            self.exchange.exchange = "binance"
            self.exchange.market_type = "linear"
            self.active_strategy = "whale"
            self.risk.atr_timeframe = "5m"
            self.risk.sl_atr_mult = 1.5
            self.risk.tp_atr_mult = 3.0

    def save_to_file(self, filepath: Optional[Path | str] = None) -> None:
        path = Path(filepath) if filepath else DEFAULT_CONFIG_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.model_dump_json(indent=2))

    @classmethod
    def load_from_file(cls, filepath: Optional[Path | str] = None) -> AppSettings:
        path = Path(filepath) if filepath else DEFAULT_CONFIG_PATH
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return cls.model_validate(data)
            except Exception:
                return cls()
        return cls()

