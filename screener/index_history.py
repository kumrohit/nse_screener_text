"""NSE daily index closes (Phase 1 benchmark).

NSE publishes one file per trading day with every index's OHLC, P/E,
P/B and dividend yield:
  https://nsearchives.nseindia.com/content/indices/ind_close_all_DDMMYYYY.csv
This module backfills those files for the trading days already in the
bhavcopy store (so holidays cost nothing) and keeps every index's row
in config.INDEX_CLOSES_STORE.

The benchmark (`benchmark_series`):
  * price index — the index's own close (NIFTY 500 by default);
  * total-return index — the price index with dividends reinvested,
    accrued from NSE's published dividend yield: each day the index
    earns its price return plus yield/252 (yield as of the day before).
    This is an approximation of NSE's TRI: dividends are spread evenly
    instead of landing on ex-dates, which moves the series by a few
    basis points inside a year and leaves the annual return within
    ~0.1-0.2 pp of the official TRI.
"""
from __future__ import annotations

import datetime as dt
import io
import time

import numpy as np
import pandas as pd
import requests

from . import config
from . import storage

URL = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{d}.csv"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0 Safari/537.36",
            "Accept": "text/csv,*/*"}
MAX_RETRIES = 3
MAX_FAILS_IN_ROW = 5
TRADING_DAYS = 252
DEFAULT_INDEX = "NIFTY 500"


def _norm(c: str) -> str:
    return " ".join(str(c).replace("﻿", "").strip().lower().split())


def _parse_dates(col: pd.Series) -> pd.Series:
    """NSE has written the date as 06-04-2023, 06-Apr-2023 and
    2023-04-06 in different years. Each form is parsed with its own
    format: a blanket dayfirst parse turns 2023-04-06 into 4 June
    (seen 2026-12-13: Apr 2023 closes stored under Jun/Nov 2023)."""
    s = col.astype(str).str.strip()
    out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns]")
    for pattern, fmt in ((r"^\d{4}-\d{2}-\d{2}", "%Y-%m-%d"),
                         (r"^\d{1,2}-[A-Za-z]{3}-\d{4}$", "%d-%b-%Y"),
                         (r"^\d{1,2}-\d{1,2}-\d{4}$", "%d-%m-%Y"),
                         (r"^\d{1,2}/\d{1,2}/\d{4}$", "%d/%m/%Y")):
        m = s.str.match(pattern) & out.isna()
        if m.any():
            out[m] = pd.to_datetime(s[m].str[:10] if fmt == "%Y-%m-%d"
                                    else s[m], format=fmt, errors="coerce")
    return out


def parse_day(text: str) -> pd.DataFrame:
    """One day's file -> [index, date, open, high, low, close, pe, pb,
    div_yield]. Column names are matched loosely (NSE has renamed them
    over the years)."""
    raw = pd.read_csv(io.StringIO(text), dtype=str)
    cols = {_norm(c): c for c in raw.columns}

    def pick(*keys):
        for k in cols:
            if all(w in k for w in keys):
                return raw[cols[k]]
        return pd.Series([np.nan] * len(raw))

    num = lambda s: pd.to_numeric(s.astype(str).str.replace(",", "")  # noqa: E731
                                  .str.strip().replace({"-": None}),
                                  errors="coerce")
    out = pd.DataFrame({
        "index": pick("index name").astype(str).str.strip().str.upper(),
        "date": _parse_dates(pick("index date")),
        "open": num(pick("open")), "high": num(pick("high")),
        "low": num(pick("low")), "close": num(pick("closing")),
        "pe": num(pick("p/e")), "pb": num(pick("p/b")),
        "div_yield": num(pick("div yield")),
    })
    return out.dropna(subset=["index", "date", "close"])


def _for_day(df: pd.DataFrame, d: dt.date) -> pd.DataFrame | None:
    """Rows dated `d`. A few Apr-2023 files write the date month-first
    (04-06-2023 for 6 Apr), which reads as 4 June: a date that is `d`
    with day and month swapped is taken as `d` (the file was requested
    for `d`). Anything else is a file for some other day -> None."""
    want = pd.Timestamp(d)
    dates = df["date"]
    swapped = pd.to_datetime(
        dict(year=dates.dt.year, month=dates.dt.day, day=dates.dt.month),
        errors="coerce")
    ok = (dates == want) | (swapped == want)
    if not ok.any():
        return None
    return df[ok].assign(date=want)


def _get_day(d: dt.date) -> pd.DataFrame | None:
    url = URL.format(d=d.strftime("%d%m%Y"))
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = requests.get(url, headers=_HEADERS, timeout=30)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            if not _norm(r.text[:40]).startswith("index name"):
                raise ValueError(f"not an index file: {r.text[:60]!r}")
            return _for_day(parse_day(r.text), d)
        except Exception as exc:  # noqa: BLE001
            if attempt == MAX_RETRIES:
                raise RuntimeError(f"index file {d}: {exc}") from exc
            time.sleep(15 * attempt)
    return None


def load() -> pd.DataFrame:
    p = config.INDEX_CLOSES_STORE
    return storage.read_parquet(p) if p.exists() else pd.DataFrame(
        columns=["index", "date", "open", "high", "low", "close", "pe",
                 "pb", "div_yield"])


def _save(df: pd.DataFrame) -> None:
    from .data_ingest import write_parquet_atomic
    write_parquet_atomic(
        df.drop_duplicates(["index", "date"], keep="last")
        .sort_values(["index", "date"]).reset_index(drop=True),
        config.INDEX_CLOSES_STORE, index=False)


def backfill(days: list[dt.date] | None = None, pause: float = 1.0,
             checkpoint_every: int = 50, progress=print) -> dict:
    """Fetch the index file for every trading day in the bhavcopy store
    (or `days`) not yet stored. Resumable; saves every
    `checkpoint_every` files and on any exit."""
    if days is None:
        if not config.BHAVCOPY_STORE.exists():
            raise RuntimeError("run `bhavcopy-backfill` first: its trading "
                               "days say which index files exist")
        days = sorted(storage.read_parquet(config.BHAVCOPY_STORE,
                                      columns=["date"])["date"]
                      .dt.date.unique())
    store = load()
    if not store.empty:
        # rows dated on a non-trading day came from a misread date
        # (2023-04-06 read as 4 June): drop them so the real day refetches
        stray = ~store["date"].dt.date.isin(set(days))
        if stray.any():
            progress(f"[index] dropping {int(stray.sum())} rows dated on "
                     "non-trading days (misread dates)")
            store = store[~stray]
            _save(store)
    have = set(store["date"].dt.date) if not store.empty else set()
    todo = [d for d in days if d not in have]
    rep = {"requested": len(todo), "fetched": 0, "no_file": [],
           "failed": [], "stopped_early": False}
    frames, fails = [], 0
    try:
        for n, d in enumerate(todo, 1):
            try:
                df = _get_day(d)
                fails = 0
            except RuntimeError as exc:
                rep["failed"].append(str(d))
                progress(f"[index] {exc}")
                fails += 1
                if fails >= MAX_FAILS_IN_ROW:
                    rep["stopped_early"] = True
                    progress("[index] NSE keeps refusing — progress saved; "
                             "wait 10-15 minutes and run again.")
                    break
                time.sleep(pause * 10)
                continue
            if df is None or df.empty:
                rep["no_file"].append(str(d))
            else:
                frames.append(df)
                rep["fetched"] += 1
            if len(frames) >= checkpoint_every:
                _save(pd.concat([load(), *frames], ignore_index=True))
                frames.clear()
                progress(f"[index] {n}/{len(todo)} days, "
                         f"{rep['fetched']} files saved")
            time.sleep(pause)
    finally:
        if frames:
            _save(pd.concat([load(), *frames], ignore_index=True))
    return rep


def total_return(closes: pd.Series, div_yield_pct: pd.Series) -> pd.Series:
    """Approximate TRI from a price index and its dividend yield (%):
    TRI_t = TRI_{t-1} * (P_t / P_{t-1}) * (1 + y_{t-1} / 100 / 252),
    rebased to the first close. Missing yields are carried forward."""
    p = closes.astype(float)
    y = div_yield_pct.reindex(p.index).astype(float).ffill().fillna(0.0)
    growth = (p / p.shift(1)) * (1 + y.shift(1) / 100 / TRADING_DAYS)
    growth.iloc[0] = 1.0
    return (p.iloc[0] * growth.cumprod()).rename("tri")


def benchmark_series(index: str = DEFAULT_INDEX,
                     total: bool = True) -> pd.Series | None:
    """The benchmark close series (dates as index), or None if the
    index isn't stored. `total` -> dividends reinvested (approximate)."""
    df = load()
    if df.empty:
        return None
    x = df[df["index"] == index.upper()].sort_values("date")
    if x.empty:
        return None
    x = x.set_index("date")
    s = total_return(x["close"], x["div_yield"]) if total else x["close"]
    return s.rename("nifty_close")
