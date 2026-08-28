"""Price ingestion: 5y daily OHLCV for the Nifty 500 via yfinance.

Design notes
------------
* yfinance `auto_adjust=True` handles splits/bonuses — critical for EMAs.
  Dividends also get folded in, which slightly alters raw price levels;
  acceptable for technical screening, and far better than unadjusted data.
* Batch download in chunks with retries; yfinance rate limits are the main
  operational risk of the free-API route.
* Store long-format parquet: one row per (symbol, date). Incremental
  updates only re-fetch the tail.
"""
from __future__ import annotations

import datetime as dt
import sys
import time

import pandas as pd

from . import config
from .universes import DEFAULT_UNIVERSE

CHUNK = 50
MAX_RETRIES = 3


def _download_chunk(tickers: list[str], start: str) -> pd.DataFrame:
    import yfinance as yf

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            raw = yf.download(
                tickers=tickers, start=start, interval="1d",
                auto_adjust=True, group_by="ticker", threads=True,
                progress=False,
            )
            break
        except Exception as exc:  # noqa: BLE001
            if attempt == MAX_RETRIES:
                raise
            wait = 10 * attempt
            print(f"[ingest] chunk failed ({exc}); retry in {wait}s",
                  file=sys.stderr)
            time.sleep(wait)

    frames = []
    for t in tickers:
        try:
            sub = raw[t].dropna(how="all")
        except KeyError:
            continue
        if sub.empty:
            continue
        sub = sub.rename(columns=str.lower)[
            ["open", "high", "low", "close", "volume"]
        ].copy()
        sub["symbol"] = t.removesuffix(config.YF_SUFFIX)
        sub.index.name = "date"
        frames.append(sub.reset_index())
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def full_backfill(universe: pd.DataFrame,
                  universe_id: str = DEFAULT_UNIVERSE) -> pd.DataFrame:
    start = (dt.date.today()
             - dt.timedelta(days=int(365.25 * config.HISTORY_YEARS)))
    tickers = universe["yf_ticker"].tolist()
    parts = []
    for i in range(0, len(tickers), CHUNK):
        batch = tickers[i:i + CHUNK]
        print(f"[ingest] {i + len(batch)}/{len(tickers)}", file=sys.stderr)
        parts.append(_download_chunk(batch, start.isoformat()))
        time.sleep(2)  # be polite; avoids yfinance throttling
    prices = pd.concat(parts, ignore_index=True)
    prices = _clean(prices)
    store = config.price_store(universe_id)
    store.parent.mkdir(parents=True, exist_ok=True)
    prices.to_parquet(store, index=False)
    return prices


def incremental_update(universe: pd.DataFrame,
                       universe_id: str = DEFAULT_UNIVERSE) -> pd.DataFrame:
    """Re-fetch from the store's last date, or the last 10 calendar days —
    whichever is earlier — and merge. The last-10-days floor handles late
    corrections on every normal (frequent) run; taking the earlier of the
    two is what prevents a silent gap when `update` hasn't run in a while
    (a lapse longer than 10 days used to leave everything in between
    unfetched forever, since the old fixed 10-day window never looked at
    what was actually already in the store)."""
    store = config.price_store(universe_id)
    if not store.exists():
        return full_backfill(universe, universe_id)
    prices = pd.read_parquet(store)
    last_stored = prices["date"].max().date()
    recent_window = (pd.Timestamp.today() - pd.Timedelta(days=10)).date()
    start = min(last_stored, recent_window).isoformat()
    tickers = universe["yf_ticker"].tolist()
    parts = [_download_chunk(tickers[i:i + CHUNK], start)
             for i in range(0, len(tickers), CHUNK)]
    fresh = pd.concat(parts, ignore_index=True)
    if not fresh.empty:
        prices = (
            pd.concat([prices, _clean(fresh)], ignore_index=True)
            .drop_duplicates(subset=["symbol", "date"], keep="last")
            .sort_values(["symbol", "date"])
            .reset_index(drop=True)
        )
        prices.to_parquet(store, index=False)
    return prices


def _clean(prices: pd.DataFrame) -> pd.DataFrame:
    p = prices.copy()
    p["date"] = pd.to_datetime(p["date"]).dt.tz_localize(None).dt.normalize()
    # Drop impossible bars (data glitches: zero/negative price, high < low)
    bad = (
        (p[["open", "high", "low", "close"]] <= 0).any(axis=1)
        | (p["high"] < p["low"])
    )
    return p.loc[~bad].sort_values(["symbol", "date"]).reset_index(drop=True)


def _assert_fresh_date(latest: pd.Timestamp) -> pd.Timestamp:
    age = (pd.Timestamp.today().normalize() - latest).days
    if age > config.MAX_STALENESS_DAYS:
        raise RuntimeError(
            f"Price store stale: latest bar {latest.date()} is {age} days "
            "old. Run `python -m screener.cli update` first."
        )
    return latest


def assert_fresh(prices: pd.DataFrame) -> pd.Timestamp:
    """Fail loud if the store is stale. Returns latest bar date."""
    return _assert_fresh_date(prices["date"].max())


def assert_fresh_panels(panels: dict[str, pd.DataFrame]) -> pd.Timestamp:
    """Same staleness check as `assert_fresh`, from already-built panels
    instead of a raw prices frame (ROADMAP Item 20 P1) — the
    indicator-cache hit path never reads prices.parquet at all, so
    there's no `prices` frame to check here."""
    latest = max(p.index[-1] for p in panels.values())
    return _assert_fresh_date(latest)


# ---------------------------------------------------------------- benchmark
BENCHMARK_TICKER = "^NSEI"  # nifty500's own benchmark; a second universe
                            # with a different index plugs in via
                            # universes.Universe.benchmark_ticker once
                            # this function is threaded per-universe too


def fetch_benchmark(universe_id: str = DEFAULT_UNIVERSE) -> pd.Series:
    """Nifty 50 close series for relative-strength conditions."""
    import yfinance as yf
    start = (dt.date.today()
             - dt.timedelta(days=int(365.25 * config.HISTORY_YEARS)))
    raw = yf.download(BENCHMARK_TICKER, start=start.isoformat(),
                      interval="1d", auto_adjust=True, progress=False)
    close = raw["Close"]
    if isinstance(close, pd.DataFrame):  # yfinance multi-col quirk
        close = close.iloc[:, 0]
    close.index = pd.to_datetime(close.index).tz_localize(None).normalize()
    close.name = "nifty_close"
    store = config.benchmark_store(universe_id)
    store.parent.mkdir(parents=True, exist_ok=True)
    close.to_frame().to_parquet(store)
    return close


def load_benchmark(universe_id: str = DEFAULT_UNIVERSE) -> pd.Series | None:
    store = config.benchmark_store(universe_id)
    if store.exists():
        return pd.read_parquet(store)["nifty_close"]
    return None


def full_backfill_symbols(universe_rows: pd.DataFrame,
                          universe_id: str = DEFAULT_UNIVERSE
                          ) -> pd.DataFrame:
    """Fresh 5y fetch for a subset of symbols, merged into the store."""
    start = (dt.date.today()
             - dt.timedelta(days=int(365.25 * config.HISTORY_YEARS)))
    fresh = _clean(_download_chunk(
        universe_rows["yf_ticker"].tolist(), start.isoformat()))
    if fresh.empty:
        return fresh
    store = config.price_store(universe_id)
    prices = pd.read_parquet(store)
    merged = (pd.concat([prices, fresh], ignore_index=True)
              .drop_duplicates(subset=["symbol", "date"], keep="last")
              .sort_values(["symbol", "date"]).reset_index(drop=True))
    merged.to_parquet(store, index=False)
    return fresh
