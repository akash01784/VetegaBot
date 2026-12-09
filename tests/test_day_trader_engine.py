"""
Unit tests for DayTraderAutoEngine (24/7 Gold XAUUSD & Bitcoin BTCUSD Session ORB
with Auto Exit Plan, Fast Time-Machine Odds, and Session Lock).
"""

import time
from config.settings import AppSettings
from algorithms.day_trader_engine import DayTraderAutoEngine


def test_day_trader_gold_orb_buy_and_session_lock():
    settings = AppSettings()
    engine = DayTraderAutoEngine(settings)

    now = time.time()
    # Build 12 uptrend-biased candles, with last bar breaking cleanly above OR high
    candles = []
    base = 3740.0
    for i in range(11):
        candles.append({
            "timestamp": now - (12 - i) * 900,
            "open": base + i * 0.4,
            "high": base + i * 0.4 + 1.0,
            "low": base + i * 0.4 - 0.5,
            "close": base + i * 0.4 + 0.6,
        })
    # Breakout bar well above opening range
    candles.append({
        "timestamp": now,
        "open": 3745.0,
        "high": 3752.0,
        "low": 3744.8,
        "close": 3751.0,
    })

    sig = engine.evaluate_candles("PAXGUSDT", "XAUUSD", candles, atr=2.0, write_plan=False)
    assert sig is not None
    assert sig.signal_type == "BUY"
    assert sig.mt5_symbol == "XAUUSD"
    assert sig.model == "DAY_TRADER_AUTO_ORB"
    assert sig.wall_price < sig.price  # SL below entry
    assert sig.target_reach_price > sig.price  # TP above entry
    # Gold max SL cap ($5.50)
    assert (sig.price - sig.wall_price) <= 5.51

    # Same session must not trigger a duplicate ORB entry
    sig2 = engine.evaluate_candles("PAXGUSDT", "XAUUSD", candles, atr=2.0, write_plan=False)
    assert sig2 is None


def test_day_trader_bitcoin_orb_sell():
    settings = AppSettings()
    engine = DayTraderAutoEngine(settings)

    now = time.time()
    candles = []
    base = 65000.0
    for i in range(11):
        candles.append({
            "timestamp": now - (12 - i) * 900,
            "open": base - i * 20.0,
            "high": base - i * 20.0 + 30.0,
            "low": base - i * 20.0 - 40.0,
            "close": base - i * 20.0 - 25.0,
        })
    # Breakdown bar below opening range
    candles.append({
        "timestamp": now,
        "open": 64750.0,
        "high": 64760.0,
        "low": 64550.0,
        "close": 64580.0,
    })

    sig = engine.evaluate_candles("BTCUSDT", "BTCUSD", candles, atr=120.0, write_plan=False)
    assert sig is not None
    assert sig.signal_type == "SELL"
    assert sig.mt5_symbol == "BTCUSD"
    assert sig.wall_price > sig.price  # SL above entry
    assert sig.target_reach_price < sig.price  # TP below entry


def test_multisource_fallback_recovers_when_mt5_and_bybit_blocked():
    import json
    from algorithms.day_trader_data import MultiSourceCandleProvider

    now_s = int(time.time())
    cb_rows = [
        [now_s - (40 - i) * 900, 2650.0 + i, 2653.0 + i, 2650.5 + i, 2652.0 + i, 12.5]
        for i in range(25)
    ]

    def fake_http(url: str, timeout: float):
        if "bybit.com" in url:
            return 403, "Blocked"
        if "coinbase.com" in url:
            # Coinbase returns newest first
            return 200, json.dumps(list(reversed(cb_rows)))
        return 404, "Not Found"

    provider = MultiSourceCandleProvider(bridge=None, http_get=fake_http, cache_ttl_seconds=0.0)
    res = provider.fetch_candles("XAUUSD", timeframe="15m", count=25)
    assert res.ok
    assert res.source == "COINBASE"
    assert len(res.candles) == 25
    assert any("BYBIT(PAXGUSDT): HTTP 403" in a for a in res.attempts)


def test_multisource_fallback_to_yahoo_and_proxy_etf_for_odds():
    import json
    from algorithms.day_trader_data import MultiSourceCandleProvider

    now_s = int(time.time())
    ts_list = [now_s - (25 - i) * 900 for i in range(20)]
    payload = {
        "chart": {
            "result": [{
                "timestamp": ts_list,
                "indicators": {
                    "quote": [{
                        "open": [240.0 + i * 0.2 for i in range(20)],
                        "high": [240.8 + i * 0.2 for i in range(20)],
                        "low": [239.7 + i * 0.2 for i in range(20)],
                        "close": [240.5 + i * 0.2 for i in range(20)],
                        "volume": [10000 for _ in range(20)],
                    }]
                },
            }]
        }
    }

    def fake_http(url: str, timeout: float):
        if "finance.yahoo.com" in url and "/GLD?" in url:
            return 200, json.dumps(payload)
        return 451, "Blocked"

    provider = MultiSourceCandleProvider(bridge=None, http_get=fake_http, cache_ttl_seconds=0.0)
    direct = provider.fetch_candles("XAUUSD", timeframe="15m", count=20, allow_proxy_etf=False)
    assert not direct.ok

    proxy = provider.fetch_candles("XAUUSD", timeframe="15m", count=20, allow_proxy_etf=True)
    assert proxy.ok
    assert proxy.source == "YAHOO_PROXY:GLD"
    assert proxy.is_proxy_scale is True


def test_11_separated_skills_pipeline_and_csv_log(tmp_path):
    from algorithms.day_trader_data import CandleFetchResult, MultiSourceCandleProvider
    from algorithms.day_trader_skills import DayTraderSkillSuite

    now = time.time()
    candles = []
    base = 3740.0
    for i in range(20):
        candles.append({
            "timestamp": now - (21 - i) * 900,
            "open": base + i * 0.4,
            "high": base + i * 0.4 + 1.0,
            "low": base + i * 0.4 - 0.5,
            "close": base + i * 0.4 + 0.6,
            "volume": 100.0,
        })
    candles.append({
        "timestamp": now,
        "open": 3749.0,
        "high": 3756.0,
        "low": 3748.8,
        "close": 3755.5,
        "volume": 250.0,
    })

    provider = MultiSourceCandleProvider(bridge=None, http_get=lambda u, t: (404, ""))
    suite = DayTraderSkillSuite(provider=provider, trader_dir=tmp_path)
    cres = CandleFetchResult(symbol="XAUUSD", mt5_symbol="XAUUSD", timeframe="15m", candles=candles, source="COINBASE")

    report = suite.evaluate_pipeline("XAUUSD", candles_res=cres, write_files=True, run_news_check=False)
    assert len(report["skills"]) == 11
    assert report["skills"]["entry"]["status"] == "TRIGGERED"
    assert report["skills"]["exit"]["status"] == "PASS"
    assert report["skills"]["risk"]["status"] in ("PASS", "BLOCK")
    assert (tmp_path / "entry.json").exists()
    assert (tmp_path / "plan.json").exists()
    assert (tmp_path / "day_trader_11skills_log.csv").exists()


def test_core_engine_isolates_day_trader_btc_from_gold_main_strategy():
    from core_engine import CoreTradingEngine

    settings = AppSettings()
    settings.apply_preset("gold")  # Main Strategy is XAUUSD
    settings.mt5.simulation_mode = True
    engine = CoreTradingEngine(settings=settings)
    engine.is_running = True

    # Simulate Main Strategy Gold MT5 trend being DOWN
    engine._mt5_trend_dir = "DOWN"

    # Build realistic UPTREND BTCUSD candles (steady consolidation then clean ORB breakout)
    now = time.time()
    btc_candles = []
    base = 64000.0
    for i in range(19):
        step = i * 15.0
        btc_candles.append({
            "timestamp": now - (20 - i) * 900,
            "open": base + step,
            "high": base + step + 90.0,
            "low": base + step - 70.0,
            "close": base + step + 10.0,
            "volume": 50.0,
        })
    btc_candles.append({
        "timestamp": now,
        "open": base + 275.0,
        "high": base + 420.0,
        "low": base + 270.0,
        "close": base + 390.0,
        "volume": 120.0,
    })
    btc_sig = engine.day_trader.evaluate_candles("BTCUSDT", "BTCUSD", btc_candles, atr=180.0, write_plan=False)
    assert btc_sig is not None
    assert btc_sig.signal_type == "BUY"

    # Main Strategy's Gold DOWNTREND must NOT block isolated 11-Skill BTCUSD BUY!
    ok = engine._on_day_trader_signal(btc_sig, symbol_candles=btc_candles)
    assert ok is True

    # Conversely, if BTCUSD's own candles are in a DOWNTREND, a BUY is properly blocked
    down_candles = [
        {
            "timestamp": now - (20 - i) * 900,
            "open": 65000.0 - i * 40.0,
            "high": 65000.0 - i * 40.0 + 30.0,
            "low": 65000.0 - i * 40.0 - 60.0,
            "close": 65000.0 - i * 40.0 - 45.0,
            "volume": 50.0,
        }
        for i in range(20)
    ]
    assert engine._on_day_trader_signal(btc_sig, symbol_candles=down_candles) is False


def test_coinbase_keeps_newest_candles_and_all_venues_fallback():
    import json
    from algorithms.day_trader_data import MultiSourceCandleProvider

    now_s = int(time.time())
    # Simulate 100 Coinbase bars returned newest-first; newest close is 3800.0
    cb_newest_first = [
        [now_s - i * 900, 3790.0 - i, 3802.0 - i, 3795.0 - i, 3800.0 - i, 10.0]
        for i in range(100)
    ]

    def fake_cb(url: str, timeout: float):
        if "coinbase.com" in url:
            return 200, json.dumps(cb_newest_first)
        return 403, "Blocked"

    p_cb = MultiSourceCandleProvider(bridge=None, http_get=fake_cb, cache_ttl_seconds=0.0)
    res_cb = p_cb.fetch_candles("XAUUSD", timeframe="15m", count=20)
    assert res_cb.ok
    assert res_cb.source == "COINBASE"
    assert len(res_cb.candles) == 20
    # Must contain the NEWEST bar (close=3800.0), NOT stale old bars (~3701.0)!
    assert res_cb.candles[-1]["close"] == 3800.0
    assert res_cb.candles[0]["timestamp"] < res_cb.candles[-1]["timestamp"]

    # Test Binance & Stooq fallbacks + News RSS parsing
    stooq_csv = "Date,Open,High,Low,Close,Volume\n" + "\n".join(
        f"2026-11-{day:02d},2600,2615,2595,2610,1000" for day in range(1, 21)
    )
    rss_xml = (
        '<?xml version="1.0"?><rss><channel>'
        '<item><title>Fed signals interest rate pause ahead of CPI</title><pubDate>Fri</pubDate></item>'
        '</channel></rss>'
    )

    def fake_stooq_rss(url: str, timeout: float):
        if "stooq.com" in url:
            return 200, stooq_csv
        if "feeds.finance.yahoo.com" in url:
            return 200, rss_xml
        return 503, "Unavailable"

    p_stooq = MultiSourceCandleProvider(bridge=None, http_get=fake_stooq_rss, cache_ttl_seconds=0.0)
    res_st = p_stooq.fetch_candles("XAUUSD", timeframe="15m", count=15)
    assert res_st.ok
    assert res_st.source == "STOOQ:xauusd"
    news = p_stooq.fetch_news_headlines("XAUUSD")
    assert len(news) == 1
    assert "CPI" in news[0]["title"]


def test_every_11_skill_runs_independently_plus_sell_and_cross_symbol_isolation(tmp_path):
    from algorithms.day_trader_data import CandleFetchResult, MultiSourceCandleProvider
    from algorithms.day_trader_skills import DayTraderSkillSuite

    now = time.time()
    # Build Gold BUY setup + BTC SELL setup
    gold_bars = [
        {"timestamp": now - (25 - i) * 900, "open": 3700.0 + i * 0.2, "high": 3702.0 + i * 0.2, "low": 3699.0 + i * 0.2, "close": 3701.0 + i * 0.2, "volume": 100.0}
        for i in range(24)
    ] + [{"timestamp": now, "open": 3705.0, "high": 3712.0, "low": 3704.8, "close": 3711.0, "volume": 240.0}]

    btc_sell_bars = [
        {"timestamp": now - (25 - i) * 900, "open": 65000.0 - i * 15.0, "high": 65030.0 - i * 15.0, "low": 64970.0 - i * 15.0, "close": 64985.0 - i * 15.0, "volume": 50.0}
        for i in range(24)
    ] + [{"timestamp": now, "open": 64620.0, "high": 64630.0, "low": 64400.0, "close": 64420.0, "volume": 190.0}]

    rss_xml = '<?xml version="1.0"?><rss><channel><item><title>FOMC rate decision today</title></item></channel></rss>'
    provider = MultiSourceCandleProvider(
        bridge=None,
        http_get=lambda u, t: (200, rss_xml) if "feeds.finance.yahoo.com" in u else (404, ""),
    )
    suite = DayTraderSkillSuite(provider=provider, trader_dir=tmp_path)

    # 1) Test BTC SELL end-to-end across all 11 skills (FOMC news triggers News Guard BLOCK!)
    btc_res = CandleFetchResult(symbol="BTCUSD", mt5_symbol="BTCUSD", timeframe="15m", candles=btc_sell_bars, source="BYBIT")
    sell_report = suite.evaluate_pipeline("BTCUSD", candles_res=btc_res, write_files=True, run_news_check=True)
    assert len(sell_report["skills"]) == 11
    assert sell_report["skills"]["news"]["status"] == "CAUTION"
    assert sell_report["skills"]["risk"]["status"] == "BLOCK"
    assert any("News Guard (#2)" in r for r in sell_report["skills"]["risk"]["data"]["reasons"])
    assert sell_report["approved_plan"] is None
    assert sell_report["skills"]["entry"]["data"]["side"] == "sell"
    assert sell_report["skills"]["exit"]["data"]["stop"] > sell_report["skills"]["exit"]["data"]["entry"]
    assert sell_report["skills"]["exit"]["data"]["target"] < sell_report["skills"]["exit"]["data"]["entry"]

    # 1b) Test all active skill gates (#1 Scanner, #10 Macro/Vol, #11 Smart Flow) inside RiskCheckSkill
    from algorithms.day_trader_skills import SkillResult
    base_order = {"symbol": "XAUUSD", "side": "buy", "entry": 3710.0, "stop": 3705.0, "target": 3722.5, "rr": 2.5}
    base_tm = {"symbol": "XAUUSD", "monte_carlo": {"p_target": 0.65, "p_green": 0.70, "decided": 50, "expected_r": 0.50}}

    # Clean alignment -> PASS
    clean_risk = suite.risk.run(
        "XAUUSD",
        order_data=base_order,
        timemachine_data=base_tm,
        news_result=SkillResult(2, "news", "2. News", "PASS", "Clear"),
        scanner_result=SkillResult(1, "scanner", "1. Scanner", "PASS", "Bull", data={"hits": [{"symbol": "XAUUSD", "setups": ["bullish_momentum"], "rsi": 58.0}]}),
        analyst_result=SkillResult(10, "analyst", "10. Macro", "PASS", "Normal", data={"bias": "BULLISH", "regime": "NORMAL_VOL"}),
        flow_result=SkillResult(11, "pelosi", "11. Flow", "PASS", "Neutral", data={"flow_bias": "NEUTRAL"}),
        write_files=False,
    )
    assert clean_risk.status == "PASS"

    # Conflicting #1 Scanner, #10 CHOP + BEARISH, #11 BEAR_SWEEP -> BLOCK with all 3 reasons
    blocked_risk = suite.risk.run(
        "XAUUSD",
        order_data=base_order,
        timemachine_data=base_tm,
        news_result=SkillResult(2, "news", "2. News", "PASS", "Clear"),
        scanner_result=SkillResult(1, "scanner", "1. Scanner", "PASS", "Bear", data={"hits": [{"symbol": "XAUUSD", "setups": ["bearish_momentum"], "rsi": 42.0}]}),
        analyst_result=SkillResult(10, "analyst", "10. Macro", "CAUTION", "Chop", data={"bias": "BEARISH", "regime": "CHOP_LOW_VOL"}),
        flow_result=SkillResult(11, "pelosi", "11. Flow", "PASS", "Sweep", data={"flow_bias": "BEAR_SWEEP"}),
        write_files=False,
    )
    assert blocked_risk.status == "BLOCK"
    joined = " | ".join(blocked_risk.data["reasons"])
    assert "Scanner (#1)" in joined
    assert "Macro Volatility (#10)" in joined
    assert "Macro Trend (#10)" in joined
    assert "Smart Flow (#11)" in joined

    # 2) Cross-symbol guard: trader/*.json currently holds BTCUSD -> querying XAUUSD ExitPlanner must WAIT (not use BTC prices!)
    xau_exit = suite.run_single("exit", "XAUUSD", fallback_candles=gold_bars)
    assert xau_exit.status == "WAITING"

    # 3) Run all 11 skills individually via run_single for XAUUSD in order
    for key in ("scanner", "news", "entry", "exit", "timemachine", "budget", "risk", "broker", "alerts", "analyst", "pelosi"):
        res = suite.run_single(key, "XAUUSD", fallback_candles=gold_bars, replays=200)
        assert res.skill_id >= 1
        assert res.status != "NO_DATA", f"Skill {key} unexpectedly returned NO_DATA: {res.summary}"

    # 4) Verify RiskCheckSkill properly BLOCKs invalid geometry / low win odds
    bad_risk = suite.risk.run(
        "XAUUSD",
        order_data={"symbol": "XAUUSD", "side": "buy", "entry": 3710.0, "stop": 3720.0, "target": 3730.0, "rr": 2.0},
        timemachine_data={"symbol": "XAUUSD", "monte_carlo": {"p_target": 0.25}},
        write_files=False,
    )
    assert bad_risk.status == "BLOCK"


def test_core_engine_auto_day_trader_dispatches_and_gui_tab_loads():
    import asyncio
    from core_engine import CoreTradingEngine
    from gui.tabs.day_trader_tab import DayTraderTab

    settings = AppSettings()
    settings.apply_preset("gold")
    settings.mt5.simulation_mode = True
    engine = CoreTradingEngine(settings=settings)

    now = time.time()
    gold_bars = [
        {"timestamp": now - (25 - i) * 900, "open": 3700.0 + i * 0.2, "high": 3702.0 + i * 0.2, "low": 3699.0 + i * 0.2, "close": 3701.0 + i * 0.2, "volume": 100.0}
        for i in range(24)
    ] + [{"timestamp": now, "open": 3705.0, "high": 3712.0, "low": 3704.8, "close": 3711.0, "volume": 240.0}]

    # Force provider to return deterministic Gold bars offline
    engine.day_trader.provider.http_get = None
    engine.day_trader.provider._http_get = lambda u, t: (404, "")
    engine.day_trader.provider._try_mt5 = lambda *a, **k: []

    async def _run():
        await engine.execution.start()
        engine.loop = asyncio.get_running_loop()
        engine.is_running = True
        engine._evaluate_auto_day_trader(fallback_candles=gold_bars, fallback_atr=2.0)
        await asyncio.sleep(0.25)
        await engine.execution.stop()

    asyncio.run(_run())
    assert "XAUUSD" in engine.day_trader.latest_skill_reports
    assert len(engine.day_trader.latest_skill_reports["XAUUSD"]["skills"]) == 11
    # Verify DayTraderTab class and methods exist & import cleanly
    assert hasattr(DayTraderTab, "update_skill_report")
    assert hasattr(DayTraderTab, "_on_run_all_skills")
