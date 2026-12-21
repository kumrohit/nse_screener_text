"""Intraday bars with volume (2026-12-15).

Provider: Yahoo via yfinance by default (free, no account). Yahoo keeps
1-minute bars for the last 7 days, 2- to 90-minute bars for 60 days and
hourly bars for 730 days. Every fetch is merged into a per-symbol cache
(data/intraday/<interval>/<SYMBOL>.parquet), so history keeps growing
beyond Yahoo's window for symbols you look at or `intraday-sync`.

`INTRADAY_PROVIDER` (config_local.toml) is the switch for a broker feed
later; Kite Connect (1-minute history from 2015, ₹500/month) and Upstox
(1-minute from 2022, free with an account) are the candidates noted in
the README. Only "yfinance" is implemented today.

Bars are on IST wall-clock time (tz-naive), one row per bar start.
NSE's continuous session is 09:15-15:30; Yahoo includes the last bar
that starts before the close.
"""
from __future__ import annotations

import datetime as dt
import time

import pandas as pd

from . import config, storage

# interval -> the furthest back Yahoo serves it (calendar days)
YAHOO_MAX_DAYS = {"1m": 7, "2m": 60, "5m": 60, "15m": 60, "30m": 60,
                  "60m": 730, "90m": 60}
DEFAULT_DAYS = {"1m": 5, "5m": 5, "15m": 30, "30m": 60, "60m": 365}
SESSION_OPEN = dt.time(9, 15)
SESSION_CLOSE = dt.time(15, 30)
FRESH_SECONDS = 300          # during market hours, refetch after 5 minutes
COLUMNS = ["open", "high", "low", "close", "volume"]


class IntradayError(RuntimeError):
    pass


def cache_path(symbol: str, interval: str):
    return config.DATA_DIR / "intraday" / interval / f"{symbol.upper()}.parquet"


def _now_ist() -> dt.datetime:
    return (dt.datetime.now(dt.timezone.utc)
            + dt.timedelta(hours=5, minutes=30)).replace(tzinfo=None)


def market_open(now: dt.datetime | None = None) -> bool:
    now = now or _now_ist()
    return now.weekday() < 5 and SESSION_OPEN <= now.time() <= SESSION_CLOSE


def _yahoo(symbol: str, interval: str, days: int) -> pd.DataFrame:
    import yfinance as yf
    days = min(days, YAHOO_MAX_DAYS[interval])
    raw = yf.Ticker(f"{symbol}{config.YF_SUFFIX}").history(
        period=f"{days}d", interval=interval, auto_adjust=False,
        prepost=False, actions=False, timeout=20)
    return normalize(raw)


def normalize(raw: pd.DataFrame) -> pd.DataFrame:
    """yfinance frame -> open/high/low/close/volume on tz-naive IST."""
    if raw is None or raw.empty:
        return pd.DataFrame(columns=COLUMNS)
    df = raw.rename(columns=str.lower)[COLUMNS].copy()
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_convert("Asia/Kolkata").tz_localize(None)
    df.index = idx.rename("ts")
    df = df[(df.index.time >= SESSION_OPEN) & (df.index.time < SESSION_CLOSE)]
    df = df.dropna(subset=["open", "high", "low", "close"])
    df["volume"] = df["volume"].fillna(0).astype("int64")
    return storage.normalize_dates(df[~df.index.duplicated(keep="last")]
                                   .sort_index())


_PROVIDERS = {"yfinance": _yahoo}


def get_bars(symbol: str, interval: str = "5m", days: int | None = None,
             refresh: bool | None = None, fetch=None) -> tuple[pd.DataFrame, dict]:
    """(bars, meta). Serves the cache when it's fresh enough; otherwise
    fetches, merges into the cache and serves that. A failed fetch falls
    back to the cache (meta['stale'] says so) rather than erroring when
    there is anything cached."""
    if interval not in YAHOO_MAX_DAYS:
        raise IntradayError(f"interval must be one of {sorted(YAHOO_MAX_DAYS)}")
    days = days or DEFAULT_DAYS.get(interval, 5)
    path = cache_path(symbol, interval)
    cached = storage.read_parquet(path) if path.exists() else None
    age = time.time() - path.stat().st_mtime if path.exists() else None
    now = _now_ist()
    if refresh is None:
        last_bar = cached.index.max() if cached is not None and len(cached) else None
        refresh = (cached is None or not len(cached)
                   or (market_open(now) and (age or 1e9) > FRESH_SECONDS)
                   # after the close: once, if the cache misses today's session
                   or (not market_open(now) and now.weekday() < 5
                       and now.time() > SESSION_CLOSE
                       and last_bar is not None and last_bar.date() < now.date()
                       and (age or 1e9) > FRESH_SECONDS)
                   or (cached.index.min() > pd.Timestamp(now.date())
                       - pd.Timedelta(days=days)
                       and (age or 1e9) > FRESH_SECONDS))
    provider = config.INTRADAY_PROVIDER
    meta = {"source": provider, "interval": interval, "stale": False,
            "fetched_at": None, "error": None,
            "max_days": YAHOO_MAX_DAYS[interval]}
    if refresh:
        fetcher = fetch or _PROVIDERS.get(provider)
        if fetcher is None:
            raise IntradayError(f"intraday provider {provider!r} isn't implemented")
        try:
            new = fetcher(symbol, interval, days)
            merged = (pd.concat([f for f in (cached, new) if f is not None
                                 and len(f)] or [new])
                      if cached is not None else new)
            merged = merged[~merged.index.duplicated(keep="last")].sort_index()
            if len(merged):
                storage.write_parquet_atomic(merged, path)
            cached = merged
            meta["fetched_at"] = now.isoformat(timespec="seconds")
        except Exception as exc:  # noqa: BLE001 — serve what we have
            if cached is None or not len(cached):
                raise IntradayError(f"couldn't fetch {symbol} {interval}: {exc}") from exc
            meta.update(stale=True, error=str(exc)[:200])
    else:
        meta["fetched_at"] = (dt.datetime.fromtimestamp(path.stat().st_mtime)
                              .isoformat(timespec="seconds"))
    bars = cached if cached is not None else pd.DataFrame(columns=COLUMNS)
    if len(bars):
        start = pd.Timestamp(bars.index.max().date()) - pd.Timedelta(days=days - 1)
        bars = bars[bars.index >= start]
    return bars, meta


def with_vwap(bars: pd.DataFrame) -> pd.DataFrame:
    """Session VWAP (typical price x volume, reset each day)."""
    if bars.empty:
        return bars.assign(vwap=pd.Series(dtype=float))
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    day = bars.index.normalize()
    pv = (tp * bars["volume"]).groupby(day).cumsum()
    v = bars["volume"].groupby(day).cumsum()
    return bars.assign(vwap=(pv / v.where(v > 0)).fillna(tp))


def sessions(bars: pd.DataFrame) -> pd.DataFrame:
    """One row per day: open, high, low, close, volume, and the first
    30 minutes' range (opening range) and share of the day's volume."""
    if bars.empty:
        return pd.DataFrame()
    g = bars.groupby(bars.index.normalize())
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(),
                        "low": g["low"].min(), "close": g["close"].last(),
                        "volume": g["volume"].sum()})
    first30 = bars[bars.index.time < dt.time(9, 45)]
    g30 = first30.groupby(first30.index.normalize())
    out["or_high"] = g30["high"].max()
    out["or_low"] = g30["low"].min()
    last30 = bars[bars.index.time >= dt.time(15, 0)]
    out["close_30m_volume_share"] = (last30.groupby(last30.index.normalize())
                                     ["volume"].sum() / out["volume"])
    return out


def sync(symbols, interval: str = "5m", days: int | None = None,
         progress=print) -> dict:
    """Refresh the cache for many symbols (CLI `intraday-sync`)."""
    report = {"ok": 0, "failed": []}
    for i, sym in enumerate(symbols, 1):
        try:
            get_bars(sym, interval, days, refresh=True)
            report["ok"] += 1
        except Exception as exc:  # noqa: BLE001
            report["failed"].append(f"{sym}: {exc}")
        if progress and i % 25 == 0:
            progress(f"[intraday] {i}/{len(symbols)}")
    return report
