"""Indicator engine.

Pure pandas/numpy (no pandas-ta dependency — fewer version headaches, and
every formula is auditable). Computes a full indicator panel per symbol;
the evaluator consumes the last N rows of each panel.

All functions operate on a single-symbol OHLCV DataFrame indexed by date,
then `build_panels` maps over the universe via groupby.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import config


# ---------------------------------------------------------------- core maths
def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False,
                                   min_periods=n).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False,
                                      min_periods=n).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift()
    return pd.concat(
        [df["high"] - df["low"],
         (df["high"] - pc).abs(),
         (df["low"] - pc).abs()], axis=1
    ).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1 / n, adjust=False,
                              min_periods=n).mean()


def stochastic(df: pd.DataFrame, n: int = 14, smooth_k: int = 3,
               smooth_d: int = 3) -> pd.DataFrame:
    """Slow stochastic oscillator (Link 2003 Ch. 6's 14-3-3 convention —
    ROADMAP Item 19). Raw %K = 100·(close-LLn)/(HHn-LLn); slow %K =
    SMAsmooth_k(raw %K) (the "slow" stochastic, not raw/fast); %D =
    SMAsmooth_d(slow %K). Zero range (HHn == LLn) -> NaN, fails closed
    rather than dividing by zero."""
    hh = df["high"].rolling(n, min_periods=n).max()
    ll = df["low"].rolling(n, min_periods=n).min()
    rng = hh - ll
    with np.errstate(invalid="ignore", divide="ignore"):
        raw_k = 100 * (df["close"] - ll) / rng
    raw_k = raw_k.where(rng != 0)
    slow_k = raw_k.rolling(smooth_k, min_periods=smooth_k).mean()
    d = slow_k.rolling(smooth_d, min_periods=smooth_d).mean()
    return pd.DataFrame({"stoch_k": slow_k, "stoch_d": d})


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0),
                        index=df.index)
    minus_dm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0),
                         index=df.index)
    tr_s = true_range(df).ewm(alpha=1 / n, adjust=False,
                              min_periods=n).mean()
    pdi = 100 * plus_dm.ewm(alpha=1 / n, adjust=False,
                            min_periods=n).mean() / tr_s
    mdi = 100 * minus_dm.ewm(alpha=1 / n, adjust=False,
                             min_periods=n).mean() / tr_s
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return pd.DataFrame({
        "adx": dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean(),
        "plus_di": pdi, "minus_di": mdi,
    })


# ---------------------------------------------------------------- panel
def compute_panel(df: pd.DataFrame,
                  delivery: pd.Series | None = None) -> pd.DataFrame:
    """df: single-symbol OHLCV sorted by date, indexed by date.

    `delivery`: optional single-symbol delivery_pct series (from
    bhavcopy — ROADMAP Item 2/22), indexed by date, reindexed onto
    `df`'s dates. Always produces delivery_pct/delivery_pct_avg_20/
    delivery_ratio columns regardless of whether `delivery` is given,
    NaN where absent — bhavcopy only covers dates from its 2026-07-20
    restart onward, and not every screened symbol (e.g. nse_full names
    outside bhavcopy's coverage), so most of a 5-year panel is
    legitimately NaN here; `compare`/`range` already fail closed on
    NaN (evaluator.py's `_cmp`), the same posture as every other
    optional field in this codebase."""
    out = df[["open", "high", "low", "close", "volume"]].copy()
    c = out["close"]

    for n in config.EMA_PERIODS:
        out[f"ema_{n}"] = ema(c, n)
        out[f"ema_{n}_slope"] = out[f"ema_{n}"].diff(5)  # 5-bar slope
    for n in config.SMA_PERIODS:
        out[f"sma_{n}"] = sma(c, n)
        out[f"sma_{n}_slope"] = out[f"sma_{n}"].diff(5)  # 5-bar slope,
                                   # same convention as the EMA slopes above

    out["rsi"] = rsi(c, config.RSI_PERIOD)
    out["atr"] = atr(out, config.ATR_PERIOD)
    out["atr_pct"] = 100 * out["atr"] / c
    out = out.join(adx(out, config.ADX_PERIOD))
    out["adx_slope"] = out["adx"].diff(5)  # 5-bar slope, same convention
                                            # as the EMA/SMA slopes above
    out = out.join(stochastic(out, config.STOCH_PERIOD,
                              config.STOCH_SMOOTH_K, config.STOCH_SMOOTH_D))

    macd_line = ema(c, 12) - ema(c, 26)
    out["macd"] = macd_line
    out["macd_signal"] = ema(macd_line, 9)
    out["macd_hist"] = macd_line - out["macd_signal"]

    mid = sma(c, config.BB_PERIOD)
    sd = c.rolling(config.BB_PERIOD, min_periods=config.BB_PERIOD).std()
    out["bb_upper"] = mid + config.BB_STD * sd
    out["bb_lower"] = mid - config.BB_STD * sd
    out["bb_width_pct"] = 100 * (out["bb_upper"] - out["bb_lower"]) / mid

    _kc_atr = atr(out, config.KC_ATR_PERIOD)
    out["kc_upper"] = out["ema_20"] + config.KC_MULT * _kc_atr
    out["kc_lower"] = out["ema_20"] - config.KC_MULT * _kc_atr

    out["vol_avg_20"] = sma(out["volume"], config.VOL_AVG_PERIOD)
    # today's volume vs the PRIOR 20 bars' average: including today in
    # its own baseline diluted every spike (1.5x read as 1.46x)
    out["vol_ratio"] = out["volume"] / out["vol_avg_20"].shift(1)
    out["turnover_cr"] = c * out["volume"] / 1e7

    out["high_52w"] = out["high"].rolling(252, min_periods=60).max()
    out["low_52w"] = out["low"].rolling(252, min_periods=60).min()
    out["pct_from_52w_high"] = 100 * (c / out["high_52w"] - 1)
    out["pct_from_52w_low"] = 100 * (c / out["low_52w"] - 1)

    for n in (5, 21, 63, 126, 252):  # 1w, 1m, 3m, 6m, 12m
        out[f"roc_{n}"] = 100 * c.pct_change(n, fill_method=None)

    # 12-1 momentum (Jegadeesh & Titman 1993, skip-month convention per
    # Jegadeesh 1990 — see LITERATURE.md §1): the return from 252 bars ago
    # to 21 bars ago, deliberately excluding the most recent month where
    # short-term reversal would otherwise cancel the momentum signal.
    out["mom_12_1"] = 100 * (c.shift(21) / c.shift(252) - 1)

    # Information discreteness (Da, Gurun & Warachka 2014 "frog in the
    # pan" — ROADMAP Item 23): whether mom_12_1's return was delivered
    # continuously (many small same-sign days) or in discrete jumps.
    # Same window as mom_12_1 (231 daily returns spanning t-252..t-22,
    # shifted 21 bars to skip the most recent month identically) — a
    # positive/negative day fraction of the window, NOT of a fixed
    # denominator, so zero-return days correctly count in neither
    # bucket without needing separate handling. ID = sign(mom_12_1) *
    # (%negative_days - %positive_days): more momentum built from more
    # negative-return days than positive ones (i.e. punctuated by a few
    # large up-jumps rather than a steady drip) reads as LESS
    # favourable — the paper's "discrete" case fades, "continuous"
    # persists.
    day_ret = c.pct_change(fill_method=None)
    id_window = 252 - 21
    out["id_pos_frac"] = (day_ret > 0).rolling(
        id_window, min_periods=id_window).mean().shift(21)
    out["id_neg_frac"] = (day_ret < 0).rolling(
        id_window, min_periods=id_window).mean().shift(21)
    out["info_discreteness"] = (np.sign(out["mom_12_1"])
                                * (out["id_neg_frac"] - out["id_pos_frac"]))

    # NSE delivery % (bhavcopy — ROADMAP Item 2/22): the practitioner
    # reading is genuine buying/selling settling as delivery vs. same-day
    # intraday/leveraged churn. delivery_ratio mirrors vol_ratio's
    # ratio-to-20-day-average construction above, for a "spike" reading
    # (unusually high delivery for THIS stock) rather than a flat
    # cross-sectional threshold.
    out["delivery_pct"] = (delivery.reindex(out.index) if delivery is not None
                           else pd.Series(np.nan, index=out.index))
    out["delivery_pct_avg_20"] = sma(out["delivery_pct"], config.VOL_AVG_PERIOD)
    with np.errstate(invalid="ignore", divide="ignore"):
        out["delivery_ratio"] = (out["delivery_pct"]
                                 / out["delivery_pct_avg_20"].shift(1)
                                 .replace(0, np.nan))

    return out


def build_panels(prices: pd.DataFrame,
                 bhavcopy: pd.DataFrame | None = None
                 ) -> dict[str, pd.DataFrame]:
    """{symbol: indicator panel}. Long-format prices in, dict out.

    `bhavcopy`: optional long-format (symbol, date, delivery_pct, ...)
    frame — `data/bhavcopy_prices.parquet`'s own shape — grouped once
    here and each symbol's delivery series passed through to
    `compute_panel`. Omit to build a panel with no delivery fields
    populated (NaN throughout), e.g. in tests or before any
    `bhavcopy-update` has run."""
    from . import storage
    # one datetime unit whether panels come from a fresh build or the
    # cache (storage.read_parquet), and for the delivery join below
    prices = storage.normalize_dates(prices.copy())
    if bhavcopy is not None:
        bhavcopy = storage.normalize_dates(bhavcopy.copy())
    delivery_by_symbol = ({sym: g.set_index("date")["delivery_pct"]
                           for sym, g in bhavcopy.groupby("symbol")}
                          if bhavcopy is not None else {})
    panels = {}
    for sym, grp in prices.groupby("symbol"):
        g = grp.set_index("date").sort_index()
        if len(g) < 60:          # not enough history to say anything
            continue
        panels[sym] = compute_panel(g, delivery=delivery_by_symbol.get(sym))
    return panels


# ---------------------------------------------------------------- weekly
WEEKLY_EMA_PERIODS = [10, 20, 40]


def compute_weekly_panel(daily: pd.DataFrame) -> pd.DataFrame:
    """Resample a single-symbol daily OHLCV panel to weekly (W-FRI) and
    compute the weekly indicator subset. The in-progress week is included
    as a partial bar — acceptable for screening 'as of now', but note it
    in results interpretation."""
    # one resample pass for all five columns (was five: 16 ms -> ~5 ms a
    # stock, which is most of a weekly screen's first run over 500 stocks)
    w = daily[["open", "high", "low", "close", "volume"]].resample("W-FRI").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    ).dropna(subset=["close"])
    c = w["close"]
    for n in WEEKLY_EMA_PERIODS:
        w[f"ema_{n}"] = ema(c, n)
        w[f"ema_{n}_slope"] = w[f"ema_{n}"].diff(3)
    w["rsi"] = rsi(c, 14)
    w["roc_4"] = 100 * c.pct_change(4, fill_method=None)    # ~1 month
    w["roc_13"] = 100 * c.pct_change(13, fill_method=None)  # ~1 quarter
    return w
