"""Horizontal support/resistance from swing pivots.

Methodology (documented in TECHNICAL_DESIGN.md §8):

1. Pivot detection — fractal method. Bar j is a pivot high if its high is
   the maximum of the window [j-k, j+k] (default k=5). Mirror for lows.
   The last k bars of any window can never confirm a pivot (the right side
   of the fractal doesn't exist yet) — this is standard and prevents
   look-ahead: a pivot only "exists" once k bars have printed after it.

2. Level clustering — collected pivot prices over the lookback window
   (default 250 bars) are sorted and greedily clustered: a price joins the
   current cluster if it is within `tol_pct` of the cluster's last member.
   Each cluster becomes one level (mean of members) with a touch count.

3. Significance filter — only levels with >= min_touches (default 2)
   survive. A single pivot is noise; two or more pivots at the same price
   is structure.

All functions take an explicit row position `i` and only use data up to
and including row i, so historical as-of screening stays honest.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import config

# Defaults live in config.py (overridable via data/config_local.toml —
# ROADMAP Item 6); kept as module aliases here so existing callers that
# reference sr.PIVOT_K etc. still work.
PIVOT_K = config.PIVOT_K
SR_LOOKBACK = config.SR_LOOKBACK
SR_MIN_TOUCHES = config.SR_MIN_TOUCHES
SR_CLUSTER_TOL_PCT = config.SR_CLUSTER_TOL_PCT


def find_pivots(df: pd.DataFrame, k: int = PIVOT_K
                ) -> tuple[pd.Series, pd.Series]:
    """Boolean masks (pivot_high, pivot_low). Last k bars are always False."""
    w = 2 * k + 1
    ph = df["high"] == df["high"].rolling(w, center=True, min_periods=w).max()
    pl = df["low"] == df["low"].rolling(w, center=True, min_periods=w).min()
    return ph.fillna(False), pl.fillna(False)


def sr_levels(panel: pd.DataFrame, i: int, k: int = PIVOT_K,
              lookback: int = SR_LOOKBACK,
              min_touches: int = SR_MIN_TOUCHES,
              tol_pct: float = SR_CLUSTER_TOL_PCT
              ) -> list[tuple[float, int]]:
    """[(level_price, touch_count), ...] sorted ascending, using data
    up to row i only."""
    lo = max(0, i - lookback)
    win = panel.iloc[lo: i + 1]
    if len(win) < 2 * k + 1:
        return []
    ph, pl = find_pivots(win, k)
    prices = sorted(
        list(win.loc[ph, "high"]) + list(win.loc[pl, "low"]))
    if not prices:
        return []

    levels: list[tuple[float, int]] = []
    cluster = [prices[0]]
    for p in prices[1:]:
        if 100 * (p - cluster[-1]) / cluster[-1] <= tol_pct:
            cluster.append(p)
        else:
            levels.append((float(np.mean(cluster)), len(cluster)))
            cluster = [p]
    levels.append((float(np.mean(cluster)), len(cluster)))
    return [(lvl, n) for lvl, n in levels if n >= min_touches]


def nearest_levels(panel: pd.DataFrame, i: int, **kw
                   ) -> tuple[float | None, float | None]:
    """(nearest support at/below close, nearest resistance above close).
    Memoized per panel and bar for the default settings (several screens
    and the shortlist ask for the same bar)."""
    if kw:
        return _nearest_levels(panel, i, **kw)
    from . import memo
    return memo.get(panel, ("sr_at", int(i) % len(panel) if len(panel) else i),
                    lambda: _nearest_levels(panel, i))


def _nearest_levels(panel: pd.DataFrame, i: int, **kw
                    ) -> tuple[float | None, float | None]:
    close = panel["close"].iloc[i]
    levels = sr_levels(panel, i, **kw)
    supports = [l for l, _ in levels if l <= close]
    resistances = [l for l, _ in levels if l > close]
    return (max(supports) if supports else None,
            min(resistances) if resistances else None)


def nearest_levels_series(panel: pd.DataFrame, k: int = PIVOT_K,
                          lookback: int = SR_LOOKBACK,
                          min_touches: int = SR_MIN_TOUCHES,
                          tol_pct: float = SR_CLUSTER_TOL_PCT
                          ) -> tuple[np.ndarray, np.ndarray]:
    """`nearest_levels(panel, i)` for EVERY row i at once, for backtests
    (2026-12-13: per-bar calls cost ~3.5 s per stock, 40+ min for a
    Nifty 500 backtest). Same numbers: inside the window [i-lookback, i]
    a bar is a pivot exactly when it is a pivot of the full series AND
    lies at least k bars from both window edges (the centred window then
    fits inside), so the pivots are found once and only the clustering
    runs per row. Returns (support, resistance) arrays, NaN = none."""
    n = len(panel)
    sup = np.full(n, np.nan)
    res = np.full(n, np.nan)
    if n < 2 * k + 1:
        return sup, res
    ph, pl = find_pivots(panel, k)
    hi = panel["high"].to_numpy(dtype=float)
    lo_ = panel["low"].to_numpy(dtype=float)
    close = panel["close"].to_numpy(dtype=float)
    piv_idx = np.concatenate([np.flatnonzero(ph.to_numpy()),
                              np.flatnonzero(pl.to_numpy())])
    piv_px = np.concatenate([hi[ph.to_numpy()], lo_[pl.to_numpy()]])
    order = np.argsort(piv_idx, kind="stable")
    piv_idx, piv_px = piv_idx[order], piv_px[order]
    for i in range(n):
        lo = max(0, i - lookback)
        if i - lo + 1 < 2 * k + 1:
            continue
        a = np.searchsorted(piv_idx, lo + k, side="left")
        b = np.searchsorted(piv_idx, i - k, side="right")
        if a >= b:
            continue
        prices = np.sort(piv_px[a:b])
        levels = []
        cluster = [prices[0]]
        for p in prices[1:]:
            if 100 * (p - cluster[-1]) / cluster[-1] <= tol_pct:
                cluster.append(p)
            else:
                if len(cluster) >= min_touches:
                    levels.append(float(np.mean(cluster)))
                cluster = [p]
        if len(cluster) >= min_touches:
            levels.append(float(np.mean(cluster)))
        c = close[i]
        s = [l for l in levels if l <= c]
        r = [l for l in levels if l > c]
        if s:
            sup[i] = max(s)
        if r:
            res[i] = min(r)
    return sup, res
