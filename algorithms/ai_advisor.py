"""
Universal Pluggable Chart AI Advisor Engine (Muse AI / Meta Model API + Multi-Provider Copilot).

Supports Meta Muse AI (https://muse.ai/ -> https://api.meta.ai/v1), Google Gemini,
OpenAI, Anthropic Claude, OpenRouter, Local Ollama, and any custom OpenAI/REST AI
via a single normalized schema and pluggable provider registry.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from algorithms.day_trader_skills import _compute_atr, _compute_ema, _compute_rsi, _session_info
from config.settings import AIConfig, AIProviderProfile, AppSettings

logger = logging.getLogger("VetegaBot.AIAdvisor")

HttpRequester = Callable[[str, Dict[str, str], Dict[str, Any], float], Dict[str, Any]]

PROVIDER_SPECS: Dict[str, Dict[str, Any]] = {
    "muse": {
        "label": "Muse AI (muse.ai)",
        "base_url": "https://api.meta.ai/v1",
        "model": "muse-spark-1.3",
        "api_format": "openai_chat",
        "env_vars": ("MODEL_API_KEY", "META_API_KEY", "MUSE_API_KEY"),
        "requires_key": True,
    },
    "gemini": {
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-3.5-flash-lite",
        "api_format": "openai_chat",
        "env_vars": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "requires_key": True,
    },
    "openai": {
        "label": "OpenAI (ChatGPT)",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4.1-mini",
        "api_format": "openai_chat",
        "env_vars": ("OPENAI_API_KEY",),
        "requires_key": True,
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "base_url": "https://api.anthropic.com/v1",
        "model": "claude-sonnet-4-20250514",
        "api_format": "anthropic",
        "env_vars": ("ANTHROPIC_API_KEY",),
        "requires_key": True,
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "deepseek/deepseek-chat",
        "api_format": "openai_chat",
        "env_vars": ("OPENROUTER_API_KEY",),
        "requires_key": True,
    },
    "ollama": {
        "label": "Local Ollama",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5:14b",
        "api_format": "openai_chat",
        "env_vars": (),
        "requires_key": False,
    },
    "custom": {
        "label": "Custom AI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4.1-mini",
        "api_format": "openai_chat",
        "env_vars": ("CUSTOM_AI_API_KEY", "MODEL_API_KEY", "OPENAI_API_KEY"),
        "requires_key": True,
    },
}

_SYSTEM_PROMPT = (
    "You are an elite intraday Quantitative Gold (XAUUSD) and Crypto (BTCUSD) scalping strategist.\n"
    "Follow the highest-win-rate institutional intraday playbook on the provided `institutional_research` dossier:\n"
    "1. BIAS & VALUE PULLBACK: Establish trend bias from 1H/15M Trend + EMA21/50 & Session VWAP. Prefer trading WITH the dominant "
    "intraday flow after a Liquidity Sweep (SSL/BSL), EMA9/21/VWAP pullback, FVG/Order Block tap, or Kyle's Lambda Absorption/Rejection.\n"
    "2. ACTIONABLE PRECISION OVER PASSIVE WAIT: Whenever directional confluence (MTF/VWAP/EMA21/Sweep/Absorption/V3) provides a clear "
    "intraday edge (`quant_bias` BUY or SELL or clear momentum reversal), output BUY or SELL with exact tight levels. Output WAIT ONLY "
    "when market is genuinely flat/choppy 50-50 noise or spread is abnormally high.\n"
    "3. COMPACT SHORT SL & TP (CRITICAL): Keep setups tight and realistic for quick intraday execution!\n"
    "   - entry_price: near live Bid/Ask or tight EMA9/21 pullback.\n"
    "   - sl_price: tight structural stop (~0.8x to 1.6x ATR) safely just behind the immediate M1/M5 swing or rejection wick.\n"
    "   - tp_price: crisp achievable short target (1.5x to 2.2x SL distance, R:R >= 1.5) at nearest opposing swing/liquidity/EMA.\n"
    "4. Respond STRICTLY as a single valid JSON object (no prose outside JSON) with keys:\n"
    "bias ('BUY'|'SELL'|'WAIT'), setup_grade ('A+'|'A'|'B'|'WAIT'), setup_type (short label e.g. 'SSL Sweep + VWAP'), "
    "confidence (float 0.0-1.0), entry_price (float), sl_price (float), tp_price (float), tp2_price (float), "
    "invalidation (short string), summary (1 concise sentence), confluence_factors (up to 3 short strings), "
    "risk_warnings (up to 2 short strings), key_reasons (up to 3 short strings)."
)


@dataclass
class ChartAIAnalysis:
    """Normalized structured output returned by any connected chart AI model."""

    provider_name: str
    model: str
    symbol: str
    timeframe: str
    bias: str = "WAIT"
    confidence: float = 0.0
    entry_price: float = 0.0
    sl_price: float = 0.0
    tp_price: float = 0.0
    tp2_price: float = 0.0
    rr_ratio: float = 0.0
    sl_points: float = 0.0
    tp_points: float = 0.0
    setup_grade: str = "WAIT"
    setup_type: str = ""
    confluence_score: int = 0
    mtf_summary: str = ""
    confluence_factors: List[str] = field(default_factory=list)
    risk_warnings: List[str] = field(default_factory=list)
    invalidation: str = ""
    summary: str = ""
    key_reasons: List[str] = field(default_factory=list)
    raw_text: str = ""
    latency_ms: float = 0.0
    timestamp: float = field(default_factory=time.time)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_name": self.provider_name,
            "model": self.model,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "bias": self.bias,
            "confidence": round(self.confidence, 3),
            "entry_price": round(self.entry_price, 2),
            "sl_price": round(self.sl_price, 2),
            "tp_price": round(self.tp_price, 2),
            "tp2_price": round(self.tp2_price, 2),
            "rr_ratio": round(self.rr_ratio, 2),
            "sl_points": round(self.sl_points, 2),
            "tp_points": round(self.tp_points, 2),
            "setup_grade": self.setup_grade,
            "setup_type": self.setup_type,
            "confluence_score": int(self.confluence_score),
            "mtf_summary": self.mtf_summary,
            "confluence_factors": list(self.confluence_factors),
            "risk_warnings": list(self.risk_warnings),
            "invalidation": self.invalidation,
            "summary": self.summary,
            "key_reasons": list(self.key_reasons),
            "latency_ms": round(self.latency_ms, 1),
            "timestamp": self.timestamp,
            "error": self.error,
        }


def resolve_profile_api_key(profile: AIProviderProfile) -> str:
    """Resolve API key from profile field or matching provider environment variables."""
    direct = (profile.api_key or "").strip()
    if direct:
        return direct
    spec = PROVIDER_SPECS.get((profile.provider_type or "").lower(), PROVIDER_SPECS["custom"])
    for env_name in spec.get("env_vars", ()):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    return ""


def _resolve_endpoint(base_url: str, api_format: str, model: str) -> str:
    """Normalize endpoint path cleanly without doubling version or action suffixes."""
    base = (base_url or "https://api.meta.ai/v1").strip().rstrip("/")
    fmt = (api_format or "openai_chat").lower()
    if fmt == "openai_responses":
        return base if base.endswith("/responses") else f"{base}/responses"
    if fmt == "anthropic":
        return base if base.endswith("/messages") else f"{base}/messages"
    if fmt == "gemini_native":
        if ":generateContent" in base:
            return base
        return f"{base}/models/{model}:generateContent"
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def _build_request_spec(
    profile: AIProviderProfile,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.15,
) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
    """Build URL, HTTP headers, and JSON body uniformly for any configured AI dialect."""
    fmt = (profile.api_format or "openai_chat").lower()
    url = _resolve_endpoint(profile.base_url, fmt, profile.model)
    headers: Dict[str, str] = {
        "Content-Type": "application/json",
        "User-Agent": "VetegaBot-AIAdvisor/1.0",
    }
    if profile.extra_headers:
        headers.update({str(k): str(v) for k, v in profile.extra_headers.items()})

    if fmt == "anthropic":
        if api_key:
            headers["x-api-key"] = api_key
        headers.setdefault("anthropic-version", "2023-06-01")
        payload = {
            "model": profile.model,
            "max_tokens": 850,
            "temperature": temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
    elif fmt == "gemini_native":
        if api_key:
            headers["x-goog-api-key"] = api_key
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": 900},
        }
    elif fmt == "openai_responses":
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": profile.model,
            "instructions": system_prompt,
            "input": user_prompt,
            "temperature": temperature,
        }
    else:  # openai_chat (Meta Muse AI api.meta.ai/v1, OpenAI, Gemini OpenAI-compat, OpenRouter, Ollama, Custom)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": profile.model,
            "temperature": temperature,
            "max_tokens": 850,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
    return url, headers, payload


def _extract_response_text(api_format: str, data: Dict[str, Any]) -> str:
    """Extract text body uniformly from OpenAI Chat, Meta Responses, Anthropic, or Gemini responses."""
    fmt = (api_format or "openai_chat").lower()
    if not isinstance(data, dict):
        return str(data or "")

    if fmt == "anthropic":
        blocks = data.get("content") or []
        return "\n".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()

    if fmt == "gemini_native":
        cands = data.get("candidates") or []
        if cands and isinstance(cands[0], dict):
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            return "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()

    if fmt == "openai_responses":
        if isinstance(data.get("output_text"), str) and data["output_text"].strip():
            return data["output_text"].strip()
        out_items = data.get("output") or []
        texts: List[str] = []
        for item in out_items:
            if not isinstance(item, dict):
                continue
            for block in (item.get("content") or []):
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    texts.append(block["text"])
        if texts:
            return "\n".join(texts).strip()

    choices = data.get("choices") or []
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        if isinstance(msg.get("content"), str):
            return msg["content"].strip()
        if isinstance(choices[0].get("text"), str):
            return choices[0]["text"].strip()
    return json.dumps(data)


def _parse_structured_analysis(
    raw_text: str,
    *,
    provider_name: str,
    model: str,
    symbol: str,
    timeframe: str,
    latency_ms: float,
) -> ChartAIAnalysis:
    """Parse AI model text (JSON block or plain prose fallback) into ChartAIAnalysis."""
    cleaned = (raw_text or "").strip()
    json_match = re.search(r"\{[\s\S]*\}", cleaned)
    parsed: Dict[str, Any] = {}
    if json_match:
        try:
            parsed = json.loads(json_match.group(0))
        except json.JSONDecodeError:
            parsed = {}

    raw_bias = str(parsed.get("bias", "")).strip().upper()
    if raw_bias not in ("BUY", "SELL", "WAIT"):
        up = cleaned.upper()
        if "BUY" in up and "SELL" not in up:
            raw_bias = "BUY"
        elif "SELL" in up and "BUY" not in up:
            raw_bias = "SELL"
        else:
            raw_bias = "WAIT"

    try:
        conf = float(parsed.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    if conf > 1.0:
        conf = conf / 100.0
    conf = max(0.0, min(1.0, conf))

    def _flt(key: str) -> float:
        try:
            val = float(parsed.get(key, 0.0) or 0.0)
            return val if math.isfinite(val) else 0.0
        except (TypeError, ValueError):
            return 0.0

    def _str_list(key: str, limit: int) -> List[str]:
        val = parsed.get(key)
        return [str(r) for r in val[:limit]] if isinstance(val, list) else []

    setup_grade = str(parsed.get("setup_grade", "") or "").strip().upper()
    if setup_grade not in ("A+", "A", "B", "C", "WAIT"):
        setup_grade = ("A+" if conf >= 0.80 else ("A" if conf >= 0.70 else "B")) if raw_bias in ("BUY", "SELL") else "WAIT"

    reason_list = _str_list("key_reasons", 4)
    confluence_list = _str_list("confluence_factors", 5) or reason_list[:3]
    warn_list = _str_list("risk_warnings", 3)
    summary = str(parsed.get("summary") or cleaned[:260]).strip()

    return ChartAIAnalysis(
        provider_name=provider_name,
        model=model,
        symbol=symbol,
        timeframe=timeframe,
        bias=raw_bias,
        confidence=conf,
        entry_price=_flt("entry_price"),
        sl_price=_flt("sl_price"),
        tp_price=_flt("tp_price"),
        tp2_price=_flt("tp2_price"),
        setup_grade=setup_grade,
        setup_type=str(parsed.get("setup_type", "") or "").strip()[:48],
        confluence_factors=confluence_list,
        risk_warnings=warn_list,
        invalidation=str(parsed.get("invalidation", "") or ""),
        summary=summary,
        key_reasons=reason_list,
        raw_text=cleaned,
        latency_ms=latency_ms,
    )


def _default_http_post_json(
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    timeout: float,
) -> Dict[str, Any]:
    """Perform HTTP POST JSON request using Python stdlib urllib."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=max(3.0, float(timeout))) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:350]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {err_body or exc.reason}") from exc


def _extract_ohlcv(bars: Sequence[Dict[str, Any]]) -> List[Dict[str, float]]:
    """Normalize arbitrary candle dictionaries into clean positive float OHLCV rows."""
    cleaned: List[Dict[str, float]] = []
    for c in bars or ():
        o = float(c.get("open", 0.0) or 0.0)
        h = float(c.get("high", 0.0) or 0.0)
        l = float(c.get("low", 0.0) or 0.0)
        cl = float(c.get("close", 0.0) or 0.0)
        if min(o, h, l, cl) <= 0.0:
            continue
        cleaned.append({
            "timestamp": float(c.get("timestamp", 0.0) or 0.0),
            "open": o,
            "high": max(h, o, cl),
            "low": min(l, o, cl),
            "close": cl,
            "volume": max(0.0, float(c.get("volume", 0.0) or 0.0)),
        })
    return cleaned


def _analyze_tf_structure(bars: Sequence[Dict[str, Any]], live_price: float = 0.0) -> Dict[str, Any]:
    """Compute EMA trend, RSI, ATR, swing points, BOS/CHoCH, and liquidity sweeps for one timeframe."""
    rows = _extract_ohlcv(bars)
    if len(rows) < 6:
        return {"bars": len(rows), "trend": "NEUTRAL", "atr": 0.0, "rsi": 50.0, "ema9": 0.0, "ema21": 0.0, "ema50": 0.0}

    closes = [r["close"] for r in rows]
    px = live_price if live_price > 0 else closes[-1]
    atr = max(_compute_atr(rows, period=14), max(px * 0.0005, 0.25))
    ema9 = _compute_ema(closes[-40:], 9)
    ema21 = _compute_ema(closes[-60:], 21)
    ema50 = _compute_ema(closes[-100:], 50) if len(closes) >= 25 else ema21
    rsi = _compute_rsi(closes[-50:], 14)

    # 2-bar left/right fractal swing points
    swing_highs: List[Tuple[int, float]] = []
    swing_lows: List[Tuple[int, float]] = []
    for i in range(2, len(rows) - 2):
        hi_i, lo_i = rows[i]["high"], rows[i]["low"]
        if hi_i >= max(rows[i - 2]["high"], rows[i - 1]["high"]) and hi_i > max(rows[i + 1]["high"], rows[i + 2]["high"]):
            swing_highs.append((i, hi_i))
        if lo_i <= min(rows[i - 2]["low"], rows[i - 1]["low"]) and lo_i < min(rows[i + 1]["low"], rows[i + 2]["low"]):
            swing_lows.append((i, lo_i))

    if not swing_highs:
        hi_idx = max(range(len(rows)), key=lambda idx: rows[idx]["high"])
        swing_highs = [(hi_idx, rows[hi_idx]["high"])]
    if not swing_lows:
        lo_idx = min(range(len(rows)), key=lambda idx: rows[idx]["low"])
        swing_lows = [(lo_idx, rows[lo_idx]["low"])]

    last_sh = swing_highs[-1][1]
    prev_sh = swing_highs[-2][1] if len(swing_highs) >= 2 else last_sh
    last_sl = swing_lows[-1][1]
    prev_sl = swing_lows[-2][1] if len(swing_lows) >= 2 else last_sl

    structure = "RANGE"
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        if last_sh > prev_sh and last_sl > prev_sl:
            structure = "HH_HL"
        elif last_sh < prev_sh and last_sl < prev_sl:
            structure = "LH_LL"

    # BOS / CHoCH & recent stop-hunt liquidity sweeps
    bos = "NONE"
    choch = "NONE"
    recent_close = closes[-1]
    if recent_close > last_sh:
        bos = "BULLISH_BOS"
        if structure == "LH_LL":
            choch = "BULLISH_CHOCH"
    elif recent_close < last_sl:
        bos = "BEARISH_BOS"
        if structure == "HH_HL":
            choch = "BEARISH_CHOCH"

    sweep = "NONE"
    prior_sh = prev_sh if swing_highs[-1][0] >= len(rows) - 6 and len(swing_highs) >= 2 else last_sh
    prior_sl = prev_sl if swing_lows[-1][0] >= len(rows) - 6 and len(swing_lows) >= 2 else last_sl
    for bar in rows[-6:]:
        rng = max(bar["high"] - bar["low"], 1e-6)
        lower_wick_pct = (min(bar["open"], bar["close"]) - bar["low"]) / rng
        upper_wick_pct = (bar["high"] - max(bar["open"], bar["close"])) / rng
        if bar["low"] < prior_sl and bar["close"] > prior_sl and lower_wick_pct >= 0.30:
            sweep = "BULLISH_SSL_SWEEP"
        elif bar["high"] > prior_sh and bar["close"] < prior_sh and upper_wick_pct >= 0.30:
            sweep = "BEARISH_BSL_SWEEP"

    trend = "NEUTRAL"
    if ema9 > ema21 and px >= ema21 and (structure == "HH_HL" or bos == "BULLISH_BOS" or px >= ema50):
        trend = "BULLISH"
    elif ema9 < ema21 and px <= ema21 and (structure == "LH_LL" or bos == "BEARISH_BOS" or px <= ema50):
        trend = "BEARISH"
    elif ema9 > ema21 * 1.0004 and px > ema21:
        trend = "BULLISH"
    elif ema9 < ema21 * 0.9996 and px < ema21:
        trend = "BEARISH"

    # Cumulative VWAP & Volume Z-score
    vol_sum = sum(r["volume"] for r in rows[-40:])
    vwap = 0.0
    if vol_sum > 0:
        vwap = sum(((r["high"] + r["low"] + r["close"]) / 3.0) * r["volume"] for r in rows[-40:]) / vol_sum
    vols = [r["volume"] for r in rows[-20:-1] if r["volume"] > 0]
    vol_z = 0.0
    if len(vols) >= 5 and rows[-1]["volume"] > 0:
        mean_v = sum(vols) / len(vols)
        std_v = max(1e-6, math.sqrt(sum((x - mean_v) ** 2 for x in vols) / len(vols)))
        vol_z = round((rows[-1]["volume"] - mean_v) / std_v, 2)

    return {
        "bars": len(rows),
        "trend": trend,
        "structure": structure,
        "bos": bos,
        "choch": choch,
        "sweep": sweep,
        "atr": round(atr, 2),
        "rsi": round(rsi, 1),
        "ema9": round(ema9, 2),
        "ema21": round(ema21, 2),
        "ema50": round(ema50, 2),
        "vwap": round(vwap, 2),
        "vol_z": vol_z,
        "last_swing_high": round(last_sh, 2),
        "last_swing_low": round(last_sl, 2),
        "recent_high": round(max(r["high"] for r in rows[-30:]), 2),
        "recent_low": round(min(r["low"] for r in rows[-30:]), 2),
        "last_ts": int(rows[-1]["timestamp"]),
    }


def _detect_fvgs_and_obs(bars: Sequence[Dict[str, Any]], atr: float) -> Dict[str, Any]:
    """Detect unmitigated Bull/Bear Fair Value Gaps and nearest institutional Order Blocks."""
    rows = _extract_ohlcv(bars)[-45:]
    if len(rows) < 5 or atr <= 0:
        return {"bull_fvgs": [], "bear_fvgs": [], "bull_obs": [], "bear_obs": []}

    min_gap = max(atr * 0.12, 0.05)
    bull_fvgs: List[Dict[str, float]] = []
    bear_fvgs: List[Dict[str, float]] = []
    bull_obs: List[Dict[str, float]] = []
    bear_obs: List[Dict[str, float]] = []

    for i in range(2, len(rows)):
        c0, c1, c2 = rows[i - 2], rows[i - 1], rows[i]
        # Bullish FVG: candle[i-2].high < candle[i].low and still unmitigated afterwards
        if c2["low"] - c0["high"] >= min_gap:
            subsequent_min = min((r["close"] for r in rows[i + 1:]), default=c2["close"])
            if subsequent_min >= c0["high"]:
                bull_fvgs.append({"low": round(c0["high"], 2), "high": round(c2["low"], 2), "mid": round(0.5 * (c0["high"] + c2["low"]), 2)})
        # Bearish FVG: candle[i-2].low > candle[i].high
        if c0["low"] - c2["high"] >= min_gap:
            subsequent_max = max((r["close"] for r in rows[i + 1:]), default=c2["close"])
            if subsequent_max <= c0["low"]:
                bear_fvgs.append({"low": round(c2["high"], 2), "high": round(c0["low"], 2), "mid": round(0.5 * (c2["high"] + c0["low"]), 2)})

        # Displacement Order Block: opposing candle immediately prior to >= 1.15 ATR impulse body
        body_move = c2["close"] - c2["open"]
        if body_move >= atr * 1.15 and c1["close"] <= c1["open"]:
            bull_obs.append({"low": round(c1["low"], 2), "high": round(c1["high"], 2), "mid": round(0.5 * (c1["low"] + c1["high"]), 2)})
        elif -body_move >= atr * 1.15 and c1["close"] >= c1["open"]:
            bear_obs.append({"low": round(c1["low"], 2), "high": round(c1["high"], 2), "mid": round(0.5 * (c1["low"] + c1["high"]), 2)})

    return {
        "bull_fvgs": bull_fvgs[-2:],
        "bear_fvgs": bear_fvgs[-2:],
        "bull_obs": bull_obs[-2:],
        "bear_obs": bear_obs[-2:],
    }


def _build_candidate_trade_plans(
    *,
    live_bid: float,
    live_ask: float,
    ltf: Dict[str, Any],
    htf_1h: Dict[str, Any],
    zones: Dict[str, Any],
    rejections: Sequence[Dict[str, Any]],
    roadmap: Dict[str, Any],
    bid_walls: Sequence[Dict[str, Any]],
    ask_walls: Sequence[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Anchor deterministic BUY & SELL SL/TP candidates to real swings, rejections, and FVGs."""
    atr = max(float(ltf.get("atr", 0.0) or 0.0), float(roadmap.get("atr", 0.0) or 0.0), 1.0)
    mid = 0.5 * (live_bid + live_ask) if (live_bid > 0 and live_ask > 0) else max(live_bid, live_ask)
    buy_entry = round(live_ask if live_ask > 0 else mid, 2)
    sell_entry = round(live_bid if live_bid > 0 else mid, 2)
    sl_buf = max(atr * 0.25, 0.25)

    # Compact intraday Buy SL anchors behind local swing/OB/rejection/wall (0.65-1.85 ATR)
    buy_supports = [
        float(ltf.get("last_swing_low", 0.0) or 0.0),
        float(ltf.get("ema21", 0.0) or 0.0),
        *[float(r.get("structural_sl", 0.0) or 0.0) for r in rejections if str(r.get("side", "")).upper() == "BUY"],
        *[float(z.get("low", 0.0) or 0.0) for z in (zones.get("bull_obs") or [])],
        *[float(w.get("price", 0.0) or 0.0) for w in bid_walls[:2]],
    ]
    valid_buy_sl_cands = [p - sl_buf for p in buy_supports if 0.0 < p < buy_entry and (atr * 0.65) <= (buy_entry - (p - sl_buf)) <= (atr * 1.85)]
    tab_buy0 = (roadmap.get("buy_zones") or [None])[0]
    if isinstance(tab_buy0, dict) and float(tab_buy0.get("planned_sl", 0.0) or 0.0) < buy_entry:
        cand_sl = float(tab_buy0["planned_sl"])
        if (atr * 0.65) <= (buy_entry - cand_sl) <= (atr * 1.85):
            valid_buy_sl_cands.append(cand_sl)
    buy_sl = round(min(valid_buy_sl_cands) if valid_buy_sl_cands else (buy_entry - max(atr * 1.15, 1.2)), 2)
    buy_risk = max(0.5, buy_entry - buy_sl)

    buy_targets = [
        float(ltf.get("last_swing_high", 0.0) or 0.0),
        float(ltf.get("recent_high", 0.0) or 0.0),
        *[float(w.get("price", 0.0) or 0.0) for w in ask_walls[:2]],
    ]
    tab_sell0 = (roadmap.get("sell_zones") or [None])[0]
    if isinstance(tab_sell0, dict) and float(tab_sell0.get("target_price", 0.0) or 0.0) > buy_entry:
        buy_targets.append(float(tab_sell0["target_price"]))
    valid_buy_tps = sorted(p for p in buy_targets if (buy_entry + 1.55 * buy_risk) <= p <= (buy_entry + max(atr * 3.6, 2.4 * buy_risk)))
    buy_tp1 = round(valid_buy_tps[0] if valid_buy_tps else (buy_entry + (1.85 * buy_risk)), 2)
    buy_tp2 = round(valid_buy_tps[1] if len(valid_buy_tps) >= 2 and valid_buy_tps[1] > buy_tp1 else (buy_entry + (2.5 * buy_risk)), 2)

    # Compact intraday Sell SL anchors behind local swing/OB/rejection/wall (0.65-1.85 ATR)
    sell_resists = [
        float(ltf.get("last_swing_high", 0.0) or 0.0),
        float(ltf.get("ema21", 0.0) or 0.0),
        *[float(r.get("structural_sl", 0.0) or 0.0) for r in rejections if str(r.get("side", "")).upper() == "SELL"],
        *[float(z.get("high", 0.0) or 0.0) for z in (zones.get("bear_obs") or [])],
        *[float(w.get("price", 0.0) or 0.0) for w in ask_walls[:2]],
    ]
    valid_sell_sl_cands = [p + sl_buf for p in sell_resists if p > sell_entry and (atr * 0.65) <= ((p + sl_buf) - sell_entry) <= (atr * 1.85)]
    if isinstance(tab_sell0, dict) and float(tab_sell0.get("planned_sl", 0.0) or 0.0) > sell_entry:
        cand_sl = float(tab_sell0["planned_sl"])
        if (atr * 0.65) <= (cand_sl - sell_entry) <= (atr * 1.85):
            valid_sell_sl_cands.append(cand_sl)
    sell_sl = round(max(valid_sell_sl_cands) if valid_sell_sl_cands else (sell_entry + max(atr * 1.15, 1.2)), 2)
    sell_risk = max(0.5, sell_sl - sell_entry)

    sell_targets = [
        float(ltf.get("last_swing_low", 0.0) or 0.0),
        float(ltf.get("recent_low", 0.0) or 0.0),
        *[float(w.get("price", 0.0) or 0.0) for w in bid_walls[:2]],
    ]
    if isinstance(tab_buy0, dict) and float(tab_buy0.get("target_price", 0.0) or 0.0) < sell_entry:
        sell_targets.append(float(tab_buy0["target_price"]))
    valid_sell_tps = sorted((p for p in sell_targets if max(0.0, sell_entry - max(atr * 3.6, 2.4 * sell_risk)) <= p <= (sell_entry - 1.55 * sell_risk)), reverse=True)
    sell_tp1 = round(valid_sell_tps[0] if valid_sell_tps else (sell_entry - (1.85 * sell_risk)), 2)
    sell_tp2 = round(valid_sell_tps[1] if len(valid_sell_tps) >= 2 and valid_sell_tps[1] < sell_tp1 else (sell_entry - (2.5 * sell_risk)), 2)

    return {
        "BUY": {
            "entry": buy_entry,
            "sl": buy_sl,
            "tp1": buy_tp1,
            "tp2": buy_tp2,
            "rr": round((buy_tp1 - buy_entry) / buy_risk, 2),
        },
        "SELL": {
            "entry": sell_entry,
            "sl": sell_sl,
            "tp1": sell_tp1,
            "tp2": sell_tp2,
            "rr": round((sell_entry - sell_tp1) / sell_risk, 2),
        },
    }


def _score_directional_confluence(
    *,
    mid: float,
    spread: float,
    ltf: Dict[str, Any],
    htf_15m: Dict[str, Any],
    htf_1h: Dict[str, Any],
    zones: Dict[str, Any],
    dealing_range: Dict[str, Any],
    bubbles: Sequence[Dict[str, Any]],
    rejections: Sequence[Dict[str, Any]],
    roadmap: Dict[str, Any],
    bid_walls: Sequence[Dict[str, Any]],
    ask_walls: Sequence[Dict[str, Any]],
    v3_status: Dict[str, Any],
    hyper_math: Dict[str, Any],
) -> Dict[str, Any]:
    """Compute symmetric 0-100 institutional bull/bear confluence scores and grade."""
    bull_pts, bear_pts = 0, 0
    bull_reasons: List[str] = []
    bear_reasons: List[str] = []
    atr = max(float(ltf.get("atr", 0.0) or 0.0), 1.0)

    # 1. Multi-Timeframe Alignment (up to 25 pts)
    for tf_name, tf_d, w in (("1H", htf_1h, 11), ("15M", htf_15m, 8), ("LTF", ltf, 6)):
        tr = str(tf_d.get("trend", "NEUTRAL"))
        if tr == "BULLISH":
            bull_pts += w
            bull_reasons.append(f"{tf_name} Bullish")
        elif tr == "BEARISH":
            bear_pts += w
            bear_reasons.append(f"{tf_name} Bearish")

    # 2. Structure BOS / CHoCH & Swings (up to 15 pts)
    if ltf.get("bos") == "BULLISH_BOS" or ltf.get("choch") == "BULLISH_CHOCH" or ltf.get("structure") == "HH_HL":
        bull_pts += 15 if ltf.get("choch") == "BULLISH_CHOCH" else 12
        bull_reasons.append(ltf.get("choch") if ltf.get("choch") != "NONE" else (ltf.get("bos") if ltf.get("bos") != "NONE" else "HH/HL"))
    if ltf.get("bos") == "BEARISH_BOS" or ltf.get("choch") == "BEARISH_CHOCH" or ltf.get("structure") == "LH_LL":
        bear_pts += 15 if ltf.get("choch") == "BEARISH_CHOCH" else 12
        bear_reasons.append(ltf.get("choch") if ltf.get("choch") != "NONE" else (ltf.get("bos") if ltf.get("bos") != "NONE" else "LH/LL"))

    # 3. Liquidity Sweeps (up to 16 pts)
    if ltf.get("sweep") == "BULLISH_SSL_SWEEP" or htf_15m.get("sweep") == "BULLISH_SSL_SWEEP":
        bull_pts += 16
        bull_reasons.append("SSL Liquidity Sweep")
    if ltf.get("sweep") == "BEARISH_BSL_SWEEP" or htf_15m.get("sweep") == "BEARISH_BSL_SWEEP":
        bear_pts += 16
        bear_reasons.append("BSL Liquidity Sweep")

    # 4. Value Zone / FVG / OB / Discount-Premium Equilibrium (up to 16 pts)
    rng_pct = float(dealing_range.get("range_pct", 50.0) or 50.0)
    near_bull_zone = any(abs(mid - z["mid"]) <= atr * 1.2 for z in (zones.get("bull_fvgs", []) + zones.get("bull_obs", [])))
    near_bear_zone = any(abs(mid - z["mid"]) <= atr * 1.2 for z in (zones.get("bear_fvgs", []) + zones.get("bear_obs", [])))
    tab_buy_near = any(abs(mid - float(z.get("target_price", 0.0) or 0.0)) <= atr * 1.1 for z in (roadmap.get("buy_zones") or [])[:2])
    tab_sell_near = any(abs(mid - float(z.get("target_price", 0.0) or 0.0)) <= atr * 1.1 for z in (roadmap.get("sell_zones") or [])[:2])

    if rng_pct <= 45.0 or near_bull_zone or tab_buy_near:
        bull_pts += 16 if (near_bull_zone or tab_buy_near) else 10
        bull_reasons.append("Discount/FVG/BuyZone")
    if rng_pct >= 55.0 or near_bear_zone or tab_sell_near:
        bear_pts += 16 if (near_bear_zone or tab_sell_near) else 10
        bear_reasons.append("Premium/FVG/SellZone")

    # 5. Absorption & Top-Class Rejection Microstructure (up to 15 pts)
    if any(str(b.get("side", "")).upper() == "BUY" and abs(mid - float(b.get("price", 0.0) or 0.0)) <= atr * 1.5 for b in bubbles) or any(str(r.get("side", "")).upper() == "BUY" for r in rejections):
        bull_pts += 15
        bull_reasons.append("Bull Absorption/Rejection")
    if any(str(b.get("side", "")).upper() == "SELL" and abs(mid - float(b.get("price", 0.0) or 0.0)) <= atr * 1.5 for b in bubbles) or any(str(r.get("side", "")).upper() == "SELL" for r in rejections):
        bear_pts += 15
        bear_reasons.append("Bear Absorption/Rejection")

    # 6. Whale Walls & V3 Flow / HyperMath (up to 13 pts)
    cvd = float(v3_status.get("cvd", 0.0) or 0.0)
    c1_dir = str(v3_status.get("c1_direction", "")).upper()
    if bid_walls or cvd > 0.5 or c1_dir == "BUY" or str(hyper_math.get("absorption", "")).upper() == "BULLISH_ABSORPTION":
        bull_pts += 10
        bull_reasons.append("V3/BidWall")
    if ask_walls or cvd < -0.5 or c1_dir == "SELL" or str(hyper_math.get("absorption", "")).upper() == "BEARISH_ABSORPTION":
        bear_pts += 10
        bear_reasons.append("V3/AskWall")

    # 7. Anti-Chasing & Spread Penalties
    vwap_dist_atr = float(dealing_range.get("vwap_dist_atr", 0.0) or 0.0)
    rsi_ltf = float(ltf.get("rsi", 50.0) or 50.0)
    if vwap_dist_atr > 1.7 or (rng_pct > 84.0 and ltf.get("sweep") != "BULLISH_SSL_SWEEP") or rsi_ltf > 74.0:
        bull_pts = max(0, bull_pts - 18)
    if vwap_dist_atr < -1.7 or (rng_pct < 16.0 and ltf.get("sweep") != "BEARISH_BSL_SWEEP") or rsi_ltf < 26.0:
        bear_pts = max(0, bear_pts - 18)
    if spread > atr * 0.28:
        bull_pts = max(0, bull_pts - 10)
        bear_pts = max(0, bear_pts - 10)

    bull_pts = min(100, bull_pts)
    bear_pts = min(100, bear_pts)
    diff = bull_pts - bear_pts
    top_score = max(bull_pts, bear_pts)

    if diff >= 10 and bull_pts >= 44:
        q_bias = "BUY"
    elif -diff >= 10 and bear_pts >= 44:
        q_bias = "SELL"
    else:
        q_bias = "WAIT"

    grade = "A+" if top_score >= 72 and q_bias != "WAIT" else ("A" if top_score >= 58 and q_bias != "WAIT" else ("B" if q_bias != "WAIT" else "WAIT"))
    return {
        "quant_bias": q_bias,
        "setup_grade": grade,
        "bull_score": bull_pts,
        "bear_score": bear_pts,
        "top_score": top_score,
        "bull_pillars": bull_reasons[:4],
        "bear_pillars": bear_reasons[:4],
    }


def compute_institutional_market_research(
    *,
    symbol: str,
    timeframe: str,
    candles: Sequence[Dict[str, Any]],
    live_bid: float,
    live_ask: float,
    htf_15m: Sequence[Dict[str, Any]] = (),
    htf_1h: Sequence[Dict[str, Any]] = (),
    bubbles: Sequence[Dict[str, Any]] = (),
    rejections: Sequence[Dict[str, Any]] = (),
    roadmap: Optional[Dict[str, Any]] = None,
    bid_walls: Sequence[Dict[str, Any]] = (),
    ask_walls: Sequence[Dict[str, Any]] = (),
    v3_status: Optional[Dict[str, Any]] = None,
    hyper_math: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute MTF structure, FVGs/OBs, Liquidity Sweeps, OTE Equilibrium, and institutional confluence."""
    rm = roadmap or {}
    v3 = v3_status or {}
    hm = hyper_math or {}
    mid = 0.5 * (live_bid + live_ask) if (live_bid > 0 and live_ask > 0) else max(live_bid, live_ask)
    spread = max(0.0, live_ask - live_bid) if (live_bid > 0 and live_ask > 0) else 0.0

    ltf = _analyze_tf_structure(candles, mid)
    tf15 = _analyze_tf_structure(htf_15m, mid) if htf_15m else {"trend": str(rm.get("trend_direction", "NEUTRAL")), "bars": 0}
    if tf15.get("trend") == "UP":
        tf15["trend"] = "BULLISH"
    elif tf15.get("trend") == "DOWN":
        tf15["trend"] = "BEARISH"
    tf1h = _analyze_tf_structure(htf_1h, mid) if htf_1h else {"trend": "NEUTRAL", "bars": 0}

    atr = max(float(ltf.get("atr", 0.0) or 0.0), float(rm.get("atr", 0.0) or 0.0), 1.0)
    zones = _detect_fvgs_and_obs(candles, atr)

    rng_hi = float(ltf.get("recent_high", mid) or mid)
    rng_lo = float(ltf.get("recent_low", mid) or mid)
    rng_span = max(rng_hi - rng_lo, atr * 0.5)
    rng_pct = max(0.0, min(100.0, ((mid - rng_lo) / rng_span) * 100.0))
    vwap = float(rm.get("vwap", 0.0) or 0.0) or float(ltf.get("vwap", 0.0) or 0.0)
    vwap_dist_atr = round((mid - vwap) / atr, 2) if vwap > 0 else 0.0
    dealing_range = {
        "range_low": round(rng_lo, 2),
        "range_high": round(rng_hi, 2),
        "equilibrium_50": round(0.5 * (rng_lo + rng_hi), 2),
        "ote_bull_zone": [round(rng_hi - 0.786 * rng_span, 2), round(rng_hi - 0.618 * rng_span, 2)],
        "ote_bear_zone": [round(rng_lo + 0.618 * rng_span, 2), round(rng_lo + 0.786 * rng_span, 2)],
        "range_pct": round(rng_pct, 1),
        "zone": "DISCOUNT" if rng_pct < 40.0 else ("PREMIUM" if rng_pct > 60.0 else "EQUILIBRIUM"),
        "vwap": round(vwap, 2),
        "vwap_dist_atr": vwap_dist_atr,
    }

    last_ts = float(ltf.get("last_ts", 0.0) or 0.0) or time.time()
    _, _, sess_lbl = _session_info(last_ts)
    utc_hour = datetime.fromtimestamp(last_ts, tz=timezone.utc).hour
    killzone = "NY_OVERLAP" if 12 <= utc_hour < 16 else ("LONDON_OPEN" if 7 <= utc_hour < 10 else sess_lbl)

    confluence = _score_directional_confluence(
        mid=mid,
        spread=spread,
        ltf=ltf,
        htf_15m=tf15,
        htf_1h=tf1h,
        zones=zones,
        dealing_range=dealing_range,
        bubbles=bubbles,
        rejections=rejections,
        roadmap=rm,
        bid_walls=bid_walls,
        ask_walls=ask_walls,
        v3_status=v3,
        hyper_math=hm,
    )
    candidates = _build_candidate_trade_plans(
        live_bid=live_bid,
        live_ask=live_ask,
        ltf=ltf,
        htf_1h=tf1h,
        zones=zones,
        rejections=rejections,
        roadmap=rm,
        bid_walls=bid_walls,
        ask_walls=ask_walls,
    )
    mtf_str = f"1H:{tf1h.get('trend','?')[:4]} | 15M:{tf15.get('trend','?')[:4]} | {timeframe.upper()}:{ltf.get('trend','?')[:4]}"
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "session": sess_lbl,
        "killzone": killzone,
        "spread": round(spread, 2),
        "spread_atr_ratio": round(spread / atr, 3),
        "mtf_summary": mtf_str,
        "ltf": ltf,
        "htf_15m": {k: tf15.get(k) for k in ("trend", "structure", "bos", "sweep", "rsi", "ema21", "last_swing_high", "last_swing_low") if k in tf15},
        "htf_1h": {k: tf1h.get(k) for k in ("trend", "structure", "bos", "rsi", "ema21", "last_swing_high", "last_swing_low") if k in tf1h},
        "fvgs_and_obs": zones,
        "dealing_range": dealing_range,
        "confluence": confluence,
        "candidate_plans": candidates,
    }


def validate_and_finalize_analysis(
    result: ChartAIAnalysis,
    research: Dict[str, Any],
    live_bid: float,
    live_ask: float,
) -> ChartAIAnalysis:
    """Enforce geometric validity, structural SL breathing room, and minimum R:R >= 1.5 before charting."""
    conf_meta = research.get("confluence") or {}
    result.confluence_score = int(conf_meta.get("top_score", 0) or 0)
    result.mtf_summary = str(research.get("mtf_summary", "") or "")

    mid = 0.5 * (live_bid + live_ask) if (live_bid > 0 and live_ask > 0) else max(live_bid, live_ask)
    atr = max(float((research.get("ltf") or {}).get("atr", 0.0) or 0.0), 1.0)
    spread = max(0.0, float(research.get("spread", 0.0) or 0.0))

    if result.bias not in ("BUY", "SELL"):
        result.bias = "WAIT"
        result.setup_grade = "WAIT"
        result.rr_ratio = 0.0
        result.sl_points = 0.0
        result.tp_points = 0.0
        return result

    cand = (research.get("candidate_plans") or {}).get(result.bias) or {}
    if result.entry_price <= 0:
        result.entry_price = float(cand.get("entry", mid) or mid)
    if result.sl_price <= 0:
        result.sl_price = float(cand.get("sl", 0.0) or 0.0)
    if result.tp_price <= 0:
        result.tp_price = float(cand.get("tp1", 0.0) or 0.0)

    # Reject completely hallucinated far-off entry prices
    if mid > 0 and abs(result.entry_price - mid) > max(atr * 6.5, mid * 0.025):
        result.bias = "WAIT"
        result.setup_grade = "WAIT"
        result.risk_warnings.append("Proposed entry too far from live price")
        result.summary = f"Filtered to WAIT (entry out of range). {result.summary}".strip()
        return result

    # Validate directional geometry strictly
    geom_ok = (
        (result.bias == "BUY" and result.sl_price < result.entry_price < result.tp_price)
        or (result.bias == "SELL" and result.tp_price < result.entry_price < result.sl_price)
    )
    if not geom_ok:
        result.bias = "WAIT"
        result.setup_grade = "WAIT"
        result.risk_warnings.append("Invalid SL/TP directional geometry rejected")
        result.summary = f"Filtered to WAIT (invalid SL/TP levels). {result.summary}".strip()
        return result

    risk_pts = abs(result.entry_price - result.sl_price)
    min_safe_sl = max(atr * 0.40, spread * 2.5, 0.30)
    if risk_pts < min_safe_sl and cand.get("sl"):
        cand_sl = float(cand["sl"])
        if (result.bias == "BUY" and cand_sl < result.entry_price) or (result.bias == "SELL" and cand_sl > result.entry_price):
            result.sl_price = round(cand_sl, 2)
            risk_pts = abs(result.entry_price - result.sl_price)
            result.risk_warnings.append("SL widened to structural buffer")

    reward_pts = abs(result.tp_price - result.entry_price)
    rr = reward_pts / max(risk_pts, 1e-6)
    result.sl_points = round(risk_pts, 2)
    result.tp_points = round(reward_pts, 2)
    result.rr_ratio = round(rr, 2)

    if result.tp2_price <= 0 or (
        (result.bias == "BUY" and result.tp2_price <= result.tp_price)
        or (result.bias == "SELL" and result.tp2_price >= result.tp_price)
    ):
        tp2 = result.entry_price + (2.8 * risk_pts if result.bias == "BUY" else -2.8 * risk_pts)
        result.tp2_price = round(tp2, 2)

    if rr < 1.50 or result.confidence < 0.56:
        result.risk_warnings.append(f"Rejected: R:R {rr:.2f} < 1.50 or conf {result.confidence:.0%} < 56%")
        result.bias = "WAIT"
        result.setup_grade = "WAIT"
        result.summary = f"Filtered to WAIT ({result.risk_warnings[-1]}). {result.summary}".strip()
        return result

    if not result.setup_grade or result.setup_grade == "WAIT":
        result.setup_grade = "A+" if (result.confidence >= 0.80 and rr >= 2.0) else ("A" if result.confidence >= 0.70 else "B")
    return result


def build_chart_context_payload(
    *,
    symbol: str,
    timeframe: str,
    candles: Sequence[Dict[str, Any]],
    live_bid: float,
    live_ask: float,
    bubbles: Sequence[Dict[str, Any]] = (),
    rejections: Sequence[Dict[str, Any]] = (),
    roadmap: Optional[Dict[str, Any]] = None,
    bid_walls: Sequence[Dict[str, Any]] = (),
    ask_walls: Sequence[Dict[str, Any]] = (),
    v3_status: Optional[Dict[str, Any]] = None,
    open_positions: Sequence[Dict[str, Any]] = (),
    htf_15m: Sequence[Dict[str, Any]] = (),
    htf_1h: Sequence[Dict[str, Any]] = (),
    hyper_math: Optional[Dict[str, Any]] = None,
    research: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Serialize institutional MTF microstructure dossier & OHLCV context for chart AI analysis."""
    tail = list(candles[-24:])
    compact_bars = [
        {
            "ts": int(float(c.get("timestamp", 0.0) or 0.0)),
            "o": round(float(c.get("open", 0.0) or 0.0), 2),
            "h": round(float(c.get("high", 0.0) or 0.0), 2),
            "l": round(float(c.get("low", 0.0) or 0.0), 2),
            "c": round(float(c.get("close", 0.0) or 0.0), 2),
            "v": round(float(c.get("volume", 0.0) or 0.0), 1),
        }
        for c in tail
    ]

    rm = roadmap or {}
    dossier = research or compute_institutional_market_research(
        symbol=symbol,
        timeframe=timeframe,
        candles=candles,
        live_bid=live_bid,
        live_ask=live_ask,
        htf_15m=htf_15m,
        htf_1h=htf_1h,
        bubbles=bubbles,
        rejections=rejections,
        roadmap=rm,
        bid_walls=bid_walls,
        ask_walls=ask_walls,
        v3_status=v3_status,
        hyper_math=hyper_math,
    )
    ltf_atr = float((dossier.get("ltf") or {}).get("atr", 0.0) or 0.0)
    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "live_bid": round(float(live_bid or 0.0), 2),
        "live_ask": round(float(live_ask or 0.0), 2),
        "atr": ltf_atr or round(float(rm.get("atr", 0.0) or 0.0), 2),
        "vwap": round(float((dossier.get("dealing_range") or {}).get("vwap", 0.0) or rm.get("vwap", 0.0) or 0.0), 2),
        "trend": str(rm.get("trend_direction") or (dossier.get("ltf") or {}).get("trend", "NEUTRAL")),
        "institutional_research": dossier,
        "recent_bars": compact_bars,
        "absorption_bubbles": [
            {
                "side": b.get("side"),
                "price": round(float(b.get("price", 0.0) or 0.0), 2),
                "score": round(float(b.get("score", 0.0) or 0.0), 2),
                "kyle_lambda": round(float(b.get("kyle_ratio", 1.0) or 1.0), 2),
            }
            for b in list(bubbles)[:5]
        ],
        "top_rejections": [
            {
                "side": r.get("side"),
                "extreme": round(float(r.get("extreme_price", 0.0) or 0.0), 2),
                "structural_sl": round(float(r.get("structural_sl", 0.0) or 0.0), 2),
                "score": round(float(r.get("score", 0.0) or 0.0), 2),
            }
            for r in list(rejections)[:4]
        ],
        "tabula_buy_zones": [
            {k: z.get(k) for k in ("target_price", "zone_low", "zone_high", "planned_sl", "planned_tp", "combined_confidence")}
            for z in (rm.get("buy_zones") or [])[:2]
        ],
        "tabula_sell_zones": [
            {k: z.get(k) for k in ("target_price", "zone_low", "zone_high", "planned_sl", "planned_tp", "combined_confidence")}
            for z in (rm.get("sell_zones") or [])[:2]
        ],
        "whale_bid_walls": [{"price": w.get("price"), "usd": w.get("notional")} for w in list(bid_walls)[:2]],
        "whale_ask_walls": [{"price": w.get("price"), "usd": w.get("notional")} for w in list(ask_walls)[:2]],
        "v3_flow": v3_status or {},
        "hyper_math": {k: v for k, v in (hyper_math or {}).items() if k in ("kyle_lambda_ratio", "absorption", "absorption_strength", "iceberg_refills")},
        "open_positions": list(open_positions)[:3],
    }


class MultiAIAdvisor:
    """Orchestrates pluggable external AI calls (Muse AI, Gemini, OpenAI, Claude, Ollama, Custom)."""

    def __init__(
        self,
        settings: Optional[AppSettings] = None,
        http_requester: Optional[HttpRequester] = None,
    ) -> None:
        self.settings = settings or AppSettings()
        self._http_post = http_requester or _default_http_post_json
        self.latest_by_symbol: Dict[str, ChartAIAnalysis] = {}

    @property
    def ai_cfg(self) -> AIConfig:
        return getattr(self.settings, "ai", AIConfig())

    def update_settings(self, settings: AppSettings) -> None:
        self.settings = settings

    def list_profiles(self) -> List[AIProviderProfile]:
        return [p for p in self.ai_cfg.profiles if p.enabled]

    def test_connection(self, profile: Optional[AIProviderProfile] = None) -> Dict[str, Any]:
        """Verify connectivity & auth for the selected AI profile."""
        prof = profile or self.ai_cfg.get_active_profile()
        spec = PROVIDER_SPECS.get((prof.provider_type or "custom").lower(), PROVIDER_SPECS["custom"])
        api_key = resolve_profile_api_key(prof)
        if spec.get("requires_key", True) and not api_key:
            envs = ", ".join(spec.get("env_vars", ())) or "API Key field"
            return {
                "success": False,
                "provider": prof.name,
                "model": prof.model,
                "error": f"Missing API Key for {prof.name}. Enter key in Config tab or set env ({envs}).",
            }

        t0 = time.time()
        try:
            url, headers, payload = _build_request_spec(
                prof,
                api_key,
                system_prompt="Reply strictly with JSON: {\"status\":\"OK\"}",
                user_prompt="Connection check",
                temperature=0.0,
            )
            raw = self._http_post(url, headers, payload, min(12.0, self.ai_cfg.timeout_seconds))
            text = _extract_response_text(prof.api_format, raw)
            return {
                "success": True,
                "provider": prof.name,
                "model": prof.model,
                "latency_ms": round((time.time() - t0) * 1000.0, 1),
                "reply": text[:160],
            }
        except Exception as exc:
            return {
                "success": False,
                "provider": prof.name,
                "model": prof.model,
                "latency_ms": round((time.time() - t0) * 1000.0, 1),
                "error": str(exc),
            }

    def analyze_chart(
        self,
        *,
        symbol: str,
        timeframe: str,
        candles: Sequence[Dict[str, Any]],
        live_bid: float,
        live_ask: float,
        bubbles: Sequence[Dict[str, Any]] = (),
        rejections: Sequence[Dict[str, Any]] = (),
        roadmap: Optional[Dict[str, Any]] = None,
        bid_walls: Sequence[Dict[str, Any]] = (),
        ask_walls: Sequence[Dict[str, Any]] = (),
        v3_status: Optional[Dict[str, Any]] = None,
        open_positions: Sequence[Dict[str, Any]] = (),
        htf_15m: Sequence[Dict[str, Any]] = (),
        htf_1h: Sequence[Dict[str, Any]] = (),
        hyper_math: Optional[Dict[str, Any]] = None,
        profile_name: Optional[str] = None,
    ) -> ChartAIAnalysis:
        """Analyze current Gold/Crypto chart context using MTF quant research + selected AI."""
        prof = self.ai_cfg.get_active_profile(profile_name)
        spec = PROVIDER_SPECS.get((prof.provider_type or "custom").lower(), PROVIDER_SPECS["custom"])
        api_key = resolve_profile_api_key(prof)
        if spec.get("requires_key", True) and not api_key:
            envs = ", ".join(spec.get("env_vars", ())) or "API Key"
            return ChartAIAnalysis(
                provider_name=prof.name,
                model=prof.model,
                symbol=symbol,
                timeframe=timeframe,
                bias="WAIT",
                summary=f"API key needed for {prof.name} (set in Config -> AI Engine or {envs}).",
                error=f"Missing API Key for {prof.name}",
            )

        research = compute_institutional_market_research(
            symbol=symbol,
            timeframe=timeframe,
            candles=candles,
            live_bid=live_bid,
            live_ask=live_ask,
            htf_15m=htf_15m,
            htf_1h=htf_1h,
            bubbles=bubbles,
            rejections=rejections,
            roadmap=roadmap,
            bid_walls=bid_walls,
            ask_walls=ask_walls,
            v3_status=v3_status,
            hyper_math=hyper_math,
        )
        ctx = build_chart_context_payload(
            symbol=symbol,
            timeframe=timeframe,
            candles=candles,
            live_bid=live_bid,
            live_ask=live_ask,
            bubbles=bubbles,
            rejections=rejections,
            roadmap=roadmap,
            bid_walls=bid_walls,
            ask_walls=ask_walls,
            v3_status=v3_status,
            open_positions=open_positions,
            htf_15m=htf_15m,
            htf_1h=htf_1h,
            hyper_math=hyper_math,
            research=research,
        )
        user_prompt = (
            "Perform institutional multi-timeframe audit on this live Gold/Crypto chart dossier "
            "and return strict JSON trade plan:\n"
            f"{json.dumps(ctx, separators=(',', ':'))}"
        )

        t0 = time.time()
        try:
            url, headers, payload = _build_request_spec(
                prof, api_key, _SYSTEM_PROMPT, user_prompt, temperature=self.ai_cfg.temperature
            )
            raw = self._http_post(url, headers, payload, self.ai_cfg.timeout_seconds)
            text = _extract_response_text(prof.api_format, raw)
            parsed = _parse_structured_analysis(
                text,
                provider_name=prof.name,
                model=prof.model,
                symbol=symbol,
                timeframe=timeframe,
                latency_ms=(time.time() - t0) * 1000.0,
            )
            result = validate_and_finalize_analysis(parsed, research, live_bid, live_ask)
            self.latest_by_symbol[symbol.upper()] = result
            return result
        except Exception as exc:
            logger.warning(f"AI chart analysis error ({prof.name}): {exc}")
            err_res = ChartAIAnalysis(
                provider_name=prof.name,
                model=prof.model,
                symbol=symbol,
                timeframe=timeframe,
                bias="WAIT",
                summary=f"AI request failed: {exc}",
                latency_ms=(time.time() - t0) * 1000.0,
                error=str(exc),
            )
            return err_res

    def evaluate_consensus(
        self,
        *,
        profile_names: Sequence[str],
        **analyze_kwargs: Any,
    ) -> Dict[str, Any]:
        """Run multiple plugged-in AIs on the same chart snapshot and compute weighted consensus."""
        results: List[ChartAIAnalysis] = []
        for pname in profile_names:
            res = self.analyze_chart(profile_name=pname, **analyze_kwargs)
            if not res.error:
                results.append(res)

        if not results:
            return {"consensus_bias": "WAIT", "confidence": 0.0, "votes": 0, "analyses": []}

        buy_score = sum(r.confidence for r in results if r.bias == "BUY")
        sell_score = sum(r.confidence for r in results if r.bias == "SELL")
        total = max(sum(max(r.confidence, 0.25) for r in results), 1e-6)
        if buy_score > sell_score and (buy_score / total) >= 0.55:
            bias = "BUY"
            conf = buy_score / len(results)
        elif sell_score > buy_score and (sell_score / total) >= 0.55:
            bias = "SELL"
            conf = sell_score / len(results)
        else:
            bias = "WAIT"
            conf = 0.0

        return {
            "consensus_bias": bias,
            "confidence": round(conf, 3),
            "votes": len(results),
            "analyses": [r.to_dict() for r in results],
        }

    def should_gate_trade(self, symbol: str, action: str, max_age_sec: float = 300.0) -> Tuple[bool, str]:
        """Optional execution safety gate when require_ai_alignment_for_auto_trade is enabled."""
        if not getattr(self.ai_cfg, "require_ai_alignment_for_auto_trade", False):
            return True, "AI trade gate disabled"
        latest = self.latest_by_symbol.get((symbol or "").upper())
        if latest is None or latest.error or (time.time() - latest.timestamp) > max_age_sec:
            return True, "No fresh AI opinion; allowing quantitative signal"
        min_conf = float(getattr(self.ai_cfg, "min_ai_confidence", 0.65) or 0.65)
        act = (action or "").upper()
        if latest.confidence >= min_conf and latest.bias in ("BUY", "SELL") and latest.bias != act:
            return False, f"{latest.provider_name} opposes {act} ({latest.bias} {latest.confidence:.0%})"
        return True, f"{latest.provider_name} aligned/neutral ({latest.bias} {latest.confidence:.0%})"
