"""Chart images for the Telegram bot (2026-12-18).

A daily candlestick PNG drawn with matplotlib: about six months of bars,
the 20 and 50 EMAs, the nearest support and resistance, your watchlist
stop if there is one, unusual-move days marked, and volume underneath.
Rendered off-screen (Agg backend), so it works without a display.
"""
from __future__ import annotations

import io

import numpy as np
import pandas as pd

UP, DOWN = "#1a9e5f", "#d1453b"
EMA_COLORS = {"ema_20": "#3b6fd1", "ema_50": "#e08a1e"}


def candle_png(panel: pd.DataFrame, symbol: str, bars: int = 130,
               stop: float | None = None, move_dates=(),
               title_extra: str = "") -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from . import sr

    df = panel.tail(bars)
    if df.empty:
        raise ValueError(f"no bars for {symbol}")
    x = np.arange(len(df))
    o, h, lo, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    up = c >= o
    fig, (ax, axv) = plt.subplots(2, 1, figsize=(9, 5.2), dpi=110, sharex=True,
                                  gridspec_kw={"height_ratios": [4, 1], "hspace": 0.04})
    colors = np.where(up, UP, DOWN)
    ax.vlines(x, lo, h, colors=colors, linewidth=0.8)
    body_lo = np.minimum(o, c)
    body_h = np.maximum(np.abs(c - o), (h - lo).mean() * 0.01)
    ax.bar(x, body_h, bottom=body_lo, color=colors, width=0.7, linewidth=0)
    for col, color in EMA_COLORS.items():
        if col in df:
            ax.plot(x, df[col].to_numpy(float), color=color, linewidth=1.1,
                    label=col.replace("ema_", "EMA "))
    try:
        sup, res = sr.nearest_levels(panel, len(panel) - 1)
    except Exception:  # noqa: BLE001 — levels are a nice-to-have
        sup = res = None
    for lvl, name, color in ((sup, "support", UP), (res, "resistance", DOWN)):
        if lvl is not None and lo.min() * 0.9 < lvl < h.max() * 1.1:
            ax.axhline(lvl, color=color, linewidth=0.8, linestyle="--", alpha=0.7)
            ax.text(x[-1] + 0.8, lvl, f" {name} {lvl:,.0f}", va="center",
                    fontsize=7, color=color)
    if stop:
        ax.axhline(stop, color="#7a2bd1", linewidth=1.0, linestyle=":")
        ax.text(x[0], stop, f"stop {stop:,.2f} ", va="bottom", fontsize=7, color="#7a2bd1")
    idx = pd.DatetimeIndex(df.index)
    for d in move_dates:
        pos = idx.searchsorted(pd.Timestamp(d))
        if pos < len(idx) and idx[pos] == pd.Timestamp(d):
            ax.annotate("●", (pos, h[pos]), xytext=(0, 5), textcoords="offset points",
                        ha="center", fontsize=7, color="#7a2bd1")
    if "volume" in df:
        axv.bar(x, df["volume"].to_numpy(float), color=colors, width=0.7, alpha=0.6)
    axv.set_yticks([])
    ticks = np.linspace(0, len(df) - 1, 6).astype(int)
    axv.set_xticks(ticks)
    axv.set_xticklabels([idx[t].strftime("%d %b %y") for t in ticks], fontsize=7)
    ax.tick_params(labelsize=7)
    ax.grid(alpha=0.15)
    ax.legend(loc="upper left", fontsize=7, frameon=False)
    chg = (c[-1] / c[0] - 1) * 100
    ax.set_title(f"{symbol}  {c[-1]:,.2f}  ({chg:+.1f}% over {len(df)} days)"
                 f"{('  ·  ' + title_extra) if title_extra else ''}", fontsize=9, loc="left")
    for a in (ax, axv):
        for side in ("top", "right"):
            a.spines[side].set_visible(False)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()
