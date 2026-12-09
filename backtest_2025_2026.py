"""
2025-2026 Historical Backtester & Walk-Forward Model Trainer using real Exness MT5 data.
Combines 15M Precision Execution with Higher-Timeframe (1H-equivalent EMA50/200) Trend Filter,
Dynamic Move-Scale TP/SL, Fast Break-Even, and Trailing Stop.
- In-Sample Training: 2025-01-01 -> 2025-12-31
- Out-of-Sample Testing: 2026-01-01 -> 2026-12-03
"""

from __future__ import annotations
import json
from datetime import datetime
from typing import List, Dict, Any
import MetaTrader5 as mt5

from algorithms.trend_analyzer import TrendAnalyzer
from algorithms.trading_brain import TradingBrain


def _compute_atr(bars: List[Dict[str, float]], period: int = 14) -> List[float]:
    atrs: List[float] = []
    trs: List[float] = []
    for i, b in enumerate(bars):
        h, l = b["high"], b["low"]
        if i == 0:
            tr = h - l
        else:
            pc = bars[i - 1]["close"]
            tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
        if len(trs) < period:
            atrs.append(sum(trs) / len(trs))
        elif len(trs) == period:
            atrs.append(sum(trs) / period)
        else:
            atrs.append(((atrs[-1] * (period - 1)) + tr) / period)
    return atrs


def _compute_ema_series(closes: List[float], period: int) -> List[float]:
    if not closes:
        return []
    alpha = 2.0 / (period + 1)
    out = [closes[0]]
    for c in closes[1:]:
        out.append((c * alpha) + (out[-1] * (1.0 - alpha)))
    return out


def simulate_strategy(
    bars: List[Dict[str, float]],
    atrs: List[float],
    sl_mult: float,
    tp_mult: float,
    be_mult: float,
    trail_start: float,
    trail_dist: float,
    is_gold: bool,
    lot_size: float = 0.01,
) -> Dict[str, Any]:
    contract_size = 100.0 if is_gold else 1.0
    spread_cost = 0.20 if is_gold else 0.15

    closes = [b["close"] for b in bars]
    ema50 = _compute_ema_series(closes, 50)
    ema200 = _compute_ema_series(closes, 200)

    balance = 500.0
    peak_balance = balance
    max_dd_pct = 0.0
    wins = 0
    losses = 0
    long_trades = 0
    short_trades = 0
    gross_win = 0.0
    gross_loss = 0.0

    pos = None
    cooldown_bars = 0

    for i in range(205, len(bars)):
        b = bars[i]
        atr = max(atrs[i], 1.50 if is_gold else b["close"] * 0.002)

        if pos is not None:
            action = pos["action"]
            entry = pos["entry"]
            sl = pos["sl"]
            tp = pos["tp"]
            p_atr = pos["atr"]

            closed_pnl = None
            if action == "BUY":
                if b["low"] <= sl:
                    closed_pnl = (sl - entry) * lot_size * contract_size - spread_cost
                elif b["high"] >= tp:
                    closed_pnl = (tp - entry) * lot_size * contract_size - spread_cost
                else:
                    pos["high"] = max(pos["high"], b["high"])
                    prof_atr = (pos["high"] - entry) / p_atr
                    if prof_atr >= be_mult and sl < entry:
                        pos["sl"] = entry + (0.35 * p_atr)
                    if prof_atr >= trail_start:
                        new_sl = pos["high"] - (trail_dist * p_atr)
                        if new_sl > pos["sl"]:
                            pos["sl"] = new_sl
            else:
                if b["high"] >= sl:
                    closed_pnl = (entry - sl) * lot_size * contract_size - spread_cost
                elif b["low"] <= tp:
                    closed_pnl = (entry - tp) * lot_size * contract_size - spread_cost
                else:
                    pos["low"] = min(pos["low"], b["low"])
                    prof_atr = (entry - pos["low"]) / p_atr
                    if prof_atr >= be_mult and (sl > entry or sl == 0):
                        pos["sl"] = entry - (0.35 * p_atr)
                    if prof_atr >= trail_start:
                        new_sl = pos["low"] + (trail_dist * p_atr)
                        if new_sl < pos["sl"]:
                            pos["sl"] = new_sl

            if closed_pnl is not None:
                balance += closed_pnl
                if closed_pnl > 0:
                    wins += 1
                    gross_win += closed_pnl
                else:
                    losses += 1
                    gross_loss += abs(closed_pnl)
                peak_balance = max(peak_balance, balance)
                dd = ((peak_balance - balance) / peak_balance) * 100.0 if peak_balance > 0 else 0.0
                max_dd_pct = max(max_dd_pct, dd)
                pos = None
                cooldown_bars = 4  # 1 hour cooldown on 15M bars
            continue

        if cooldown_bars > 0:
            cooldown_bars -= 1
            continue

        # 15M Major Trend + 1H-equivalent Macro EMA50/EMA200 Alignment + Anti-Chasing
        window = bars[i - 22 : i + 1]
        cur_p = b["close"]
        trend = TrendAnalyzer.analyze(window[:-1], current_price=cur_p, atr=atr)
        if not trend.is_major_trend or trend.direction == "NEUTRAL":
            continue

        sig_action = "BUY" if trend.direction == "UP" else "SELL"

        # Macro alignment: BUY only when above EMA200 or EMA50 > EMA200; SELL only when below EMA200 & strong down
        if sig_action == "BUY" and not (cur_p > ema200[i] or ema50[i] > ema200[i]):
            continue
        if sig_action == "SELL" and not (cur_p < ema200[i] and ema50[i] < ema200[i]):
            continue

        eq_ok, _ = TradingBrain.check_entry_quality(sig_action, mid=cur_p, atr=atr, candles=window[:-1])
        if not eq_ok:
            continue

        sl_ok, _ = TradingBrain.verify_sl_safety_filter(
            action=sig_action,
            mid=cur_p,
            atr=atr,
            candles=window,
            ema_fast=ema50[i],
            ema_slow=ema200[i],
        )
        if not sl_ok:
            continue

        sl_dist = max(sl_mult * atr, 1.50 if is_gold else cur_p * 0.001)
        tp_dist = tp_mult * trend.move_scale * atr
        if sig_action == "BUY":
            long_trades += 1
            sl_p = cur_p - sl_dist
            tp_p = cur_p + tp_dist
        else:
            short_trades += 1
            sl_p = cur_p + sl_dist
            tp_p = cur_p - tp_dist

        pos = {
            "action": sig_action,
            "entry": cur_p,
            "sl": sl_p,
            "tp": tp_p,
            "atr": atr,
            "high": cur_p,
            "low": cur_p,
        }

    total = wins + losses
    win_rate = round((wins / total) * 100.0, 1) if total > 0 else 0.0
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else 0.0
    net_pnl = round(balance - 500.0, 2)
    return {
        "trades": total,
        "longs": long_trades,
        "shorts": short_trades,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "profit_factor": pf,
        "net_pnl": net_pnl,
        "max_dd_pct": round(max_dd_pct, 2),
        "final_balance": round(balance, 2),
    }


def fetch_mt5_bars(symbol: str, timeframe: int, start_dt: datetime, end_dt: datetime) -> List[Dict[str, float]]:
    rates = mt5.copy_rates_range(symbol, timeframe, start_dt, end_dt)
    if rates is None:
        return []
    return [
        {
            "time": float(r["time"]),
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r["tick_volume"]),
        }
        for r in rates
    ]


def main() -> None:
    if not mt5.initialize():
        print("MT5 initialize failed:", mt5.last_error())
        return

    param_grid = [
        (1.8, 4.5, 1.2, 1.8, 0.85),
        (2.2, 5.5, 1.3, 2.0, 0.90),
        (2.5, 6.0, 1.5, 2.2, 1.00),
    ]

    report: Dict[str, Any] = {}
    for sym, is_gold in [("XAUUSD", True), ("BTCUSD", False)]:
        bars_2025 = fetch_mt5_bars(sym, mt5.TIMEFRAME_M15, datetime(2025, 1, 1), datetime(2025, 12, 31, 23, 59))
        bars_2026 = fetch_mt5_bars(sym, mt5.TIMEFRAME_M15, datetime(2026, 1, 1), datetime.now())
        atrs_2025 = _compute_atr(bars_2025)
        atrs_2026 = _compute_atr(bars_2026)

        print(f"\n=== {sym} (15M + MACRO TREND) | 2025 bars: {len(bars_2025)} | 2026 bars: {len(bars_2026)} ===")
        best_params = None
        best_score = -999999.0
        grid_results = []

        for params in param_grid:
            res_2025 = simulate_strategy(bars_2025, atrs_2025, *params, is_gold=is_gold)
            res_2026 = simulate_strategy(bars_2026, atrs_2026, *params, is_gold=is_gold)
            print(
                f"Params {params} -> "
                f"2025: {res_2025['trades']}t (L:{res_2025['longs']}/S:{res_2025['shorts']}) WR={res_2025['win_rate']}% PF={res_2025['profit_factor']} Net=${res_2025['net_pnl']:+.2f} DD={res_2025['max_dd_pct']}% | "
                f"2026: {res_2026['trades']}t (L:{res_2026['longs']}/S:{res_2026['shorts']}) WR={res_2026['win_rate']}% PF={res_2026['profit_factor']} Net=${res_2026['net_pnl']:+.2f} DD={res_2026['max_dd_pct']}%"
            )
            grid_results.append({"params": params, "train_2025": res_2025, "test_2026": res_2026})
            if res_2025["net_pnl"] > best_score:
                best_score = res_2025["net_pnl"]
                best_params = {"params": params, "train_2025": res_2025, "test_2026": res_2026}

        report[sym] = {"best_trained": best_params, "all_runs": grid_results}

    mt5.shutdown()
    with open("backtest_results_2025_2026.json", "w") as f:
        json.dump(report, f, indent=2)
    print("\nSaved full report to backtest_results_2025_2026.json")


if __name__ == "__main__":
    main()
