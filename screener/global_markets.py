"""Global markets that move Nifty (2026-12-20).

Daily closes for the US, Asian and European indices, oil, gold, the
dollar, US yields and volatility, with their moves and how strongly each
has actually been linked to Nifty 50 over the last year.

Timing decides which link matters. Asia trades while India does; the US
settles after Nifty closes at 15:30 IST, so its day t shows up in Nifty's
next session; Europe, the rupee, oil and gold straddle both. So each
market's link is measured both ways, corr(its day t, Nifty's day t) and
corr(its day t, Nifty's next session), and the stronger is shown with its
timing. On real data (Dec 2026) that picks next session for the US (S&P
0.23 vs 0.00 same day) and same day for Asia, Europe (DAX 0.29 vs 0.17),
USD/INR, oil and gold. The beta reads "a 1% move here has gone with about
b% on Nifty", an average over the last year, not a forecast.

Source: Yahoo Finance (yfinance), cached in data/global/closes.parquet
and refreshed when older than REFRESH_HOURS. Indicative, end of day.
"""
from __future__ import annotations

import datetime as dt
import json
import time

import pandas as pd

from . import config, storage

NIFTY = "^NSEI"
# ticker, name, group, mostly settles after Indian close (display grouping only;
# the timing of the link is measured, see link_best)
MARKETS: list[tuple[str, str, str, bool]] = [
    ("^GSPC", "S&P 500", "United States", True),
    ("^IXIC", "Nasdaq Composite", "United States", True),
    ("^DJI", "Dow Jones", "United States", True),
    ("^VIX", "VIX (US volatility)", "United States", True),
    ("^TNX", "US 10-year yield", "United States", True),
    ("^N225", "Nikkei 225", "Asia", False),
    ("^HSI", "Hang Seng", "Asia", False),
    ("000001.SS", "Shanghai Composite", "Asia", False),
    ("^KS11", "KOSPI", "Asia", False),
    ("^FTSE", "FTSE 100", "Europe", True),
    ("^GDAXI", "DAX", "Europe", True),
    ("^STOXX50E", "Euro Stoxx 50", "Europe", True),
    ("BZ=F", "Brent crude", "Commodities and currencies", True),
    ("GC=F", "Gold", "Commodities and currencies", True),
    ("DX-Y.NYB", "US dollar index", "Commodities and currencies", True),
    ("USDINR=X", "USD/INR", "Commodities and currencies", True),
    ("^INDIAVIX", "India VIX", "India", False),
]
REFRESH_HOURS = 3
CORR_WINDOW = 250          # about a year of overlapping sessions
HISTORY = "2y"


def _dir():
    return config.DATA_DIR / "global"


def _yahoo(tickers: list[str]) -> pd.DataFrame:
    import yfinance as yf
    # a page waits on this when the cache is old: never hang on Yahoo
    raw = yf.download(tickers, period=HISTORY, interval="1d", auto_adjust=False,
                      progress=False, threads=True, group_by="column", timeout=20)
    closes = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw[["Close"]]
    closes.index = pd.to_datetime(closes.index).tz_localize(None).normalize()
    return closes.dropna(how="all")


def closes(refresh: bool = False, fetch=None) -> tuple[pd.DataFrame, dict]:
    """Wide frame (date x ticker) of daily closes, cached. Returns it with
    {fetched_at, error}. A failed refresh keeps serving the cached data and
    says so; with no cache it raises."""
    d = _dir()
    store, meta_p = d / "closes.parquet", d / "meta.json"
    meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
    age_h = (time.time() - meta.get("fetched_ts", 0)) / 3600
    cached = storage.read_parquet(store) if store.exists() else None
    if cached is not None and not refresh and age_h < REFRESH_HOURS:
        return cached, meta
    tickers = [NIFTY] + [m[0] for m in MARKETS]
    try:
        df = (fetch or _yahoo)(tickers)
        if df is None or df.empty:
            raise RuntimeError("Yahoo returned no data")
        df = df.sort_index()
        # Yahoo's FX has weekend bars; keep a weekend row only if NSE traded
        # (budget-day Saturday sessions)
        weekend = df.index.day_of_week >= 5
        if NIFTY in df:
            weekend &= df[NIFTY].isna()
        df = df[~weekend]
        d.mkdir(parents=True, exist_ok=True)
        storage.write_parquet_atomic(df, store)
        meta = {"fetched_ts": time.time(),
                "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "error": None}
        storage.write_json_atomic(meta_p, meta)
        return df, meta
    except Exception as exc:  # noqa: BLE001 — network, Yahoo, rate limits
        if cached is None:
            raise
        return cached, {**meta, "error": f"refresh failed, showing data from "
                                          f"{meta.get('fetched_at', 'earlier')}: {exc}"[:300]}


def _ret(s: pd.Series, n: int) -> float | None:
    s = s.dropna()
    if len(s) <= n:
        return None
    return float(s.iloc[-1] / s.iloc[-1 - n] - 1)


def link_to_nifty(other: pd.Series, nifty: pd.Series, after_close: bool,
                  window: int = CORR_WINDOW) -> tuple[float | None, float | None, int]:
    """(correlation, beta, n) of daily returns. `after_close`: pair the
    market's day-t return with Nifty's next session; else the same day."""
    ro = other.dropna().pct_change(fill_method=None).dropna()
    rn = nifty.dropna().pct_change(fill_method=None).dropna()
    if ro.empty or rn.empty:
        return None, None, 0
    if after_close:
        # each market day t -> the first Nifty session after it; when several
        # market days fall before one session (Indian holidays), keep the
        # last, the one nearest Nifty's open
        pos = rn.index.searchsorted(ro.index, side="right")
        ok = pos < len(rn)
        pair = pd.DataFrame({"x": ro.values[ok], "y": rn.values[pos[ok]],
                             "session": rn.index[pos[ok]]}, index=ro.index[ok])
        pair = pair.groupby("session").tail(1)[["x", "y"]].dropna()
    else:
        pair = pd.DataFrame({"x": ro, "y": rn}).dropna()
    pair = pair.tail(window)
    if len(pair) < 60:
        return None, None, len(pair)
    corr = float(pair["x"].corr(pair["y"]))
    var = float(pair["x"].var())
    beta = float(pair["x"].cov(pair["y"]) / var) if var > 0 else None
    return corr, beta, len(pair)


def link_best(other: pd.Series, nifty: pd.Series) -> tuple[float | None, float | None, int, bool]:
    """Both timings; the one with the larger |correlation|. Returns
    (corr, beta, n, next_session)."""
    same = link_to_nifty(other, nifty, after_close=False)
    nxt = link_to_nifty(other, nifty, after_close=True)
    if nxt[0] is not None and (same[0] is None or abs(nxt[0]) > abs(same[0])):
        return (*nxt, True)
    return (*same, False)


def snapshot(refresh: bool = False, fetch=None) -> dict:
    df, meta = closes(refresh=refresh, fetch=fetch)
    nifty = df[NIFTY] if NIFTY in df else pd.Series(dtype=float)
    rows = []
    for ticker, name, group, _settles_late in MARKETS:
        if ticker not in df:
            continue
        s = df[ticker].dropna()
        if s.empty:
            continue
        corr, beta, n, after = link_best(s, nifty)
        rows.append({
            "ticker": ticker, "name": name, "group": group, "last": float(s.iloc[-1]),
            "last_date": str(s.index[-1].date()),
            "day_pct": _pct(_ret(s, 1)), "week_pct": _pct(_ret(s, 5)), "month_pct": _pct(_ret(s, 21)),
            "corr": None if corr is None else round(corr, 2),
            "beta": None if beta is None else round(beta, 2), "n": n,
            "timing": "next Indian session" if after else "same day",
            "is_level": ticker in ("^TNX", "^VIX", "^INDIAVIX"),
        })
    n = nifty.dropna()
    return {
        "fetched_at": meta.get("fetched_at"), "error": meta.get("error"),
        "nifty": {"last": float(n.iloc[-1]) if len(n) else None,
                  "last_date": str(n.index[-1].date()) if len(n) else None,
                  "day_pct": _pct(_ret(n, 1))},
        "rows": rows,
    }


def _pct(v):
    return None if v is None else round(100 * v, 2)
