"""
Unit & UI tests for Muse AI (muse.ai / api.meta.ai) and Pluggable Multi-AI Chart Copilot.
"""

from __future__ import annotations

import json
import tkinter as tk
import pytest

from algorithms.ai_advisor import MultiAIAdvisor, _resolve_endpoint
from config.settings import AIProviderProfile, AppSettings
from core_engine import CoreTradingEngine
from gui.tabs.chart_tab import ChartTab
from gui.tabs.config_tab import ConfigTab


def _sample_bars(base_ts: float = 1796540000.0, count: int = 24, base_p: float = 3775.0):
    return [
        {
            "timestamp": base_ts + i * 60.0,
            "open": base_p + (i % 4) * 0.4,
            "high": base_p + 2.5 + (i % 4) * 0.4,
            "low": base_p - 1.8 + (i % 4) * 0.4,
            "close": base_p + 0.9 + (i % 4) * 0.4,
            "volume": 140.0,
        }
        for i in range(count)
    ]


def test_settings_default_muse_and_pluggable_profiles():
    settings = AppSettings()
    names = [p.name for p in settings.ai.profiles]
    assert "Muse AI (muse.ai)" in names
    assert "Google Gemini" in names
    assert "OpenAI (ChatGPT)" in names
    assert "Anthropic Claude" in names
    assert "Local Ollama" in names

    muse = settings.ai.get_active_profile()
    assert muse.provider_type == "muse"
    assert muse.base_url == "https://api.meta.ai/v1"
    assert muse.model == "muse-spark-1.3"

    # Adding a custom AI provider profile must register and select cleanly
    custom = AIProviderProfile(
        name="DeepSeek Quant",
        provider_type="custom",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-reasoner",
        api_key="test-key",
        api_format="openai_chat",
    )
    settings.ai.upsert_profile(custom)
    loaded = settings.ai.get_active_profile("DeepSeek Quant")
    assert loaded.base_url == "https://api.deepseek.com/v1"
    assert loaded.model == "deepseek-reasoner"

    # Backwards compatibility: loading legacy settings JSON without 'ai' block populates defaults
    legacy_json = AppSettings().model_dump()
    legacy_json.pop("ai", None)
    parsed = AppSettings.model_validate(legacy_json)
    assert parsed.ai.get_active_profile().provider_type == "muse"


def test_muse_ai_and_multi_provider_dialects_offline():
    calls = []

    def _fake_http(url, headers, payload, timeout):
        calls.append((url, headers, payload))
        if url.endswith("/messages"):
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({
                            "bias": "SELL",
                            "confidence": 0.78,
                            "entry_price": 3784.0,
                            "sl_price": 3791.0,
                            "tp_price": 3770.0,
                            "summary": "Bearish rejection below 3789.",
                            "key_reasons": ["Ask wall", "Kyle stall"],
                        }),
                    }
                ]
            }
        if ":generateContent" in url:
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": "```json\n{\"bias\":\"BUY\",\"confidence\":81,\"entry_price\":3774.0,\"sl_price\":3766.0,\"tp_price\":3790.0,\"summary\":\"Gemini bullish confluence.\"}\n```"
                                }
                            ]
                        }
                    }
                ]
            }
        if url.endswith("/responses"):
            return {
                "output_text": json.dumps({
                    "bias": "BUY",
                    "confidence": 0.85,
                    "entry_price": 3775.0,
                    "sl_price": 3767.0,
                    "tp_price": 3792.0,
                    "summary": "Muse Responses bullish absorption.",
                })
            }
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({
                            "bias": "BUY",
                            "confidence": 0.84,
                            "entry_price": 3776.5,
                            "sl_price": 3768.0,
                            "tp_price": 3795.0,
                            "invalidation": "Break below 3768",
                            "summary": "Muse Spark: Strong Gold absorption defending 3774 support.",
                            "key_reasons": ["Bullish absorption", "TimeTabula buy zone"],
                        })
                    }
                }
            ]
        }

    settings = AppSettings()
    settings.apply_preset("gold")
    settings.ai.get_active_profile("Muse AI (muse.ai)").api_key = "muse-test-secret"
    settings.ai.get_active_profile("Anthropic Claude").api_key = "claude-test-secret"
    settings.ai.upsert_profile(AIProviderProfile(
        name="Gemini Native",
        provider_type="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        model="gemini-2.5-flash",
        api_key="gem-secret",
        api_format="gemini_native",
    ))
    settings.ai.upsert_profile(AIProviderProfile(
        name="Muse Responses",
        provider_type="muse",
        base_url="https://api.meta.ai/v1",
        model="muse-spark-1.3",
        api_key="muse-test-secret",
        api_format="openai_responses",
    ))

    advisor = MultiAIAdvisor(settings=settings, http_requester=_fake_http)
    bars = _sample_bars()

    # 1. Muse AI (muse.ai -> https://api.meta.ai/v1/chat/completions)
    res_muse = advisor.analyze_chart(
        symbol="XAUUSD",
        timeframe="5m",
        candles=bars,
        live_bid=3777.0,
        live_ask=3777.05,
        bubbles=[{"side": "BUY", "price": 3774.5, "score": 9.2, "kyle_ratio": 0.34}],
        rejections=[{"side": "BUY", "extreme_price": 3773.8, "structural_sl": 3768.0, "score": 0.84}],
        roadmap={"vwap": 3775.2, "trend_direction": "UP", "buy_zones": [{"target_price": 3774.5, "planned_sl": 3768.0, "planned_tp": 3792.0}]},
    )
    assert res_muse.provider_name == "Muse AI (muse.ai)"
    assert res_muse.bias == "BUY"
    assert res_muse.confidence == pytest.approx(0.84, abs=1e-4)
    assert res_muse.entry_price == 3776.5
    assert calls[-1][0] == "https://api.meta.ai/v1/chat/completions"
    assert calls[-1][1]["Authorization"] == "Bearer muse-test-secret"
    assert calls[-1][2]["model"] == "muse-spark-1.3"

    # 2. Meta Responses, Claude, Gemini Native, and keyless Local Ollama
    assert advisor.analyze_chart(symbol="XAUUSD", timeframe="5m", candles=bars, live_bid=3777.0, live_ask=3777.1, profile_name="Muse Responses").bias == "BUY"
    assert calls[-1][0] == "https://api.meta.ai/v1/responses"

    res_claude = advisor.analyze_chart(symbol="XAUUSD", timeframe="5m", candles=bars, live_bid=3777.0, live_ask=3777.1, profile_name="Anthropic Claude")
    assert res_claude.bias == "SELL"
    assert calls[-1][0] == "https://api.anthropic.com/v1/messages"
    assert calls[-1][1]["x-api-key"] == "claude-test-secret"

    res_gem = advisor.analyze_chart(symbol="XAUUSD", timeframe="5m", candles=bars, live_bid=3777.0, live_ask=3777.1, profile_name="Gemini Native")
    assert res_gem.bias == "BUY" and res_gem.confidence == pytest.approx(0.81, abs=1e-4)
    assert calls[-1][1]["x-goog-api-key"] == "gem-secret"

    res_ollama = advisor.analyze_chart(symbol="XAUUSD", timeframe="5m", candles=bars, live_bid=3777.0, live_ask=3777.1, profile_name="Local Ollama")
    assert res_ollama.error is None and res_ollama.bias == "BUY"

    # 3. Multi-AI consensus & gating
    cons = advisor.evaluate_consensus(
        profile_names=["Muse AI (muse.ai)", "Gemini Native", "Anthropic Claude"],
        symbol="XAUUSD", timeframe="5m", candles=bars, live_bid=3777.0, live_ask=3777.1,
    )
    assert cons["consensus_bias"] == "BUY" and cons["votes"] == 3

    settings.ai.require_ai_alignment_for_auto_trade = True
    advisor.latest_by_symbol["XAUUSD"] = res_muse
    ok_buy, _ = advisor.should_gate_trade("XAUUSD", "BUY")
    ok_sell, why_sell = advisor.should_gate_trade("XAUUSD", "SELL")
    assert ok_buy is True
    assert ok_sell is False and "opposes SELL" in why_sell
    assert _resolve_endpoint("https://api.meta.ai/v1/chat/completions/", "openai_chat", "muse-spark-1.3") == "https://api.meta.ai/v1/chat/completions"


def test_chart_and_config_tab_muse_ai_ui_integration(monkeypatch):
    monkeypatch.setattr(ChartTab, "fetch_exness_candles", lambda self: None)
    monkeypatch.setattr(ChartTab, "_poll_exness_live", lambda self: None)
    monkeypatch.setattr(ChartTab, "_maybe_scan_tabula_roadmap", lambda self, force=False: None)
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")

    try:
        settings = AppSettings()
        settings.apply_preset("gold")
        engine = CoreTradingEngine(settings=settings)
        assert hasattr(engine, "ai_advisor")

        saved = []
        cfg = ConfigTab(root, settings=settings, on_save=lambda s: saved.append(s))
        chart = ChartTab(root, settings=settings, engine=engine)

        # Register a new custom AI in ConfigTab without file write side-effect during test
        monkeypatch.setattr(AppSettings, "save_to_file", lambda self, filepath=None: None)
        cfg.entry_ai_name.delete(0, tk.END)
        cfg.entry_ai_name.insert(0, "My Gold Custom AI")
        cfg.entry_ai_url.delete(0, tk.END)
        cfg.entry_ai_url.insert(0, "https://custom.ai.local/v1")
        cfg.entry_ai_model.delete(0, tk.END)
        cfg.entry_ai_model.insert(0, "gold-v1")
        cfg.entry_ai_key.delete(0, tk.END)
        cfg.entry_ai_key.insert(0, "k123")
        cfg._on_save_ai_profile()

        chart.refresh_ai_profiles(settings)
        assert "My Gold Custom AI" in [p.name for p in settings.ai.profiles]
        assert chart.combo_ai_provider.get() == "My Gold Custom AI"

        # Apply structured Muse AI Gold recommendation onto canvas and verify AI labels draw cleanly
        chart.candles = _sample_bars(base_p=3775.0)
        chart.live_bid = 3777.0
        chart.live_ask = 3777.2
        chart._apply_ai_analysis("GOLD", {
            "provider_name": "Muse AI (muse.ai)",
            "model": "muse-spark-1.3",
            "bias": "BUY",
            "confidence": 0.86,
            "entry_price": 3776.2,
            "sl_price": 3774.2,
            "tp_price": 3778.4,
            "summary": "Bullish Gold setup",
            "timestamp": 12345.0,
        })
        texts = [chart.canvas.itemcget(i, "text") for i in chart.canvas.find_all() if chart.canvas.type(i) == "text"]
        assert any("Muse AI (muse.ai): BUY 86%" in t for t in texts)
        assert any("AI SL" in t for t in texts)
        assert any("AI TP" in t for t in texts)

        # Off-viewport TP still stays visible as an edge indicator without squashing candles
        chart._apply_ai_analysis("GOLD", {
            "provider_name": "Muse AI (muse.ai)",
            "model": "muse-spark-1.3",
            "bias": "BUY",
            "confidence": 0.88,
            "entry_price": 3776.2,
            "sl_price": 3774.2,
            "tp_price": 3795.0,
            "summary": "Extended Gold target",
            "timestamp": 12346.0,
        })
        texts2 = [chart.canvas.itemcget(i, "text") for i in chart.canvas.find_all() if chart.canvas.type(i) == "text"]
        assert any("AI TP $3,795.00" in t for t in texts2)

        # In-chart Key button exists and auto-opens dialog if selected AI lacks an API key
        assert hasattr(chart, "btn_ai_key")
        opened_dlg = []
        monkeypatch.setattr(chart, "_open_ai_key_dialog", lambda: opened_dlg.append(True))
        settings.ai.get_active_profile("Muse AI (muse.ai)").api_key = ""
        settings.ai.active_profile = "Muse AI (muse.ai)"
        chart.trigger_ai_analysis("Muse AI (muse.ai)")
        assert opened_dlg == [True]

        # Light TradingView Green TP (#061E18) & Red SL (#1F0B12) Position Boxes render for SELL and hide on WAIT
        chart._apply_ai_analysis("GOLD", {
            "provider_name": "Google Gemini",
            "model": "gemini-3.5-flash-lite",
            "bias": "SELL",
            "setup_grade": "A+",
            "setup_type": "BSL Sweep + FVG",
            "confidence": 0.85,
            "entry_price": 3777.0,
            "sl_price": 3779.0,
            "tp_price": 3773.0,
            "rr_ratio": 2.0,
            "summary": "Institutional short after liquidity sweep",
            "timestamp": 12347.0,
        })
        rects = [chart.canvas.itemcget(i, "fill") for i in chart.canvas.find_all() if chart.canvas.type(i) == "rectangle"]
        assert "#061E18" in rects  # Subtle Green TP Box
        assert "#1F0B12" in rects  # Subtle Red SL Box

        # Pending AI flush loop applies delayed worker results cleanly
        assert chart.btn_refresh.cget("text") == "⟳ Refresh"
        chart._is_analyzing_ai = False
        chart._pending_ai_result = ("GOLD", {
            "provider_name": "Google Gemini",
            "model": "gemini-3.5-flash-lite",
            "bias": "BUY",
            "confidence": 0.80,
            "entry_price": 3775.5,
            "sl_price": 3773.5,
            "tp_price": 3779.5,
            "rr_ratio": 2.0,
            "summary": "Delayed flush applied",
            "timestamp": 12347.5,
        })
        chart._poll_pending_ai()
        assert chart._ai_by_asset["GOLD"]["bias"] == "BUY"

        chart._apply_ai_analysis("GOLD", {
            "provider_name": "Google Gemini",
            "model": "gemini-3.5-flash-lite",
            "bias": "WAIT",
            "confidence": 0.42,
            "mtf_summary": "1H:BULL | 15M:BEAR | 5M:NEUT",
            "summary": "Conflicting MTF — waiting",
            "timestamp": 12348.0,
        })
        rects_wait = [chart.canvas.itemcget(i, "fill") for i in chart.canvas.find_all() if chart.canvas.type(i) == "rectangle"]
        assert "#061E18" not in rects_wait and "#1F0B12" not in rects_wait
        texts_wait = [chart.canvas.itemcget(i, "text") for i in chart.canvas.find_all() if chart.canvas.type(i) == "text"]
        assert any("WAIT (42%)" in t for t in texts_wait)
    finally:
        root.destroy()


def test_app_header_has_restart_button(monkeypatch):
    from gui.app import SecretTradingApp

    monkeypatch.setattr(ChartTab, "fetch_exness_candles", lambda self: None)
    monkeypatch.setattr(ChartTab, "_poll_exness_live", lambda self: None)
    monkeypatch.setattr(ChartTab, "_maybe_scan_tabula_roadmap", lambda self, force=False: None)
    monkeypatch.setattr(SecretTradingApp, "_maximize_on_launch", lambda self: None)
    try:
        app = SecretTradingApp()
    except tk.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    try:
        app.withdraw()
        assert hasattr(app, "btn_restart_bot")
        assert "Restart" in app.btn_restart_bot.cget("text")
        launched = []
        closed = []
        monkeypatch.setattr("gui.app.subprocess.Popen", lambda cmd, cwd=None: launched.append((cmd, cwd)))
        monkeypatch.setattr(app, "after", lambda _ms, fn: closed.append(fn))
        app._on_restart_bot()
        assert launched and closed == [app._on_close]
    finally:
        app.destroy()


def test_institutional_research_mtf_and_post_validation_guard():
    from algorithms.ai_advisor import (
        ChartAIAnalysis,
        compute_institutional_market_research,
        validate_and_finalize_analysis,
    )

    base_ts = 1796540000.0
    # Construct bullish impulse leaving a Bullish FVG + recent SSL sweep
    candles = []
    px = 3750.0
    for i in range(28):
        if i == 22:
            # Sweep low spike then strong recovery
            candles.append({"timestamp": base_ts + i * 300, "open": 3762.0, "high": 3765.0, "low": 3754.0, "close": 3764.2, "volume": 240.0})
            px = 3764.2
        elif i == 24:
            # Displacement impulse creating Bullish FVG between bar 22 high (3765.0) and bar 24 low (3767.0)
            candles.append({"timestamp": base_ts + i * 300, "open": 3765.0, "high": 3772.0, "low": 3767.0, "close": 3771.5, "volume": 320.0})
            px = 3771.5
        else:
            o = px
            h = o + 2.2
            l = o - 1.1
            c = o + 0.65
            candles.append({"timestamp": base_ts + i * 300, "open": o, "high": h, "low": l, "close": c, "volume": 150.0})
            px = c

    htf_up = _sample_bars(base_ts=base_ts, count=24, base_p=3740.0)
    for k, b in enumerate(htf_up):
        b["close"] = b["open"] + 1.4 + k * 0.6
        b["high"] = b["close"] + 1.0
        b["low"] = b["open"] - 0.8

    research = compute_institutional_market_research(
        symbol="XAUUSD",
        timeframe="5m",
        candles=candles,
        live_bid=px - 0.1,
        live_ask=px + 0.1,
        htf_15m=htf_up,
        htf_1h=htf_up,
        bubbles=[{"side": "BUY", "price": 3764.5, "score": 9.1, "kyle_ratio": 0.42}],
        rejections=[{"side": "BUY", "extreme_price": 3754.0, "structural_sl": 3752.0, "score": 0.88}],
    )
    assert research["fvgs_and_obs"]["bull_fvgs"]
    assert research["htf_1h"]["trend"] == "BULLISH"
    assert research["candidate_plans"]["BUY"]["sl"] < research["candidate_plans"]["BUY"]["entry"] < research["candidate_plans"]["BUY"]["tp1"]

    # Bad R:R (< 1.5) or inverted SL/TP must automatically downgrade to WAIT
    bad_rr = ChartAIAnalysis(
        provider_name="Google Gemini", model="gemini-3.5-flash-lite", symbol="XAUUSD", timeframe="5m",
        bias="BUY", confidence=0.82, entry_price=px, sl_price=px - 10.0, tp_price=px + 8.0,
    )
    checked_rr = validate_and_finalize_analysis(bad_rr, research, px - 0.1, px + 0.1)
    assert checked_rr.bias == "WAIT"

    bad_geom = ChartAIAnalysis(
        provider_name="Google Gemini", model="gemini-3.5-flash-lite", symbol="XAUUSD", timeframe="5m",
        bias="BUY", confidence=0.88, entry_price=px, sl_price=px + 5.0, tp_price=px + 12.0,
    )
    checked_geom = validate_and_finalize_analysis(bad_geom, research, px - 0.1, px + 0.1)
    assert checked_geom.bias == "WAIT"

    good = ChartAIAnalysis(
        provider_name="Google Gemini", model="gemini-3.5-flash-lite", symbol="XAUUSD", timeframe="5m",
        bias="BUY", confidence=0.84, entry_price=px, sl_price=px - 5.0, tp_price=px + 11.0,
    )
    checked_good = validate_and_finalize_analysis(good, research, px - 0.1, px + 0.1)
    assert checked_good.bias == "BUY"
    assert checked_good.rr_ratio == pytest.approx(2.2, abs=0.05)
    assert checked_good.setup_grade == "A+"
    assert checked_good.tp2_price > checked_good.tp_price
