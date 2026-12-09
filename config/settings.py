"""
Configuration and settings management for Autonomous Institutional Order Flow Trading Terminal (VetegaBot).
"""

from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Dict, Any, Optional, List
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
    be_profit_lock_atr: float = Field(
        default=0.0,
        description="Extra ATR profit buffer locked when Break-Even triggers (covers spread/fees)"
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
    auto_flip_on_counter_flow: bool = Field(
        default=False,
        description="Close adverse position and immediately open reverse trade on large counter-order flow"
    )
    flip_adverse_atr_mult: float = Field(
        default=1.5,
        description="Minimum adverse price move (in ATR multiples) before auto-flip can trigger"
    )
    flip_cooldown_seconds: float = Field(
        default=120.0,
        description="Minimum seconds between consecutive position flips to prevent whipsaw"
    )
    min_trade_hold_seconds: float = Field(
        default=45.0,
        description="Minimum seconds a trade must be held before auto-flip can close it"
    )
    enable_trading_brain: bool = Field(
        default=True,
        description="Enable TradingBrain (V3 3-Confirmation, SniperZones & Safety Gates)"
    )
    enable_day_trader_auto: bool = Field(
        default=True,
        description="Enable 24/7 Autonomous Day-Trader ORB Engine (Gold & Bitcoin)"
    )
    enable_break_even: bool = Field(
        default=True,
        description="Enable Break-Even SL shift when trade reaches be_shift_atr_mult profit"
    )
    no_sl_no_tp_mode: bool = Field(
        default=False,
        description="No SL, No TP, No Break-Even mode: closes position on EMA9/21 cross or Trend Reversal"
    )
    enable_time_tabula: bool = Field(
        default=True,
        description="Enable Time Tabula pre-planned Market Roadmap & Historical Zone Memory"
    )
    enable_tabula_post_entry_guard: bool = Field(
        default=True,
        description="Enable continuous Post-Entry Behavior Watchdog for defensive SL lock & thesis-broken early exit"
    )


class GoldStrategyConfig(BaseModel):
    enabled: bool = Field(
        default=True, 
        description="Enable specialized Gold Strategy"
    )
    min_wall_notional_usd: float = Field(
        default=2500.0, 
        description="Minimum order book level USD value to qualify as a Gold Liquidity Wall (~1 oz)"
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
        default=2000.0, 
        description="Aggressive Gold market trade size in USD (~0.75 oz) to trigger tape momentum"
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


class AIProviderProfile(BaseModel):
    """Single pluggable AI provider configuration (Muse AI, Gemini, OpenAI, Claude, Local, Custom)."""

    name: str = Field(default="Muse AI (muse.ai)", description="Display profile name")
    provider_type: str = Field(
        default="muse",
        description="Provider identifier: 'muse', 'openai', 'gemini', 'anthropic', 'openrouter', 'ollama', 'custom'",
    )
    base_url: str = Field(default="https://api.meta.ai/v1", description="API base endpoint URL")
    model: str = Field(default="muse-spark-1.3", description="Target model ID")
    api_key: str = Field(default="", description="API key (or leave blank to read standard env var)")
    api_format: str = Field(
        default="openai_chat",
        description="Protocol dialect: 'openai_chat', 'openai_responses', 'gemini_native', 'anthropic'",
    )
    enabled: bool = Field(default=True, description="Whether this AI profile is active for selection")
    extra_headers: Dict[str, str] = Field(default_factory=dict, description="Optional custom HTTP headers")


def default_ai_profiles() -> List[AIProviderProfile]:
    """Built-in pluggable AI presets led by Meta Muse AI (muse.ai)."""
    return [
        AIProviderProfile(
            name="Muse AI (muse.ai)",
            provider_type="muse",
            base_url="https://api.meta.ai/v1",
            model="muse-spark-1.3",
            api_format="openai_chat",
        ),
        AIProviderProfile(
            name="Google Gemini",
            provider_type="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model="gemini-3.5-flash-lite",
            api_format="openai_chat",
        ),
        AIProviderProfile(
            name="OpenAI (ChatGPT)",
            provider_type="openai",
            base_url="https://api.openai.com/v1",
            model="gpt-4.1-mini",
            api_format="openai_chat",
        ),
        AIProviderProfile(
            name="Anthropic Claude",
            provider_type="anthropic",
            base_url="https://api.anthropic.com/v1",
            model="claude-sonnet-4-20250514",
            api_format="anthropic",
        ),
        AIProviderProfile(
            name="OpenRouter",
            provider_type="openrouter",
            base_url="https://openrouter.ai/api/v1",
            model="deepseek/deepseek-chat",
            api_format="openai_chat",
        ),
        AIProviderProfile(
            name="Local Ollama",
            provider_type="ollama",
            base_url="http://localhost:11434/v1",
            model="qwen2.5:14b",
            api_format="openai_chat",
        ),
    ]


class AIConfig(BaseModel):
    """Multi-provider Chart AI Advisor & Pluggable External AI Engine settings."""

    enabled: bool = Field(default=True, description="Enable External Chart AI Advisor integration")
    active_profile: str = Field(default="Muse AI (muse.ai)", description="Selected active AI profile name")
    profiles: List[AIProviderProfile] = Field(
        default_factory=default_ai_profiles,
        description="Registered AI provider profiles (Muse AI, Gemini, OpenAI, Claude, Custom, etc.)",
    )
    auto_analyze_interval_sec: float = Field(
        default=0.0,
        description="Optional automatic chart scan interval in seconds (0 = manual on-demand button only)",
    )
    analyze_on_rejection: bool = Field(
        default=False,
        description="Automatically consult active AI when a high-score rejection point triggers",
    )
    require_ai_alignment_for_auto_trade: bool = Field(
        default=False,
        description="When True, block automated entries that contradict fresh high-confidence AI bias",
    )
    min_ai_confidence: float = Field(
        default=0.65,
        description="Confidence threshold [0-1] for AI directional gating or high-conviction chart callouts",
    )
    temperature: float = Field(default=0.15, description="Sampling temperature for AI chart analysis")
    timeout_seconds: float = Field(default=20.0, description="HTTP request timeout per AI call")

    def get_active_profile(self, profile_name: Optional[str] = None) -> AIProviderProfile:
        """Return matching AIProviderProfile by name, falling back cleanly to active/first profile."""
        target = (profile_name or self.active_profile or "").strip().lower()
        for prof in self.profiles:
            if prof.name.strip().lower() == target:
                return prof
        for prof in self.profiles:
            if prof.provider_type.strip().lower() == target:
                return prof
        return self.profiles[0] if self.profiles else AIProviderProfile()

    def upsert_profile(self, profile: AIProviderProfile) -> None:
        """Insert or update an AI profile by name without duplicates."""
        for idx, existing in enumerate(self.profiles):
            if existing.name.strip().lower() == profile.name.strip().lower():
                self.profiles[idx] = profile
                return
        self.profiles.append(profile)


class AppSettings(BaseModel):
    mt5: MT5Config = Field(default_factory=MT5Config)
    exchange: ExchangeConfig = Field(default_factory=ExchangeConfig)
    whale: WhaleDetectionConfig = Field(default_factory=WhaleDetectionConfig)
    gold: GoldStrategyConfig = Field(default_factory=GoldStrategyConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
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
            self.exchange.mt5_symbol = "XAUUSD"
            self.exchange.exchange = "all"
            self.exchange.market_type = "spot"
            self.active_strategy = "gold"
            self.risk.atr_timeframe = "5m"
            self.risk.sl_atr_mult = 1.5
            self.risk.tp_atr_mult = 3.0
            self.risk.be_shift_atr_mult = 0.80
            self.risk.be_profit_lock_atr = 0.22
            self.risk.trail_start_atr_mult = 1.25
            self.risk.trail_distance_atr_mult = 0.55
            self.risk.fixed_sl_distance = None
            self.risk.anchor_sl_to_wall = True
            self.gold.min_wall_notional_usd = 25000.0
            self.gold.aggressive_trade_threshold_usd = 8000.0
            self.gold.imbalance_threshold_ratio = 3.0
            self.gold.wall_std_multiplier = 1.8
            self.gold.bounce_min_usd = 0.50
            self.gold.bounce_max_usd = 3.50
            self.gold.cooldown_seconds = 300.0
        elif "btc" in preset or "bitcoin" in preset:
            self.exchange.crypto_symbol = "BTCUSDT"
            self.exchange.mt5_symbol = "BTCUSD"
            self.exchange.exchange = "all"
            self.exchange.market_type = "linear"
            self.active_strategy = "whale"
            self.risk.atr_timeframe = "15m"
            self.risk.sl_atr_mult = 1.8
            self.risk.tp_atr_mult = 4.5
            self.risk.be_shift_atr_mult = 1.2
            self.risk.be_profit_lock_atr = 0.35
            self.risk.trail_start_atr_mult = 1.8
            self.risk.trail_distance_atr_mult = 0.85
            self.risk.fixed_sl_distance = None
            self.risk.anchor_sl_to_wall = True
            self.whale.min_wall_notional_usd = 200000.0
            self.whale.aggressive_trade_threshold_usd = 60000.0
            self.whale.imbalance_threshold_ratio = 3.0
            self.whale.wall_std_multiplier = 1.8
            self.whale.exit_on_wall_pull = False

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

