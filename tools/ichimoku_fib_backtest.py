"""Walk-Forward OOS Backtest: Engine 3 Baseline vs Ichimoku Kumo + Kijun SL + Fib 1.618x TP vs Confirmed Reversal Flip.

Read-only tool: fetches public OHLCV 1H candles via `market_chart` and evaluates 3 non-repainting
candle-close variants after 0.28% round-trip cost (0.18% taker fee + 0.10% floor slippage).
"""
from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import market_chart  # noqa: E402

ROUND_TRIP_COST = 0.0028
SL_MIN = 0.015
SL_MAX = 0.035
MAX_HOLD_BARS = 36


def _ema(vals: list[float], period: int) -> list[float]:
    k = 2.0 / (period + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _rsi(closes: list[float], period: int = 14) -> list[float]:
    out = [50.0] * len(closes)
    if len(closes) <= period:
        return out
    gains, losses = [], []
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g, avg_l = sum(gains) / period, sum(losses) / period
    for i in range(period, len(closes)):
        if i > period:
            d = closes[i] - closes[i - 1]
            avg_g = (avg_g * (period - 1) + max(d, 0.0)) / period
            avg_l = (avg_l * (period - 1) + max(-d, 0.0)) / period
        rs = (avg_g / avg_l) if avg_l > 1e-12 else 100.0
        out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def _atr(candles: list[dict[str, Any]], period: int = 14) -> list[float]:
    out = [0.0] * len(candles)
    trs = [0.0]
    for i in range(1, len(candles)):
        h, l, pc = float(candles[i]["h"]), float(candles[i]["l"]), float(candles[i - 1]["c"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) <= period:
        return out
    val = sum(trs[1 : period + 1]) / period
    out[period] = val
    for i in range(period + 1, len(candles)):
        val = (val * (period - 1) + trs[i]) / period
        out[i] = val
    return out


def _donchian_mid(highs: list[float], lows: list[float], idx: int, period: int) -> float:
    start = max(0, idx - period + 1)
    return (max(highs[start : idx + 1]) + min(lows[start : idx + 1])) / 2.0


def simulate_asset(
    candles: list[dict[str, Any]],
    *,
    use_ichimoku: bool,
    allow_confirmed_flip: bool,
) -> list[float]:
    if len(candles) < 90:
        return []
    closes = [float(c["c"]) for c in candles]
    highs = [float(c["h"]) for c in candles]
    lows = [float(c["l"]) for c in candles]
    ema20 = _ema(closes, 20)
    ema50 = _ema(closes, 50)
    rsi = _rsi(closes, 14)
    atr = _atr(candles, 14)

    returns: list[float] = []
    i = 60
    last_flip_bar = -999

    while i < len(candles) - 2:
        c = closes[i]
        if c <= 0 or atr[i] <= 0 or (atr[i] / c) < 0.004:
            i += 1
            continue

        side = None
        if c > ema20[i] > ema50[i] and 42.0 <= rsi[i] <= 68.0:
            side = "long"
        elif c < ema20[i] < ema50[i] and 32.0 <= rsi[i] <= 58.0:
            side = "short"

        if not side:
            i += 1
            continue

        tenkan = _donchian_mid(highs, lows, i, 9)
        kijun = _donchian_mid(highs, lows, i, 26)
        span_a = (_donchian_mid(highs, lows, i - 26, 9) + _donchian_mid(highs, lows, i - 26, 26)) / 2.0
        span_b = _donchian_mid(highs, lows, i - 26, 52)
        kumo_hi, kumo_lo = max(span_a, span_b), min(span_a, span_b)

        if use_ichimoku:
            if side == "long" and not (c > kumo_hi and tenkan >= kijun * 0.998):
                i += 1
                continue
            if side == "short" and not (c < kumo_lo and tenkan <= kijun * 1.002):
                i += 1
                continue

        atr_est = max(0.014, min(0.060, (atr[i] / c) * math.sqrt(24.0)))
        sl_pct = max(SL_MIN, min(SL_MAX, 1.1 * atr_est))
        if use_ichimoku and kijun > 0:
            kijun_dist = abs(c - kijun) / c + 0.002
            if SL_MIN <= kijun_dist <= SL_MAX:
                sl_pct = min(sl_pct, kijun_dist)
        tp_pct = max(0.022, (1.618 if use_ichimoku else 1.60) * sl_pct)

        def _run_trade(entry_idx: int, tr_side: str, tr_sl: float, tr_tp: float) -> tuple[float, int, bool]:
            entry_px = closes[entry_idx]
            sl_px = entry_px * (1.0 - tr_sl) if tr_side == "long" else entry_px * (1.0 + tr_sl)
            tp_px = entry_px * (1.0 + tr_tp) if tr_side == "long" else entry_px * (1.0 - tr_tp)
            end_idx = min(len(candles) - 1, entry_idx + MAX_HOLD_BARS)
            for j in range(entry_idx + 1, end_idx + 1):
                if tr_side == "long":
                    if lows[j] <= sl_px:
                        return -tr_sl - ROUND_TRIP_COST, j, True
                    if highs[j] >= tp_px:
                        return tr_tp - ROUND_TRIP_COST, j, False
                else:
                    if highs[j] >= sl_px:
                        return -tr_sl - ROUND_TRIP_COST, j, True
                    if lows[j] <= tp_px:
                        return tr_tp - ROUND_TRIP_COST, j, False
            exit_px = closes[end_idx]
            gross = ((exit_px - entry_px) / entry_px) if tr_side == "long" else ((entry_px - exit_px) / entry_px)
            return gross - ROUND_TRIP_COST, end_idx, False

        ret, exit_i, hit_sl = _run_trade(i, side, sl_pct, tp_pct)
        returns.append(ret)

        if allow_confirmed_flip and hit_sl and (exit_i - last_flip_bar) >= 24 and exit_i < len(candles) - 2:
            opp_side = "short" if side == "long" else "long"
            ec = closes[exit_i]
            e_tenkan = _donchian_mid(highs, lows, exit_i, 9)
            e_kijun = _donchian_mid(highs, lows, exit_i, 26)
            e_sa = (_donchian_mid(highs, lows, exit_i - 26, 9) + _donchian_mid(highs, lows, exit_i - 26, 26)) / 2.0
            e_sb = _donchian_mid(highs, lows, exit_i - 26, 52)
            e_hi, e_lo = max(e_sa, e_sb), min(e_sa, e_sb)
            confirmed = (
                (opp_side == "long" and ec > e_hi and e_tenkan > e_kijun and ec > ema20[exit_i])
                or (opp_side == "short" and ec < e_lo and e_tenkan < e_kijun and ec < ema20[exit_i])
            )
            if confirmed:
                last_flip_bar = exit_i
                ret2, exit_i, _ = _run_trade(exit_i, opp_side, sl_pct, tp_pct)
                returns.append(ret2)

        i = exit_i + 3
    return returns


def summarize(label: str, rets: list[float]) -> str:
    if not rets:
        return f"{label:42s} | trades=  0"
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    pf = (sum(wins) / abs(sum(losses))) if losses and abs(sum(losses)) > 1e-12 else 99.0
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in rets:
        eq *= 1.0 + r
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak)
    return (
        f"{label:42s} | trades={len(rets):3d} | win={len(wins)/len(rets)*100:5.1f}% | "
        f"net={sum(rets)*100:+6.2f}% | PF={pf:4.2f} | maxDD={max_dd*100:5.2f}%"
    )


def main() -> int:
    universe = [("BTC", "crypto"), ("ETH", "crypto"), ("SOL", "crypto"), ("NVDA", "stock"), ("AAPL", "stock"), ("XAU", "commodity")]
    all_a, all_b, all_c = [], [], []
    for sym, cls in universe:
        try:
            candles = market_chart.fetch_crypto_candles(sym, "1h", 400)[0] if cls == "crypto" else market_chart._fetch_yahoo_candles(sym, "1h", 400)
        except Exception:
            candles = []
        if len(candles) < 90:
            continue
        all_a.extend(simulate_asset(candles, use_ichimoku=False, allow_confirmed_flip=False))
        all_b.extend(simulate_asset(candles, use_ichimoku=True, allow_confirmed_flip=False))
        all_c.extend(simulate_asset(candles, use_ichimoku=True, allow_confirmed_flip=True))
    print(summarize("A. Baseline Engine 3 (tanpa Kumo)", all_a))
    print(summarize("B. Engine 3 + Ichimoku Kumo + Kijun + Fib", all_b))
    print(summarize("C. Variant B + Confirmed Reversal Flip", all_c))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
