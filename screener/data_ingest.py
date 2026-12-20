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
from . import storage

CHUNK = 50
MAX_RETRIES = 3


def _download_chunk(tickers: list[str], start: str,
                    threads: bool = True) -> pd.DataFrame:
    import yfinance as yf

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            raw = yf.download(
                tickers=tickers, start=start, interval="1d",
                auto_adjust=True, group_by="ticker", threads=threads,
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
    write_parquet_atomic(prices, config.price_store(universe_id), index=False)
    return prices


# A symbol whose stored history starts this many days after the store's
# history window opens is treated as "short" — a new index member, or one
# whose earlier fetch failed — and gets its full history fetched, unless
# `history_meta.json` already records that the source has nothing older.
SHORT_HISTORY_GRACE_DAYS = 30
RECENT_REFETCH_DAYS = 10


def _history_start() -> dt.date:
    return (dt.date.today()
            - dt.timedelta(days=int(365.25 * config.HISTORY_YEARS)))


def _history_meta_path(universe_id: str):
    return config.universe_dir(universe_id) / "history_meta.json"


def _load_history_meta(universe_id: str) -> dict[str, str]:
    import json
    path = _history_meta_path(universe_id)
    try:
        return json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        return {}


def _save_history_meta(universe_id: str, meta: dict[str, str]) -> None:
    path = _history_meta_path(universe_id)
    storage.write_json_atomic(path, meta, indent=0, sort_keys=True)


def write_parquet_atomic(df: pd.DataFrame, path, **kw) -> None:
    """Kept for existing callers; see storage.write_parquet_atomic
    (temp file + rename, dates normalised)."""
    storage.write_parquet_atomic(df, path, **kw)


def plan_update(prices: pd.DataFrame, universe: pd.DataFrame,
                history_meta: dict[str, str] | None = None,
                today: dt.date | None = None
                ) -> tuple[list[str], dict[str, list[str]]]:
    """Which tickers need full history, and which start date each other
    ticker should be fetched from.

    * Not in the store at all -> full history (a new index member).
    * Stored history starts well after the history window opens, and
      `history_meta` doesn't confirm the source has nothing older ->
      full history (the 2026-11 rebalance left 28 new members with 8 bars).
    * Otherwise -> from min(own last bar, today - 10 days): each symbol's
      OWN last bar, so one stale symbol can't drag every fetch back, and
      a lapsed store still closes its gap.
    """
    today = today or dt.date.today()
    history_meta = history_meta or {}
    window_open = pd.Timestamp(_history_start())
    recent_floor = pd.Timestamp(today - dt.timedelta(days=RECENT_REFETCH_DAYS))
    grace = pd.Timedelta(days=SHORT_HISTORY_GRACE_DAYS)
    if prices.empty:
        first = last = pd.Series(dtype="datetime64[ns]")
    else:
        grouped = prices.groupby("symbol")["date"]
        first, last = grouped.min(), grouped.max()

    needs_history: list[str] = []
    starts: dict[str, list[str]] = {}
    for sym, ticker in zip(universe["symbol"], universe["yf_ticker"]):
        if sym not in last.index:
            needs_history.append(ticker)
            continue
        known_first = history_meta.get(sym)
        confirmed = (known_first is not None and
                     first[sym] <= pd.Timestamp(known_first) + pd.Timedelta(days=5))
        if first[sym] > window_open + grace and not confirmed:
            needs_history.append(ticker)
            continue
        start = min(last[sym], recent_floor).date().isoformat()
        starts.setdefault(start, []).append(ticker)
    return needs_history, starts


def incremental_update(universe: pd.DataFrame,
                       universe_id: str = DEFAULT_UNIVERSE) -> pd.DataFrame:
    """Bring every CURRENT universe member up to date, then merge.

    Per-symbol start dates (see `plan_update`): new or short-history
    members get their full history, everyone else is fetched from their
    own last bar or the last 10 days, whichever is earlier (the 10-day
    floor picks up late corrections). Former members already in the
    store keep their rows — cohorts and history need them — but are no
    longer fetched, so they stop at the date they left."""
    store = config.price_store(universe_id)
    if not store.exists():
        return full_backfill(universe, universe_id)
    prices = storage.read_parquet(store)
    meta = _load_history_meta(universe_id)
    needs_history, starts = plan_update(prices, universe, meta)

    parts = []
    if needs_history:
        print(f"[ingest] full history for {len(needs_history)} new or "
              f"short-history symbol(s)", file=sys.stderr)
        for i in range(0, len(needs_history), CHUNK):
            chunk = _download_chunk(needs_history[i:i + CHUNK],
                                    _history_start().isoformat())
            if not chunk.empty:
                for sym, d in chunk.groupby("symbol")["date"].min().items():
                    meta[str(sym)] = str(pd.Timestamp(d).date())
            parts.append(chunk)
    for start, tickers in sorted(starts.items()):
        parts.extend(_download_chunk(tickers[i:i + CHUNK], start)
                     for i in range(0, len(tickers), CHUNK))

    fresh = (pd.concat([p for p in parts if not p.empty], ignore_index=True)
             if any(not p.empty for p in parts) else pd.DataFrame())
    if not fresh.empty:
        # clean the MERGED frame, not just the fresh rows, so bad rows
        # already in the store (e.g. NaN-price bars) are removed too
        prices = _clean(
            pd.concat([prices, _clean(fresh)], ignore_index=True)
            .drop_duplicates(subset=["symbol", "date"], keep="last"))
        write_parquet_atomic(prices, store, index=False)
    if needs_history:
        _save_history_meta(universe_id, meta)
    return prices


PRICE_COLS = ["open", "high", "low", "close"]
SOURCES = ("yfinance", "bhavcopy")


def bhavcopy_adjusted(symbols: set[str] | None = None) -> pd.DataFrame:
    """NSE bhavcopy prices, split/bonus-adjusted from the corporate
    actions store (volume scaled inversely). Empty if no bhavcopy."""
    from . import bhavcopy
    if not config.BHAVCOPY_STORE.exists():
        return pd.DataFrame(columns=["symbol", "date", *PRICE_COLS, "volume"])
    from . import symbol_changes
    bhav = storage.read_parquet(config.BHAVCOPY_STORE)
    # bars are filed under the symbol of the day: TMPV before its
    # rename is TATAMOTORS. Rename first, then filter.
    bhav = symbol_changes.to_current(bhav)
    if symbols is not None:
        bhav = bhav[bhav["symbol"].isin(symbols)]
    acts = bhavcopy.load_corporate_actions()
    out = bhavcopy.apply_adjustments(
        bhav, bhavcopy.build_adjustment_factors(acts))
    # volume scales only with share-count changes (split/bonus), not
    # with demerger/rights price factors
    shares = acts[acts["factor_source"] == "subject"]
    vol = bhavcopy.apply_adjustments(
        bhav, bhavcopy.build_adjustment_factors(shares), adjust_volume=True)
    out["volume"] = vol["volume"].to_numpy()
    return out


def stitch_sources(nse: pd.DataFrame, yahoo: pd.DataFrame,
                   overlap_days: int = 10) -> pd.DataFrame:
    """Per symbol: NSE bars wherever NSE has them; Yahoo bars only for
    dates BEFORE that symbol's first NSE bar, rescaled to NSE's level
    using the median close ratio over the first `overlap_days` shared
    dates (Yahoo folds dividends in, NSE doesn't, so levels differ).
    A symbol with no NSE bars at all is taken from Yahoo unchanged."""
    cols = ["symbol", "date", *PRICE_COLS, "volume"]
    nse = nse[cols]
    yahoo = yahoo[cols]
    first_nse = nse.groupby("symbol")["date"].min()
    parts = [nse]
    for sym, y in yahoo.groupby("symbol"):
        if sym not in first_nse.index:
            parts.append(y)
            continue
        early = y[y["date"] < first_nse[sym]]
        if early.empty:
            continue
        shared = (y.merge(nse[nse["symbol"] == sym], on="date",
                          suffixes=("_y", "_n"))
                  .sort_values("date").head(overlap_days))
        if shared.empty:
            continue   # no way to put them on one level: NSE only
        ratio = float((shared["close_n"] / shared["close_y"]).median())
        early = early.copy()
        early[PRICE_COLS] = early[PRICE_COLS] * ratio
        parts.append(early)
    return (pd.concat(parts, ignore_index=True)
            .sort_values(["symbol", "date"]).reset_index(drop=True))


def load_prices(universe_id: str = DEFAULT_UNIVERSE,
                yahoo: pd.DataFrame | None = None) -> pd.DataFrame:
    """THE price series every indicator panel is built from.

    PRIMARY_SOURCE "yfinance": Yahoo's store with price repairs applied.
    PRIMARY_SOURCE "bhavcopy": NSE bhavcopy (adjusted from NSE corporate
    actions), with repaired Yahoo history stitched in for any dates NSE
    files don't cover. `yahoo`: an already-loaded raw Yahoo frame, to
    avoid reading the store twice."""
    from . import repairs
    source = config.PRIMARY_SOURCE
    if source not in SOURCES:
        raise ValueError(f"PRIMARY_SOURCE must be one of {SOURCES}, "
                         f"got {source!r}")
    if yahoo is None:
        store = config.price_store(universe_id)
        if not store.exists():
            raise FileNotFoundError(
                f"No price store found for universe {universe_id!r}. "
                "Run `python -m screener.cli backfill` first.")
        yahoo = storage.read_parquet(store)
    yahoo = repairs.apply(yahoo, universe_id=universe_id)
    if source == "yfinance":
        return yahoo
    from . import membership
    symbols = set(yahoo["symbol"])
    m = membership.load(universe_id)
    if m is not None:                # former members: NSE has their bars
        symbols |= set(m["symbol"])
    return stitch_sources(bhavcopy_adjusted(symbols), yahoo)


def _valid_bar_symbols(prices: pd.DataFrame, day: pd.Timestamp) -> set[str]:
    rows = prices[prices["date"] == day]
    ok = rows[["open", "high", "low", "close"]].notna().all(axis=1)
    return set(rows.loc[ok, "symbol"])


def fill_latest_gaps(prices: pd.DataFrame, universe: pd.DataFrame,
                     target: pd.Timestamp, bhav: pd.DataFrame | None,
                     universe_id: str = DEFAULT_UNIVERSE
                     ) -> tuple[pd.DataFrame, dict]:
    """Make sure every current member has a priced bar up to `target`
    (the last trading day, taken from the index series).

    Yahoo's batch download sometimes returns the latest day with volume
    but no prices (8 Dec 2026: 191 stocks; 11 Dec 2026: all of them).
    Those rows are dropped by `_clean`, so the store silently stops a day
    early. Remedy, in order: retry the missing tickers once without
    threading; then fill any day still missing from NSE's own bhavcopy
    (raw prices — the same as Yahoo's for the latest bars, which carry no
    later adjustment)."""
    report = {"target": str(target.date()), "missing": 0, "retried": 0,
              "filled_from_nse": 0, "still_missing": []}
    members = list(universe["symbol"])
    ticker_of = dict(zip(universe["symbol"], universe["yf_ticker"]))
    have = _valid_bar_symbols(prices, target)
    missing = [s for s in members if s not in have
               and s in set(prices["symbol"])]   # skip names with no history
    report["missing"] = len(missing)
    if not missing:
        return prices, report

    start = (target - pd.Timedelta(days=7)).date().isoformat()
    retry = _download_chunk([ticker_of[s] for s in missing], start,
                            threads=False)
    if not retry.empty:
        retry = _clean(retry)
        report["retried"] = len(_valid_bar_symbols(retry, target))
        prices = _clean(pd.concat([prices, retry], ignore_index=True)
                        .drop_duplicates(subset=["symbol", "date"], keep="last"))
        missing = [s for s in missing
                   if s not in _valid_bar_symbols(prices, target)]

    if missing and bhav is not None and not bhav.empty:
        last = prices.groupby("symbol")["date"].max()
        rows = bhav[bhav["symbol"].isin(missing) & (bhav["date"] <= target)]
        rows = rows[rows["date"] > rows["symbol"].map(last)]
        if not rows.empty:
            fill = _clean(rows[["symbol", "date", "open", "high", "low",
                                "close", "volume"]])
            prices = _clean(pd.concat([prices, fill], ignore_index=True)
                            .drop_duplicates(subset=["symbol", "date"],
                                             keep="first"))
            report["filled_from_nse"] = int(fill["symbol"].nunique())
            missing = [s for s in missing
                       if s not in _valid_bar_symbols(prices, target)]
    report["still_missing"] = missing
    return prices, report


def update_all(universe: pd.DataFrame,
               universe_id: str = DEFAULT_UNIVERSE) -> tuple[pd.DataFrame, dict]:
    """The full refresh both `cli update` and the web UI's update button
    run: NSE bhavcopy (non-fatal if NSE is unreachable), the index series,
    prices, then gap-filling to the index's last trading day. Returns the
    price store and a report for the user."""
    from . import bhavcopy, symbol_changes
    symbol_changes.fetch()          # weekly refresh of NSE renames, never fatal
    bhav = None
    bhav_error = None
    try:
        bhav = bhavcopy.update_bhavcopy_store()
    except Exception as exc:  # noqa: BLE001 — Yahoo data still updates
        bhav_error = str(exc)
        if config.BHAVCOPY_STORE.exists():
            bhav = storage.read_parquet(config.BHAVCOPY_STORE)
    if config.CORP_ACTIONS_STORE.exists():
        # new splits/bonuses/demergers: NSE prices are adjusted from these
        try:
            today = dt.date.today()
            bhavcopy.update_corporate_actions(today - dt.timedelta(days=30),
                                              today + dt.timedelta(days=30))
            if config.PRIMARY_SOURCE == "bhavcopy":
                from . import repairs
                yh = config.price_store(universe_id)
                if yh.exists():
                    bhavcopy.refresh_implied_factors(repairs.apply(
                        storage.read_parquet(yh), universe_id=universe_id))
        except Exception as exc:  # noqa: BLE001
            print(f"[corporate-actions] update failed ({exc})", file=sys.stderr)
    bench = fetch_benchmark(universe_id=universe_id)
    if config.INDEX_CLOSES_STORE.exists() and bhav is not None:
        from . import index_history
        try:                         # new days' index files; never fatal
            recent = sorted(bhav["date"].dt.date.unique())[-15:]
            index_history.backfill(days=recent, progress=lambda m: None)
        except Exception as exc:  # noqa: BLE001
            print(f"[index] update failed ({exc})", file=sys.stderr)
    if universe_id == "nifty500":
        from . import membership
        msg = membership.refresh(set(universe["symbol"]), universe_id)
        if msg:
            print(f"[membership] {msg}", file=sys.stderr)
        from . import events
        try:                         # NSE filings, deals, insider trades
            rep = events.refresh(days_back=config.EVENTS_DAYS_BACK)
            bad = {k: v for k, v in rep.items()
                   if isinstance(v, str) and v.startswith("error")}
            if bad:
                print(f"[events] some sources failed: {bad}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            print(f"[events] refresh failed ({exc})", file=sys.stderr)
        if config.fno_list_file().exists():   # pairs fetches it on first use
            from . import universe as universe_mod
            try:                     # weekly; F&O stocks and lots change
                universe_mod.fetch_fno_eligible(max_age_days=7)
            except Exception as exc:  # noqa: BLE001
                print(f"[fno] refresh failed ({exc})", file=sys.stderr)
    if _nse_only(universe_id, bhav):
        prices, report = extend_from_bhavcopy(universe, universe_id, bhav)
        report["bhavcopy_error"] = bhav_error
        return prices, report
    prices = incremental_update(universe, universe_id=universe_id)
    target = max(pd.Timestamp(bench.index.max()), prices["date"].max())
    filled, report = fill_latest_gaps(prices, universe, target, bhav,
                                      universe_id)
    if len(filled) != len(prices) or not filled.equals(prices):
        write_parquet_atomic(filled, config.price_store(universe_id),
                             index=False)
    report["bhavcopy_error"] = bhav_error
    report["as_of"] = str(filled["date"].max().date())
    return filled, report


def _nse_only(universe_id: str, bhav: pd.DataFrame | None) -> bool:
    """NSE Full and the ETF universe update from NSE's own daily files.

    With PRIMARY_SOURCE "bhavcopy" every price they're screened on already
    comes from the bhavcopy store, which the update refreshes for the
    whole market anyway (all ~3,700 EQ symbols, ETFs included); Yahoo was
    only extending a store whose bars `load_prices` then replaces. So the
    other universes skip ~2,000 Yahoo downloads (slow, rate-limited) and
    the store is extended from NSE instead. Nifty 500 keeps Yahoo for now:
    it's the reference the repairs and checks were built against."""
    return (config.PRIMARY_SOURCE == "bhavcopy" and universe_id != DEFAULT_UNIVERSE
            and bhav is not None and not bhav.empty
            and config.price_store(universe_id).exists())


def extend_from_bhavcopy(universe: pd.DataFrame, universe_id: str,
                         bhav: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Append NSE bars newer than each symbol's last stored bar, for every
    current member (new listings get their whole NSE history). Raw NSE
    prices: `load_prices` applies corporate actions to the bhavcopy series
    the panels are built from, so these rows only carry the symbol list
    and dates forward (staleness, data version, as-of)."""
    store = config.price_store(universe_id)
    prices = storage.read_parquet(store)
    members = set(universe["symbol"])
    last = prices.groupby("symbol")["date"].max()
    rows = bhav[bhav["symbol"].isin(members)]
    floor = rows["symbol"].map(last)
    rows = rows[floor.isna() | (rows["date"] > floor)]
    added = new_symbols = 0
    if not rows.empty:
        cols = ["symbol", "date", "open", "high", "low", "close", "volume"]
        fill = _clean(rows[cols])
        added = len(fill)
        new_symbols = len(set(fill["symbol"]) - set(last.index))
        prices = _clean(pd.concat([prices, fill], ignore_index=True)
                        .drop_duplicates(subset=["symbol", "date"], keep="first"))
        write_parquet_atomic(prices, store, index=False)
    latest = prices["date"].max()
    now_last = prices.groupby("symbol")["date"].max()
    now_last = now_last[now_last.index.isin(members)]
    behind = sorted(now_last.index[now_last < latest])
    return prices, {"target": str(latest.date()), "as_of": str(latest.date()),
                    "source": "nse", "rows_added": added, "new_symbols": new_symbols,
                    "missing": 0, "retried": 0, "filled_from_nse": 0,
                    "still_missing": [], "behind": behind}


def describe_update(report: dict) -> str:
    """One line for the CLI / UI toast."""
    msg = f"prices through {report['as_of']}"
    if report.get("source") == "nse":
        msg += f" from NSE's daily files ({report['rows_added']} new bars"
        if report.get("new_symbols"):
            msg += f", {report['new_symbols']} new listings"
        msg += ")"
        if report.get("behind"):
            msg += (f"; {len(report['behind'])} not traded on the latest day "
                    f"(e.g. {', '.join(report['behind'][:5])}: suspended or illiquid?)")
    if report["missing"]:
        msg += (f"; Yahoo returned no prices for {report['missing']} "
                f"stock(s) on {report['target']}")
        if report["retried"]:
            msg += f", {report['retried']} recovered on retry"
        if report["filled_from_nse"]:
            msg += f", {report['filled_from_nse']} filled from NSE bhavcopy"
        if report["still_missing"]:
            msg += (f", {len(report['still_missing'])} still missing "
                    f"(e.g. {', '.join(report['still_missing'][:5])})")
    if report.get("bhavcopy_error"):
        msg += f"; NSE bhavcopy unavailable ({report['bhavcopy_error'][:80]})"
    return msg


def _clean(prices: pd.DataFrame) -> pd.DataFrame:
    p = prices.copy()
    p["date"] = pd.to_datetime(p["date"]).dt.tz_localize(None).dt.normalize()
    # Drop impossible bars (data glitches: zero/negative price, high < low)
    # and bars with ANY missing price: yfinance can return a row with
    # volume but NaN OHLC (seen 2026-12-08 for 191 symbols), and a NaN
    # latest bar makes every condition fail closed for that stock
    ohlc = p[["open", "high", "low", "close"]]
    bad = (
        ohlc.isna().any(axis=1)
        | (ohlc <= 0).any(axis=1)
        | (p["high"] < p["low"])
    )
    return p.loc[~bad].sort_values(["symbol", "date"]).reset_index(drop=True)


def staleness(latest: pd.Timestamp) -> tuple[int, bool]:
    """(calendar days since the latest bar, whether that exceeds
    MAX_STALENESS_DAYS). The web UI reports this instead of raising —
    a week away must not take the whole dashboard down."""
    age = (pd.Timestamp.today().normalize() - latest).days
    return age, age > config.MAX_STALENESS_DAYS


def _assert_fresh_date(latest: pd.Timestamp) -> pd.Timestamp:
    age, stale = staleness(latest)
    if stale:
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
    write_parquet_atomic(close.to_frame(), config.benchmark_store(universe_id))
    return close


def benchmark_label() -> str:
    """What `load_benchmark` returns, in words (for reports and the UI)."""
    from . import index_history
    if index_history.benchmark_series(config.BENCHMARK_INDEX,
                                      total=False) is None:
        return "Nifty 50 (Yahoo)"
    kind = ("price index" if config.PRIMARY_SOURCE == "bhavcopy"
            else "with dividends reinvested")
    return f"{config.BENCHMARK_INDEX.title()} ({kind})"


def load_benchmark(universe_id: str = DEFAULT_UNIVERSE) -> pd.Series | None:
    """NSE index (config.BENCHMARK_INDEX) if stored — with dividends when
    prices come from Yahoo, price-only with NSE prices — else the Yahoo
    Nifty 50 series."""
    from . import index_history
    s = index_history.benchmark_series(
        config.BENCHMARK_INDEX, total=config.PRIMARY_SOURCE != "bhavcopy")
    if s is not None and len(s) > 1:
        return s
    store = config.benchmark_store(universe_id)
    if store.exists():
        return storage.read_parquet(store)["nifty_close"]
    return None


def fetch_split_actions(universe_rows: pd.DataFrame
                        ) -> dict[str, pd.Series] | None:
    """Split/bonus history on record (yfinance `splits`: new shares per
    old, e.g. 2.0 for a 1:1 bonus, 1.25 for 1:4), per symbol, indexed by
    ex-date. None if the lookup fails outright (offline/throttled) so
    callers can tell "nothing on record" from "couldn't check"."""
    import yfinance as yf
    out: dict[str, pd.Series] = {}
    try:
        for sym, ticker in zip(universe_rows["symbol"],
                               universe_rows["yf_ticker"]):
            s = yf.Ticker(ticker).splits
            if s is not None and len(s):
                s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
            out[sym] = s if s is not None else pd.Series(dtype=float)
    except Exception as exc:  # noqa: BLE001 — verify must still run offline
        print(f"[verify] split history unavailable ({exc})", file=sys.stderr)
        return None
    if len(out) >= 5 and all(len(v) == 0 for v in out.values()):
        # yfinance sometimes fails silently with empty results; dozens of
        # ratio-like drops with not one split on record means "couldn't
        # check", not "all clear"
        print("[verify] split history came back empty for every symbol — "
              "treating as unavailable", file=sys.stderr)
        return None
    return out


def refetch_symbols(universe_rows: pd.DataFrame,
                    universe_id: str = DEFAULT_UNIVERSE) -> pd.DataFrame:
    """Re-download full history for some symbols and REPLACE their rows
    (the remedy for an unadjusted split/bonus). Downloads first and only
    touches the store once data for every requested symbol is in hand —
    the old `refetch` deleted the symbol before downloading, so a
    throttled download left it with ~10 days of history."""
    fresh = _download_chunk(universe_rows["yf_ticker"].tolist(),
                            _history_start().isoformat())
    fresh = _clean(fresh) if not fresh.empty else fresh
    wanted = set(universe_rows["symbol"])
    got = set(fresh["symbol"]) if not fresh.empty else set()
    if wanted - got:
        raise RuntimeError(
            f"refetch: no data returned for {sorted(wanted - got)}; "
            "store left unchanged")
    store = config.price_store(universe_id)
    prices = storage.read_parquet(store)
    merged = (pd.concat([prices[~prices["symbol"].isin(wanted)], fresh],
                        ignore_index=True)
              .sort_values(["symbol", "date"]).reset_index(drop=True))
    write_parquet_atomic(merged, store, index=False)
    return fresh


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
    prices = storage.read_parquet(store)
    merged = (pd.concat([prices, fresh], ignore_index=True)
              .drop_duplicates(subset=["symbol", "date"], keep="last")
              .sort_values(["symbol", "date"]).reset_index(drop=True))
    write_parquet_atomic(merged, store, index=False)
    return fresh
