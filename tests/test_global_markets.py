"""Global markets: caching, moves, and the timing-aware link to Nifty."""
from __future__ import annotations

import numpy as np
import pandas as pd

from screener import config, global_markets as gm


def _frame(n=400, seed=1):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2025-01-01", periods=n)
    us = rng.normal(0, 0.01, n)
    asia = rng.normal(0, 0.01, n)
    nifty_r = 0.6 * np.r_[0, us[:-1]] + 0.5 * asia + rng.normal(0, 0.004, n)   # US leads by a day
    lvl = lambda r: 100 * np.cumprod(1 + r)  # noqa: E731
    df = pd.DataFrame({gm.NIFTY: lvl(nifty_r), "^GSPC": lvl(us), "^N225": lvl(asia)}, index=days)
    return df


def test_link_respects_timing():
    df = _frame()
    c_next, b_next, n = gm.link_to_nifty(df["^GSPC"], df[gm.NIFTY], after_close=True)
    c_same, _, _ = gm.link_to_nifty(df["^GSPC"], df[gm.NIFTY], after_close=False)
    assert c_next > 0.6 and abs(c_same) < 0.2 and 0.45 < b_next < 0.75 and n == gm.CORR_WINDOW
    c_asia, b_asia, _ = gm.link_to_nifty(df["^N225"], df[gm.NIFTY], after_close=False)
    assert c_asia > 0.5 and 0.35 < b_asia < 0.65
    assert gm.link_to_nifty(df["^GSPC"].iloc[:30], df[gm.NIFTY], True)[0] is None   # too little data


def test_holiday_maps_to_one_session():
    days = pd.bdate_range("2026-01-01", periods=120)
    nifty_days = days.delete([50])                       # Indian holiday
    rng = np.random.default_rng(3)
    us = pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, len(days))), index=days)
    ni = pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, len(nifty_days))), index=nifty_days)
    corr, beta, n = gm.link_to_nifty(us, ni, after_close=True)
    assert n == len(nifty_days) - 2                      # one pair per Nifty session


def test_snapshot_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    calls = []

    def fetch(tickers):
        calls.append(tickers)
        return _frame()
    snap = gm.snapshot(fetch=fetch)
    assert calls and gm.NIFTY in calls[0] and snap["error"] is None
    rows = {r["ticker"]: r for r in snap["rows"]}
    assert set(rows) == {"^GSPC", "^N225"}
    assert rows["^GSPC"]["timing"] == "next Indian session" and rows["^N225"]["timing"] == "same day"
    assert rows["^GSPC"]["corr"] > 0.6 and rows["^GSPC"]["day_pct"] is not None
    gm.snapshot(fetch=fetch)
    assert len(calls) == 1                                # served from cache

    def broken(tickers):
        raise RuntimeError("rate limited")
    again = gm.snapshot(refresh=True, fetch=broken)       # keeps the cache, says so
    assert again["rows"] and "refresh failed" in again["error"]


def test_link_best_picks_the_stronger_timing():
    df = _frame()
    c, b, n, nxt = gm.link_best(df["^GSPC"], df[gm.NIFTY])
    assert nxt and c > 0.6
    c, b, n, nxt = gm.link_best(df["^N225"], df[gm.NIFTY])
    assert not nxt and c > 0.5


def test_weekend_fx_bars_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    df = _frame(60)
    sunday = df.index[-1] + pd.Timedelta(days=(6 - df.index[-1].day_of_week) or 7)
    extra = pd.DataFrame({gm.NIFTY: [np.nan], "^GSPC": [np.nan], "^N225": [np.nan]}, index=[sunday])
    extra["USDINR=X"] = 90.0
    got, _ = gm.closes(refresh=True, fetch=lambda t: pd.concat([df, extra]))
    assert sunday not in got.index
