#!/usr/bin/env python3
"""
BTC Delta Exchange multi-timeframe scanner.

Flow (top-down, jaisa setup manga gaya tha):
  1D bias -> 4H trend -> 1H structure -> 30m setup -> 5m entry confirmation

Data: Delta Exchange India public API (BTCUSD perpetual, wahi chart jo
TradingView par DELTA:BTCUSD.P dikhta hai). Koi API key nahi chahiye
sirf scan ke liye. Telegram bhejne ke liye bot token + chat id
environment / GitHub Secrets se aata hai, code me kabhi nahi.

Strategies / confluence jo har timeframe par check hoti hain:
  1. EMA trend (20/50/200 alignment + price position)
  2. Market structure (HH/HL vs LH/LL swing sequence)
  3. RSI 14 momentum (+ overbought/oversold warning)
  4. MACD 12/26/9 histogram direction
  5. ADX 14 trend strength (ranging market me score damp hota hai)
  6. Supertrend (ATR 10, factor 3)
  7. Bollinger Bands 20/2 position + squeeze detection
  8. VWAP (intraday TF par day VWAP, HTF par rolling VWAP)
  9. Volume trend + spike, OBV slope
 10. Volume Delta / CVD approximation (candle close-location based)
 11. Support / Resistance swing levels
 12. Fibonacci retracement (last major swing)
 13. Daily pivot points (classic)
 14. 5m candlestick confirmation (engulfing, pin bar / rejection)
 15. BOS (break of structure) + liquidity sweep & reclaim on 5m/30m
 16. Funding rate crowding + open-interest change (ticker se)
 17. ATR based stop-loss, R-multiple targets, minimum RR filter

Signal tabhi "CONFIRMED" banta hai jab:
  - Weighted HTF bias ek side strong ho, AUR
  - 5m par entry trigger (BOS / engulfing / pin / sweep-reclaim) mile, AUR
  - Location sahi ho (resistance ke bilkul neeche long chase nahi), AUR
  - TP1 tak kam se kam 1.5R space ho.
Warna output "NO TRADE / WAIT" hota hai exact trigger levels ke saath.
Forced trade kabhi nahi bheja jata.

Ye educational analysis hai, guaranteed profit wala signal nahi.
Har trade me SL zaroor lagao, ek trade par capital ka 1% se zyada risk mat lo.
"""

import argparse
import hashlib
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
BASE = "https://api.india.delta.exchange/v2"
SYMBOL = os.environ.get("SYMBOL", "BTCUSD")

TIMEFRAMES = [
    # (label, delta resolution, seconds, history days, weight)
    ("1D", "1d", 86400, 400, 0.30),
    ("4H", "4h", 14400, 120, 0.25),
    ("1H", "1h", 3600, 60, 0.20),
    ("30m", "30m", 1800, 30, 0.15),
    ("5m", "5m", 300, 7, 0.10),
]

MIN_BIAS_FOR_TRADE = 35      # weighted score isse kam = neutral, no trade
MIN_RR_TP1 = 1.5             # TP1 tak itna space na ho to trade reject


# ---------------------------------------------------------------- data ----
def http_json(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "btc-delta-scanner/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def fetch_candles(resolution, days):
    now = int(time.time())
    url = (f"{BASE}/history/candles?resolution={resolution}&symbol={SYMBOL}"
           f"&start={now - days * 86400}&end={now}")
    data = http_json(url)
    rows = data.get("result") or []
    candles = [{
        "time": int(r["time"]), "open": float(r["open"]), "high": float(r["high"]),
        "low": float(r["low"]), "close": float(r["close"]),
        "volume": float(r.get("volume") or 0),
    } for r in rows]
    candles.sort(key=lambda c: c["time"])          # API newest-first deta hai
    return candles, now


def fetch_ticker():
    try:
        return (http_json(f"{BASE}/tickers/{SYMBOL}").get("result") or {})
    except Exception:
        return {}


def closed_candles(candles, seconds, now):
    """Forming candle hata do - confirmation sirf closed candle par."""
    return [c for c in candles if c["time"] + seconds <= now] or candles[:-1]


# ------------------------------------------------------------ indicators ----
def ema(values, period):
    if len(values) < period:
        return [None] * len(values)
    k = 2 / (period + 1)
    out = [None] * (period - 1)
    val = sum(values[:period]) / period
    out.append(val)
    for v in values[period:]:
        val = v * k + val * (1 - k)
        out.append(val)
    return out


def sma(values, period):
    out = []
    for i in range(len(values)):
        if i + 1 < period:
            out.append(None)
        else:
            out.append(sum(values[i + 1 - period:i + 1]) / period)
    return out


def rsi(closes, period=14):
    if len(closes) <= period:
        return [None] * len(closes)
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    out = [None] * period
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    out.append(100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l))
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        out.append(100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l))
    return out


def macd_hist(closes):
    fast, slow = ema(closes, 12), ema(closes, 26)
    line = [(f - s) if (f is not None and s is not None) else None
            for f, s in zip(fast, slow)]
    valid = [v for v in line if v is not None]
    sig = ema(valid, 9)
    hist, j = [], 0
    for v in line:
        if v is None:
            hist.append(None)
        else:
            hist.append(v - sig[j] if sig[j] is not None else None)
            j += 1
    return hist


def true_ranges(candles):
    out = [candles[0]["high"] - candles[0]["low"]]
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        out.append(max(c["high"] - c["low"],
                       abs(c["high"] - p["close"]), abs(c["low"] - p["close"])))
    return out


def atr(candles, period=14):
    trs = true_ranges(candles)
    if len(trs) < period:
        return [None] * len(trs)
    out = [None] * (period - 1)
    val = sum(trs[:period]) / period
    out.append(val)
    for tr in trs[period:]:
        val = (val * (period - 1) + tr) / period
        out.append(val)
    return out


def adx(candles, period=14):
    if len(candles) < period * 2:
        return None
    trs = true_ranges(candles)
    plus_dm, minus_dm = [0.0], [0.0]
    for i in range(1, len(candles)):
        up = candles[i]["high"] - candles[i - 1]["high"]
        down = candles[i - 1]["low"] - candles[i]["low"]
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)

    def wilder(vals):
        out = [None] * (period - 1)
        val = sum(vals[:period])
        out.append(val)
        for v in vals[period:]:
            val = val - val / period + v
            out.append(val)
        return out

    str_, sp, sm = wilder(trs), wilder(plus_dm), wilder(minus_dm)
    dx = []
    for i in range(len(candles)):
        if str_[i] in (None, 0):
            dx.append(None)
            continue
        pdi, mdi = 100 * sp[i] / str_[i], 100 * sm[i] / str_[i]
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) else 0.0)
    valid = [v for v in dx if v is not None]
    if len(valid) < period:
        return None
    val = sum(valid[:period]) / period
    for v in valid[period:]:
        val = (val * (period - 1) + v) / period
    return val


def supertrend_dir(candles, period=10, factor=3.0):
    a = atr(candles, period)
    direction = 1
    final_upper = final_lower = None
    for i, c in enumerate(candles):
        if a[i] is None:
            continue
        mid = (c["high"] + c["low"]) / 2
        upper, lower = mid + factor * a[i], mid - factor * a[i]
        if final_upper is not None:
            upper = upper if (upper < final_upper or candles[i - 1]["close"] > final_upper) else final_upper
            lower = lower if (lower > final_lower or candles[i - 1]["close"] < final_lower) else final_lower
        if c["close"] > (final_upper if final_upper is not None else upper):
            direction = 1
        elif c["close"] < (final_lower if final_lower is not None else lower):
            direction = -1
        final_upper, final_lower = upper, lower
    return direction


def swings(candles, left=3, right=3):
    highs, lows = [], []
    for i in range(left, len(candles) - right):
        window = candles[i - left:i + right + 1]
        if candles[i]["high"] == max(c["high"] for c in window):
            highs.append((i, candles[i]["high"]))
        if candles[i]["low"] == min(c["low"] for c in window):
            lows.append((i, candles[i]["low"]))
    return highs, lows


def structure_label(candles):
    highs, lows = swings(candles)
    if len(highs) < 2 or len(lows) < 2:
        return "unclear", 0, highs, lows
    hh = highs[-1][1] > highs[-2][1]
    hl = lows[-1][1] > lows[-2][1]
    lh = highs[-1][1] < highs[-2][1]
    ll = lows[-1][1] < lows[-2][1]
    if hh and hl:
        return "HH/HL (uptrend)", 15, highs, lows
    if lh and ll:
        return "LH/LL (downtrend)", -15, highs, lows
    if hh and ll:
        return "expanding range", 0, highs, lows
    if lh and hl:
        return "contracting range", 0, highs, lows
    return "mixed", 7 if (hh or hl) else -7, highs, lows


def day_vwap(candles):
    """Aaj (UTC) ki candles se VWAP; intraday TF ke liye."""
    if not candles:
        return None
    day_start = candles[-1]["time"] - (candles[-1]["time"] % 86400)
    todays = [c for c in candles if c["time"] >= day_start]
    if len(todays) < 3:
        todays = candles[-48:]
    pv = sum(((c["high"] + c["low"] + c["close"]) / 3) * c["volume"] for c in todays)
    vol = sum(c["volume"] for c in todays)
    return pv / vol if vol else None


def rolling_vwap(candles, period=20):
    window = candles[-period:]
    pv = sum(((c["high"] + c["low"] + c["close"]) / 3) * c["volume"] for c in window)
    vol = sum(c["volume"] for c in window)
    return pv / vol if vol else None


def obv_slope(candles, lookback=20):
    obv, vals = 0.0, []
    for i, c in enumerate(candles):
        if i:
            obv += c["volume"] if c["close"] > candles[i - 1]["close"] else (
                -c["volume"] if c["close"] < candles[i - 1]["close"] else 0)
        vals.append(obv)
    if len(vals) <= lookback:
        return 0
    return 1 if vals[-1] > vals[-1 - lookback] else (-1 if vals[-1] < vals[-1 - lookback] else 0)


def cvd_slope(candles, lookback=20):
    """Volume-delta approximation: close candle ke kis hisse me band hua."""
    deltas = []
    for c in candles:
        rng = c["high"] - c["low"]
        ratio = ((c["close"] - c["low"]) / rng) if rng > 0 else 0.5
        deltas.append(c["volume"] * (2 * ratio - 1))
    recent = sum(deltas[-lookback:])
    return 1 if recent > 0 else (-1 if recent < 0 else 0), recent


def bollinger(closes, period=20, mult=2.0):
    if len(closes) < period:
        return None, None, None, None
    window = closes[-period:]
    mid = sum(window) / period
    sd = math.sqrt(sum((v - mid) ** 2 for v in window) / period)
    upper, lower = mid + mult * sd, mid - mult * sd
    bandwidth = (upper - lower) / mid if mid else 0
    # squeeze: bandwidth pichhle 100 candles ke bottom quartile me hai?
    widths = []
    for i in range(period, len(closes)):
        w = closes[i - period:i]
        m = sum(w) / period
        s = math.sqrt(sum((v - m) ** 2 for v in w) / period)
        widths.append(4 * s / m if m else 0)
    squeeze = False
    if len(widths) >= 40:
        ranked = sorted(widths[-100:])
        squeeze = bandwidth <= ranked[len(ranked) // 4]
    return upper, mid, lower, squeeze


def candle_pattern(candles):
    """Last closed candle ka pattern (5m confirmation ke liye)."""
    if len(candles) < 2:
        return None
    c, p = candles[-1], candles[-2]
    body = abs(c["close"] - c["open"])
    rng = c["high"] - c["low"] or 1e-9
    upper_wick = c["high"] - max(c["open"], c["close"])
    lower_wick = min(c["open"], c["close"]) - c["low"]
    if c["close"] > c["open"] and p["close"] < p["open"] and \
            c["close"] >= p["open"] and c["open"] <= p["close"]:
        return "bullish_engulfing"
    if c["close"] < c["open"] and p["close"] > p["open"] and \
            c["close"] <= p["open"] and c["open"] >= p["close"]:
        return "bearish_engulfing"
    if lower_wick > 2 * body and lower_wick / rng > 0.55:
        return "bullish_pin (lower rejection)"
    if upper_wick > 2 * body and upper_wick / rng > 0.55:
        return "bearish_pin (upper rejection)"
    return None


# -------------------------------------------------------------- analysis ----
def analyze_tf(label, candles, seconds):
    closes = [c["close"] for c in candles]
    price = closes[-1]
    e20, e50, e200 = ema(closes, 20)[-1], ema(closes, 50)[-1], ema(closes, 200)[-1]
    r = rsi(closes)[-1]
    hist = macd_hist(closes)
    h_now = next((v for v in reversed(hist) if v is not None), None)
    h_prev = next((v for v in reversed(hist[:-1]) if v is not None), None)
    a14 = atr(candles)[-1]
    adx_val = adx(candles)
    st = supertrend_dir(candles)
    struct, struct_score, swing_highs, swing_lows = structure_label(candles)
    vwap = day_vwap(candles) if seconds <= 3600 else rolling_vwap(candles)
    bb_up, bb_mid, bb_low, squeeze = bollinger(closes)
    vol_sma = sma([c["volume"] for c in candles], 20)[-1]
    vol_ratio = candles[-1]["volume"] / vol_sma if vol_sma else 1.0
    obv_dir = obv_slope(candles)
    cvd_dir, _ = cvd_slope(candles)

    score, reasons = 0.0, []
    if e200:
        s = 15 if price > e200 else -15
        score += s
        reasons.append(f"price EMA200 ke {'upar' if s > 0 else 'neeche'}")
    if e20 and e50:
        s = 15 if e20 > e50 else -15
        score += s
        reasons.append(f"EMA20 {'>' if s > 0 else '<'} EMA50")
    if e20:
        score += 10 if price > e20 else -10
    score += struct_score
    reasons.append(f"structure {struct}")
    if r is not None:
        if r > 55:
            score += 10
        elif r > 50:
            score += 5
        elif r < 45:
            score -= 10
        elif r < 50:
            score -= 5
        reasons.append(f"RSI {r:.0f}")
    if h_now is not None and h_prev is not None:
        if h_now > 0:
            score += 10 if h_now > h_prev else 4
        else:
            score -= 10 if h_now < h_prev else 4
        reasons.append(f"MACD hist {'positive' if h_now > 0 else 'negative'}"
                       f"{' badh raha' if h_now > h_prev else ' ghat raha'}")
    score += 10 if st > 0 else -10
    reasons.append(f"Supertrend {'bullish' if st > 0 else 'bearish'}")
    if vwap:
        score += 5 if price > vwap else -5
        reasons.append(f"VWAP ke {'upar' if price > vwap else 'neeche'}")
    score += 5 * obv_dir + 5 * cvd_dir
    if obv_dir:
        reasons.append(f"OBV {'up' if obv_dir > 0 else 'down'}")
    if cvd_dir:
        reasons.append(f"volume-delta {'buyers' if cvd_dir > 0 else 'sellers'}")

    ranging = adx_val is not None and adx_val < 18
    if ranging:
        score *= 0.7
        reasons.append(f"ADX {adx_val:.0f} (range, trend weak)")
    elif adx_val is not None:
        reasons.append(f"ADX {adx_val:.0f}{' (strong trend)' if adx_val > 25 else ''}")
    if squeeze:
        reasons.append("Bollinger squeeze (bada move taiyaar ho sakta hai)")
    if vol_ratio > 1.8:
        reasons.append(f"volume spike {vol_ratio:.1f}x")

    return {
        "label": label, "price": price, "score": max(-100, min(100, score)),
        "ema20": e20, "ema50": e50, "ema200": e200, "rsi": r, "atr": a14,
        "adx": adx_val, "supertrend": st, "structure": struct, "vwap": vwap,
        "bb_upper": bb_up, "bb_mid": bb_mid, "bb_lower": bb_low, "squeeze": squeeze,
        "vol_ratio": vol_ratio, "reasons": reasons,
        "swing_highs": [v for _, v in swing_highs[-6:]],
        "swing_lows": [v for _, v in swing_lows[-6:]],
        "candles": candles, "seconds": seconds,
    }


def _cluster(levels, tol_pct=0.004):
    """Paas-paas ke levels ko ek zone banao: (low, high, touches)."""
    zones = []
    for v in sorted(levels):
        if zones and v <= zones[-1][1] * (1 + tol_pct):
            lo, hi, n = zones[-1]
            zones[-1] = (lo, v, n + 1)
        else:
            zones.append((v, v, 1))
    return zones


def sr_levels(analyses, price, extra_levels=()):
    """Sab TF ke swing levels + day high/low mila kar S/R zones.

    Return: support zones (nearest pehle), resistance zones (nearest pehle),
    har zone (low, high, touches)."""
    highs, lows = list(extra_levels), list(extra_levels)
    for a in analyses.values():
        highs += a["swing_highs"]
        lows += a["swing_lows"]
    resistance = [z for z in _cluster(
        [v for v in highs if price * 1.0005 < v < price * 1.12])]
    support = [z for z in _cluster(
        [v for v in lows if price * 0.88 < v < price * 0.9995])]
    return support[::-1][:4], resistance[:4]


def fib_levels(analysis):
    highs, lows = analysis["swing_highs"], analysis["swing_lows"]
    if not highs or not lows:
        return {}
    hi, lo = max(highs), min(lows)
    return {f"{r:.3f}": hi - (hi - lo) * r for r in (0.382, 0.5, 0.618)}


def daily_pivots(day_candles):
    if len(day_candles) < 2:
        return {}
    prev = day_candles[-2]
    p = (prev["high"] + prev["low"] + prev["close"]) / 3
    return {"P": p, "R1": 2 * p - prev["low"], "R2": p + (prev["high"] - prev["low"]),
            "S1": 2 * p - prev["high"], "S2": p - (prev["high"] - prev["low"])}


def entry_trigger(analyses, direction):
    """5m confirmation: BOS / engulfing / pin / liquidity sweep-reclaim."""
    m5 = analyses["5m"].get("closed") or analyses["5m"]["candles"]
    last = m5[-1]
    highs, lows = swings(m5)
    pattern = candle_pattern(m5)
    triggers = []
    if direction == "LONG":
        if highs and last["close"] > highs[-1][1] and last["close"] > last["open"]:
            triggers.append(f"5m BOS upar (swing high {highs[-1][1]:,.0f} break + close)")
        if pattern in ("bullish_engulfing", "bullish_pin (lower rejection)"):
            triggers.append(f"5m {pattern}")
        if lows and last["low"] < lows[-1][1] and last["close"] > lows[-1][1]:
            triggers.append("5m liquidity sweep + reclaim (neeche ka stop hunt fail)")
    else:
        if lows and last["close"] < lows[-1][1] and last["close"] < last["open"]:
            triggers.append(f"5m BOS neeche (swing low {lows[-1][1]:,.0f} break + close)")
        if pattern in ("bearish_engulfing", "bearish_pin (upper rejection)"):
            triggers.append(f"5m {pattern}")
        if highs and last["high"] > highs[-1][1] and last["close"] < highs[-1][1]:
            triggers.append("5m liquidity sweep + reject (upar ka stop hunt fail)")
    return triggers


def plan_from_entry_sl(direction, entry, sl, atr30, wall=None, entry_zone=None):
    risk = abs(entry - sl)
    sign = 1 if direction == "LONG" else -1
    room_r = abs(wall - entry) / risk if wall else 99
    return {"direction": direction, "entry": entry, "entry_zone": entry_zone,
            "sl": sl, "risk": risk,
            "tp1": entry + sign * 1.5 * risk, "tp2": entry + sign * 2.5 * risk,
            "tp3": entry + sign * 4 * risk, "wall": wall, "room_r": room_r,
            "atr30": atr30, "sl_too_wide": risk > 2.2 * atr30}


def build_plan(direction, price, analyses, support, resistance):
    """Abhi ke price par entry ka plan: structure + ATR based SL, R-multiple TP."""
    atr30 = analyses["30m"]["atr"] or price * 0.004
    m30 = analyses["30m"]["candles"]
    m5 = analyses["5m"]["candles"]
    if direction == "LONG":
        swing_low = min([c["low"] for c in m5[-12:]] + [c["low"] for c in m30[-6:]])
        sl = swing_low - 0.2 * atr30
        if price - sl < 0.5 * atr30:      # SL noise ke andar hai, thoda door karo
            sl = price - 0.7 * atr30
        wall = resistance[0][0] if resistance else None
    else:
        swing_high = max([c["high"] for c in m5[-12:]] + [c["high"] for c in m30[-6:]])
        sl = swing_high + 0.2 * atr30
        if sl - price < 0.5 * atr30:
            sl = price + 0.7 * atr30
        wall = support[0][1] if support else None
    return plan_from_entry_sl(direction, price, sl, atr30, wall)


def conditional_plan(direction, price, analyses, support, resistance):
    """WAIT wali haalat ka plan, asli level par anchored.

    LONG bias: support zone par pullback buy (zone ke beech entry,
    SL zone ke neeche). SHORT bias: resistance zone par rally sell.
    Neutral breakout/breakdown plans scan() alag se banata hai."""
    atr30 = analyses["30m"]["atr"] or price * 0.004
    if direction == "LONG" and support:
        lo, hi, _ = support[0]
        if hi - lo < price * 0.0015:   # zone ek point par sikuda hai, chauda karo
            hi = min(price * 0.999, lo + price * 0.0035)
        entry = (lo + hi) / 2
        sl = lo - 0.25 * atr30
        if entry - sl < 0.4 * atr30:
            sl = lo - 0.4 * atr30
        wall = resistance[0][0] if resistance else None
        return plan_from_entry_sl(direction, entry, sl, atr30, wall,
                                  entry_zone=(lo, hi))
    if direction == "SHORT" and resistance:
        lo, hi, _ = resistance[0]
        if hi - lo < price * 0.0015:
            lo = max(price * 1.001, hi - price * 0.0035)
        entry = (lo + hi) / 2
        sl = hi + 0.25 * atr30
        if sl - entry < 0.4 * atr30:
            sl = hi + 0.4 * atr30
        wall = support[0][1] if support else None
        return plan_from_entry_sl(direction, entry, sl, atr30, wall,
                                  entry_zone=(lo, hi))
    return build_plan(direction, price, analyses, support, resistance)


def scan():
    analyses, weights = {}, {}
    for label, resolution, seconds, days, weight in TIMEFRAMES:
        candles, now = fetch_candles(resolution, days)
        # Bias live (forming) candle ke saath, jaise TradingView chart dikhta
        # hai; lekin 5m entry confirmation sirf closed candle par hoti hai.
        analyses[label] = analyze_tf(label, candles, seconds)
        analyses[label]["closed"] = closed_candles(candles, seconds, now)
        weights[label] = weight
    ticker = fetch_ticker()
    price = float(ticker.get("close") or analyses["5m"]["price"])
    weighted = sum(analyses[k]["score"] * weights[k] for k in weights)
    day = analyses["1D"]["candles"]
    extra = [float(ticker[k]) for k in ("high", "low") if ticker.get(k)]
    if len(day) >= 2:
        extra += [day[-2]["high"], day[-2]["low"]]
    support, resistance = sr_levels(analyses, price, extra)
    pivots = daily_pivots(analyses["1D"]["candles"])
    fibs = fib_levels(analyses["4H"])

    direction = None
    if weighted >= MIN_BIAS_FOR_TRADE:
        direction = "LONG"
    elif weighted <= -MIN_BIAS_FOR_TRADE:
        direction = "SHORT"
    # Lean: confirm threshold se neeche, lekin ek side jhukaav hai.
    # Conditional plan lean wali side ka primary hoga, dusri side sirf
    # invalidation/breakdown par.
    lean = direction or ("LONG" if weighted >= 15 else
                         "SHORT" if weighted <= -15 else None)

    result = {
        "symbol": SYMBOL, "price": price, "weighted_score": round(weighted, 1),
        "direction": direction, "lean": lean,
        "support": support, "resistance": resistance,
        "pivots": {k: round(v, 1) for k, v in pivots.items()},
        "fib_4h": {k: round(v, 1) for k, v in fibs.items()},
        "funding_rate": ticker.get("funding_rate"),
        "oi_change_6h_usd": ticker.get("oi_change_usd_6h"),
        "change_24h_pct": ticker.get("ltp_change_24h"),
        "high_24h": ticker.get("high"), "low_24h": ticker.get("low"),
        "timeframes": {k: {"score": round(v["score"], 1), "rsi": round(v["rsi"], 1) if v["rsi"] else None,
                           "structure": v["structure"], "reasons": v["reasons"],
                           "ema20": v["ema20"], "ema50": v["ema50"], "ema200": v["ema200"],
                           "vwap": v["vwap"], "atr": v["atr"]}
                       for k, v in analyses.items()},
        "confirmed": False, "triggers": [], "plan": None, "wait_reasons": [],
        "conditional": {},
    }

    # Conditional plans: bias wali side level par anchored (pullback/rally),
    # neutral ho to breakout/breakdown dono. Bias ke against forced plan nahi.
    atr30 = analyses["30m"]["atr"] or price * 0.004

    def breakout_plan():
        if resistance:
            entry = resistance[0][1]
            result["conditional"]["LONG"] = plan_from_entry_sl(
                "LONG", entry, entry - 0.7 * atr30, atr30,
                resistance[1][0] if len(resistance) > 1 else None)

    def breakdown_plan():
        if support:
            entry = support[0][0]
            result["conditional"]["SHORT"] = plan_from_entry_sl(
                "SHORT", entry, entry + 0.7 * atr30, atr30,
                support[1][1] if len(support) > 1 else None)

    if lean:
        result["conditional"][lean] = conditional_plan(
            lean, price, analyses, support, resistance)
        # Dusri side sirf tab, jab lean wala level toot jaye.
        breakdown_plan() if lean == "LONG" else breakout_plan()
    else:
        breakout_plan()
        breakdown_plan()

    if direction is None:
        result["wait_reasons"].append(
            f"weighted bias {weighted:+.0f} confirm threshold {MIN_BIAS_FOR_TRADE} se neeche hai"
            + (f" (lean {lean} side hai)" if lean else "")
            + " - sab timeframe ek side agree nahi kar rahe")
        if lean and not entry_trigger(analyses, lean):
            result["wait_reasons"].append(
                f"5m par {lean} entry confirmation (BOS/engulfing/pin/sweep) abhi nahi mila")
        return result, analyses

    triggers = entry_trigger(analyses, direction)
    result["triggers"] = triggers
    plan = build_plan(direction, price, analyses, support, resistance)
    result["plan"] = plan

    rsi5 = analyses["5m"]["rsi"] or 50
    if direction == "LONG" and rsi5 > 78:
        result["wait_reasons"].append(f"5m RSI {rsi5:.0f} overbought hai - upar chase mat karo, pullback ka wait karo")
    if direction == "SHORT" and rsi5 < 22:
        result["wait_reasons"].append(f"5m RSI {rsi5:.0f} oversold hai - neeche chase mat karo, bounce ka wait karo")
    if not triggers:
        result["wait_reasons"].append("5m entry confirmation (BOS/engulfing/pin/sweep) abhi nahi mila")
    if plan["sl_too_wide"]:
        result["wait_reasons"].append("structure SL bahut door hai (risk zyada) - price ko level ke paas aane do")
    if plan["room_r"] < MIN_RR_TP1:
        wall_name = "resistance" if direction == "LONG" else "support"
        result["wait_reasons"].append(
            f"saamne {wall_name} {plan['wall']:,.0f} sirf {plan['room_r']:.1f}R door hai, "
            f"TP1 ke liye {MIN_RR_TP1}R space chahiye")

    result["confirmed"] = not result["wait_reasons"]
    if result["confirmed"]:
        strength = abs(weighted)
        result["grade"] = "A" if strength >= 60 else ("B" if strength >= 45 else "C")
    return result, analyses


# ---------------------------------------------------------------- output ----
def fmt(v):
    return f"{v:,.0f}" if isinstance(v, (int, float)) else str(v)


def bias_word(score):
    if score >= 45:
        return "strong bullish"
    if score >= 20:
        return "bullish"
    if score > -20:
        return "neutral"
    if score > -45:
        return "bearish"
    return "strong bearish"


def plan_lines(plan):
    side = "BUY / LONG" if plan["direction"] == "LONG" else "SELL / SHORT"
    zone = plan.get("entry_zone")
    entry_text = (f"Entry zone: {fmt(zone[0])}-{fmt(zone[1])} "
                  f"(plan entry {fmt(plan['entry'])}, 5m confirmation candle ke baad)"
                  if zone and zone[1] - zone[0] > 20 else
                  f"Entry zone: {fmt(plan['entry'])} ke aas-paas "
                  f"(5m confirmation candle ke baad)"
                  if zone else
                  f"Entry: {fmt(plan['entry'])} ke aas-paas (5m close confirm karke)")
    return [
        f"Side: {side}",
        entry_text,
        f"SL: {fmt(plan['sl'])}  (risk {fmt(plan['risk'])} points, structure + ATR based)",
        f"TP1: {fmt(plan['tp1'])} (1.5R) | TP2: {fmt(plan['tp2'])} (2.5R) | TP3: {fmt(plan['tp3'])} (4R)",
        "TP1 par aadha profit book + SL ko entry par le aao (breakeven).",
    ]


def zone_text(zones):
    return " | ".join(f"{fmt(lo)}-{fmt(hi)}" if hi - lo > 20 else fmt((lo + hi) / 2)
                      for lo, hi, _ in zones)


def format_report(result):
    now_ist = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
    lines = [f"BTC Delta Scan - {now_ist}",
             f"Price: {fmt(result['price'])} USD"
             + (f" | 24h {float(result['change_24h_pct']):+.1f}%"
                f" | High {fmt(float(result['high_24h']))} Low {fmt(float(result['low_24h']))}"
                if result.get("change_24h_pct") else ""),
             f"Overall bias score: {result['weighted_score']:+.0f}/100 "
             f"({bias_word(result['weighted_score'])})",
             ""]
    for label, _, _, _, weight in TIMEFRAMES:
        tf = result["timeframes"][label]
        lines.append(f"{label} ({int(weight*100)}% weight): score {tf['score']:+.0f} "
                     f"{bias_word(tf['score'])} - " + ", ".join(tf["reasons"]))
    lines.append("")
    if result["support"]:
        lines.append("Support zones: " + zone_text(result["support"]))
    if result["resistance"]:
        lines.append("Resistance zones: " + zone_text(result["resistance"]))
    if result["pivots"]:
        p = result["pivots"]
        lines.append(f"Daily pivots: S2 {fmt(p['S2'])} S1 {fmt(p['S1'])} P {fmt(p['P'])} "
                     f"R1 {fmt(p['R1'])} R2 {fmt(p['R2'])}")
    if result.get("funding_rate") is not None:
        fr = float(result["funding_rate"])  # Delta percent units: 0.01 = 0.01%
        note = ("longs crowded, long me savdhaan" if fr > 0.03 else
                "shorts crowded, short me savdhaan" if fr < -0.03 else "normal")
        lines.append(f"Funding rate: {fr:+.3f}% ({note})")
    lines.append("")

    if result["confirmed"]:
        plan = result["plan"]
        lines.append(f"CONFIRMED TRADE (Grade {result.get('grade', 'B')})")
        lines.append("Confirmation: " + "; ".join(result["triggers"]))
        lines += plan_lines(plan)
    else:
        lines.append("NO TRADE / WAIT - abhi confirmed setup nahi hai.")
        for reason in result["wait_reasons"]:
            lines.append(f"- {reason}")
        lines.append("")
        direction = result["direction"] or result.get("lean")
        if direction:
            plan = result["conditional"][direction]
            zone_name = "support zone" if direction == "LONG" else "resistance zone"
            candle = ("bullish engulfing / pin / sweep-reclaim" if direction == "LONG"
                      else "bearish engulfing / pin / sweep-reject")
            lines.append(f"Bias wali side ka conditional plan ({zone_name} par "
                         f"5m {candle} bane tabhi entry, pehle nahi):")
            lines += ["  " + line for line in plan_lines(plan)]
            invalid = ("30m close SL ke neeche" if direction == "LONG"
                       else "30m close SL ke upar")
            lines.append(f"Invalidation: {invalid} ho jaye to ye plan cancel, "
                         f"bias ke against trade mat lo - scanner naya plan banayega.")
            chase_level = (result["resistance"][0][1] if direction == "LONG" and result["resistance"]
                           else result["support"][0][0] if direction == "SHORT" and result["support"]
                           else None)
            if chase_level:
                verb = "upar" if direction == "LONG" else "neeche"
                lines.append(f"Agar price bina pullback {fmt(chase_level)} ke {verb} bhaag jaye "
                             f"to chase mat karo, retest ka wait karo.")
            opposite = "SHORT" if direction == "LONG" else "LONG"
            if opposite in result["conditional"]:
                plan = result["conditional"][opposite]
                verb = "neeche 5m close (breakdown + retest reject)" if opposite == "SHORT" \
                    else "upar 5m close (breakout + retest hold)"
                lines.append("")
                lines.append(f"Dusri side sirf tab, jab {fmt(plan['entry'])} ke {verb} mile "
                             f"(lean galat sabit ho):")
                lines += ["  " + line for line in plan_lines(plan)]
        else:
            lines.append("Conditional plans (trigger mile tabhi entry, pehle nahi):")
            for side in ("LONG", "SHORT"):
                if side not in result["conditional"]:
                    continue
                plan = result["conditional"][side]
                verb = "upar 5m close (breakout + retest hold)" if side == "LONG" \
                    else "neeche 5m close (breakdown + retest reject)"
                lines.append(f"{side} tab socho jab {fmt(plan['entry'])} ke {verb} mile:")
                lines += ["  " + line for line in plan_lines(plan)]
    lines.append("")
    lines.append("Risk rule: ek trade par capital ka max 1% risk. SL bina trade kabhi nahi. "
                 "Ye analysis hai, profit guarantee nahi.")
    return "\n".join(lines)


def signal_id(result):
    plan = result["plan"] or {}
    raw = f"{result['direction']}-{round(plan.get('entry', 0), -2)}-{round(plan.get('sl', 0), -2)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def format_signal(result):
    """User ka lock kiya format - yahi chat me aur Telegram par jayega:

    BUY / LONG — Price 50,863, abhi WAIT hai
    ENTRY 50,744
    SL 50,577
    TARGET 50,994
    """
    lean = result.get("lean") or result.get("direction")
    plan = result["plan"] if result["confirmed"] else result["conditional"].get(lean)
    side = "BUY / LONG" if lean == "LONG" else "SELL / SHORT"
    status = "trade CONFIRM hai" if result["confirmed"] else "abhi WAIT hai"
    return (f"{side} \u2014 Price {result['price']:,.0f}, {status}\n"
            f"ENTRY {plan['entry']:,.0f}\n"
            f"SL {plan['sl']:,.0f}\n"
            f"TARGET {plan['tp1']:,.0f}")


def send_telegram_photo(caption, photo_path):
    """Simple chart photo + wahi short format caption me."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    boundary = "----btcdeltascanner"
    photo = open(photo_path, "rb").read()
    body = b""
    for name, value in (("chat_id", chat_id), ("caption", caption)):
        body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                 f'name="{name}"\r\n\r\n{value}\r\n').encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; "
             f'name="photo"; filename="chart.png"\r\n'
             f"Content-Type: image/png\r\n\r\n").encode() + photo
    body += f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendPhoto", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def send_telegram(text):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=payload,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="raw JSON output")
    parser.add_argument("--telegram", action="store_true",
                        help="confirmed signal Telegram par bhejo (env secrets chahiye)")
    parser.add_argument("--send-all", action="store_true",
                        help="NO TRADE report bhi Telegram par bhejo (testing ke liye)")
    parser.add_argument("--state", default="state.json",
                        help="duplicate signal rokne wali state file")
    args = parser.parse_args()

    result, analyses = scan()
    report = format_report(result)
    print(json.dumps(result, indent=2, default=str) if args.json else report)

    if args.telegram and (result["confirmed"] or args.send_all):
        sid = signal_id(result)
        state = {}
        if os.path.exists(args.state):
            try:
                state = json.load(open(args.state))
            except Exception:
                state = {}
        if state.get("last_signal_id") == sid and not args.send_all:
            print(f"\n[telegram] duplicate signal {sid} skip kiya", file=sys.stderr)
            return
        caption = format_signal(result)
        try:
            import chart
            photo = chart.make_chart(result, analyses, "chart-simple.png")
            send_telegram_photo(caption, photo)
        except Exception as e:      # chart fail ho to bhi signal text jaye
            print(f"[telegram] chart fail ({e}), text bhej raha hu", file=sys.stderr)
            send_telegram(caption)
        state.update({"last_signal_id": sid,
                      "sent_at": datetime.now(IST).isoformat(),
                      "direction": result["direction"]})
        json.dump(state, open(args.state, "w"), indent=2)
        print("\n[telegram] signal bhej diya", file=sys.stderr)
    elif args.telegram:
        print("\n[telegram] confirmed signal nahi hai, kuch nahi bheja", file=sys.stderr)


if __name__ == "__main__":
    main()
