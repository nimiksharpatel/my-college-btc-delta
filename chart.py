#!/usr/bin/env python3
"""Simple trade chart: 5m candles + sirf ENTRY, SL, TARGET.

Koi indicator, zone ya extra level nahi (user ki pasand, 2026-12-31).
Telegram signal ke saath photo bhejne ke liye.
Usage: python3 chart.py [output.png]
"""
import sys
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

import scanner as s

BG, GRID, TEXT, MUTED = "#131722", "#2a2e39", "#d1d4dc", "#787b86"
GREEN, RED, YELLOW = "#26a69a", "#ef5350", "#ffd54f"


def make_chart(result, analyses, out="chart-simple.png"):
    candles = analyses["5m"]["candles"][-48:]      # pichhle 4 ghante, 5m
    n = len(candles)
    price = result["price"]
    lean = result.get("lean") or result.get("direction")
    plan = result["conditional"].get(lean) if lean else None
    if result["confirmed"] and result["plan"]:
        plan = result["plan"]

    fig, ax = plt.subplots(figsize=(16, 9), dpi=150)
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)
    ax.grid(color=GRID, linewidth=0.6, alpha=0.6)
    ax.tick_params(colors=MUTED, labelsize=12)
    for spine in ax.spines.values():
        spine.set_color(GRID)
    fig.subplots_adjust(left=0.055, right=0.84, top=0.90, bottom=0.08)

    if plan:
        # Risk (entry-SL) laal, reward (entry-target) hara halka shade
        ax.axhspan(min(plan["entry"], plan["sl"]), max(plan["entry"], plan["sl"]),
                   color=RED, alpha=0.13, zorder=1)
        ax.axhspan(min(plan["entry"], plan["tp1"]), max(plan["entry"], plan["tp1"]),
                   color=GREEN, alpha=0.13, zorder=1)

    for i, c in enumerate(candles):
        col = GREEN if c["close"] >= c["open"] else RED
        ax.plot([i, i], [c["low"], c["high"]], color=col, linewidth=1.2, zorder=3)
        lo, hi = min(c["open"], c["close"]), max(c["open"], c["close"])
        ax.add_patch(Rectangle((i - 0.32, lo), 0.64, max(hi - lo, price * 0.00012),
                               facecolor=col, edgecolor=col, zorder=4))

    if plan:
        for y, col, label in [(plan["tp1"], GREEN, f"TARGET  {plan['tp1']:,.0f}"),
                              (plan["entry"], YELLOW, f"ENTRY  {plan['entry']:,.0f}"),
                              (plan["sl"], RED, f"SL  {plan['sl']:,.0f}")]:
            ax.axhline(y, color=col, linewidth=2.2, zorder=5)
            ax.text(n + 0.6, y, label, color=BG, fontsize=15, va="center",
                    fontweight="bold", zorder=6,
                    bbox=dict(boxstyle="round,pad=0.4", facecolor=col, edgecolor="none"))

    ticks = list(range(0, n, 12))
    ax.set_xticks(ticks)
    ax.set_xticklabels([
        datetime.fromtimestamp(candles[i]["time"], s.IST).strftime("%H:%M")
        for i in ticks])
    ax.set_xlim(-1, n + 14)
    levels = [plan[k] for k in ("entry", "sl", "tp1")] if plan else [price]
    lo = min([c["low"] for c in candles] + levels)
    hi = max([c["high"] for c in candles] + levels)
    pad = (hi - lo) * 0.09
    ax.set_ylim(lo - pad, hi + pad)

    side = "BUY / LONG" if lean == "LONG" else "SELL / SHORT"
    status = "CONFIRMED" if result["confirmed"] else "WAIT - 5m confirmation par entry"
    now_ist = datetime.now(s.IST).strftime("%d %b, %I:%M %p IST")
    fig.suptitle(f"BTC 5m   {side}   Price {price:,.0f}   {status}",
                 color=TEXT, fontsize=19, fontweight="bold", x=0.055, ha="left")
    fig.text(0.055, 0.935, now_ist, color=MUTED, fontsize=12)
    fig.savefig(out, facecolor=BG)
    plt.close(fig)
    return out


def main(out="chart-simple.png"):
    result, analyses = s.scan()
    print(make_chart(result, analyses, out))
    print(s.format_signal(result))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "chart-simple.png")
