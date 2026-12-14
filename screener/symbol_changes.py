"""NSE symbol renames (Phase 1).

NSE files every bar and corporate action under the symbol in force on
that day: TMPV's history before 24 Oct 2025 is filed as TATAMOTORS,
ETERNAL's before 9 Apr 2025 as ZOMATO. Without this mapping the NSE
history of every renamed stock starts at its rename (36 current Nifty
500 names were renamed between Dec 2021 and Dec 2026).

Source: NSE's own list, https://nsearchives.nseindia.com/content/
equities/symbolchange.csv (columns NAME OF THE COMPANY, OLD SYMBOL,
NEW SYMBOL, EFFECTIVE DATE as DD-MON-YYYY), saved to
config.SYMBOL_CHANGES_FILE by `symbol-changes` and refreshed weekly by
`update`.

`to_current` renames a row only when its date is BEFORE the change's
effective date, so a retired symbol NSE later reuses for a different
company is left alone. Chains (TELCO -> TATAMOTORS -> TMPV) resolve
because changes are applied oldest first.
"""
from __future__ import annotations

import datetime as dt
import io
import sys

import numpy as np
import pandas as pd
import requests

from . import config

SYMBOL_CHANGES_URL = (
    "https://nsearchives.nseindia.com/content/equities/symbolchange.csv")
REFRESH_DAYS = 7
_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0 Safari/537.36",
            "Accept": "text/csv,*/*"}

_cache: dict = {}


def parse(text: str) -> pd.DataFrame:
    """NSE's CSV -> DataFrame[old, new, date]."""
    raw = pd.read_csv(io.StringIO(text), dtype=str)
    raw.columns = [c.strip().upper() for c in raw.columns]
    out = pd.DataFrame({
        "old": raw["OLD SYMBOL"].str.strip(),
        "new": raw["NEW SYMBOL"].str.strip(),
        "date": pd.to_datetime(raw["EFFECTIVE DATE"].str.strip(),
                               format="%d-%b-%Y", errors="coerce"),
    }).dropna()
    out = out[(out["old"] != "") & (out["new"] != "")
              & (out["old"] != out["new"])]
    return out.sort_values("date").reset_index(drop=True)


def load() -> pd.DataFrame:
    """The saved list (empty if never fetched), cached per file mtime."""
    path = config.SYMBOL_CHANGES_FILE
    if not path.exists():
        return pd.DataFrame(columns=["old", "new", "date"])
    mtime = path.stat().st_mtime
    if _cache.get("mtime") != mtime:
        _cache["df"] = parse(path.read_text(errors="replace"))
        _cache["mtime"] = mtime
    return _cache["df"]


def fetch(force: bool = False) -> pd.DataFrame:
    """Download NSE's list if it is missing or older than REFRESH_DAYS
    (or `force`). A failed download keeps the saved copy."""
    path = config.SYMBOL_CHANGES_FILE
    fresh = (path.exists() and dt.datetime.now().timestamp()
             - path.stat().st_mtime < REFRESH_DAYS * 86400)
    if fresh and not force:
        return load()
    try:
        resp = requests.get(SYMBOL_CHANGES_URL, headers=_HEADERS, timeout=30)
        resp.raise_for_status()
        df = parse(resp.text)            # raises if it isn't the CSV
        if df.empty:
            raise ValueError("no rows parsed")
    except Exception as exc:  # noqa: BLE001
        print(f"[symbol-changes] download failed ({exc}); keeping the saved "
              "list" if path.exists() else
              f"[symbol-changes] download failed ({exc})", file=sys.stderr)
        return load()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(resp.text)
    tmp.replace(path)
    return load()


def to_current(df: pd.DataFrame, changes: pd.DataFrame | None = None,
               date_col: str = "date") -> pd.DataFrame:
    """Rename every row filed under an old symbol to today's symbol.
    Where a renamed row collides with one already under the new symbol
    on the same date, the row filed under the new symbol wins.

    Vectorised: one lookup per pass over only the rows whose symbol is
    some change's OLD symbol; each pass follows one link of a chain
    (TELCO -> TATAMOTORS -> TMPV takes two)."""
    changes = load() if changes is None else changes
    if df.empty or changes.empty:
        return df
    # NSE never reuses an old symbol in its list twice; if it ever does,
    # the latest change wins
    link = changes.drop_duplicates("old", keep="last").set_index("old")
    sym = df["symbol"].to_numpy(dtype=object).copy()
    when = df[date_col].to_numpy()
    # a fresh, writable array: with pandas copy-on-write (pandas 3) a
    # Series.to_numpy() view is read-only and writing into it fails
    renamed = np.zeros(len(df), dtype=bool)
    for _ in range(10):                       # chain depth
        hit = pd.Series(sym).isin(link.index).to_numpy()
        if not hit.any():
            break
        idx = hit.nonzero()[0]
        new = link.loc[sym[idx], "new"].to_numpy()
        eff = link.loc[sym[idx], "date"].to_numpy()
        ok = when[idx] < eff
        if not ok.any():
            break
        sym[idx[ok]] = new[ok]
        renamed[idx[ok]] = True
    if not renamed.any():
        return df
    out = df.copy()
    out["symbol"] = sym
    out["_renamed"] = renamed
    key = [c for c in ("symbol", date_col) if c in out.columns]
    if "subject" in out.columns:      # corporate actions: several per day
        key.append("subject")
    return (out.sort_values("_renamed", kind="stable")   # originals first
            .drop_duplicates(subset=key, keep="first")
            .drop(columns="_renamed")
            .sort_index())


def history(symbol: str, changes: pd.DataFrame | None = None) -> list[tuple]:
    """Earlier names of `symbol`, newest first: [(old, effective_date)]."""
    changes = load() if changes is None else changes
    out, cur = [], symbol
    while True:
        prev = changes[changes["new"] == cur]
        if prev.empty:
            return out
        row = prev.iloc[-1]
        out.append((row["old"], row["date"].date()))
        cur = row["old"]
