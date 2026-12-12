"""NSE bhavcopy ingestion — data layer v2 (ROADMAP Item 3).

Runs side-by-side with the existing yfinance-backed store
(`data_ingest.py`); nothing in the evaluator/webapp/cli reads from here
yet. Cutover only happens after ~2 weeks of side-by-side evidence (the
`verify` cross-source consistency check) — see TECHNICAL_DESIGN.md §4a.

Two NSE sources:

1. `sec_bhavdata_full_DDMMYYYY.csv` — the daily "full bhavcopy with
   delivery" file. One file has OHLCV *and* delivery % together for
   every series; we filter to SERIES == "EQ". Confirmed URL and schema
   by fetching a live file (2026-07-03): SYMBOL, SERIES, DATE1,
   PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE,
   CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES,
   DELIV_QTY, DELIV_PER.
2. The corporate-actions API (`/api/corporates-corporateActions`) —
   requires a cookie warm-up GET first (NSE's anti-bot layer); the
   warm-up itself may return 403 yet still set the cookies the
   subsequent API call needs, so its status is not checked.

Prices from both files are **unadjusted** (raw as-traded) — adjustment
for splits/bonuses only (never dividends, documented divergence from
yfinance's `auto_adjust` convention) happens via `adjustment_factors`
below, applied on read.
"""
from __future__ import annotations

import datetime as dt
import io
import re
import sys
import time

import numpy as np
import pandas as pd
import requests

from . import config

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/csv,*/*",
    "Referer": "https://www.nseindia.com/",
}
MAX_RETRIES = 3


def _bhav_url(d: dt.date) -> str:
    return (f"https://nsearchives.nseindia.com/products/content/"
            f"sec_bhavdata_full_{d.strftime('%d%m%Y')}.csv")


# Series kept, in priority order when one symbol trades in several on a
# day. EQ = normal equity; BE/BZ = trade-for-trade (a stock moved there
# drops out of an EQ-only file — STLTECH, Dec 2026); RR = REITs (BIRET,
# EMBASSY are Nifty 500 members); IV = InvITs.
SERIES_PRIORITY = ("EQ", "BE", "BZ", "RR", "IV")
_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP",
           "OCT", "NOV", "DEC")


def _legacy_url(d: dt.date) -> str:
    """Pre-July-2024 'CM - Bhavcopy' archive (zipped CSV, no delivery %)."""
    mon = _MONTHS[d.month - 1]
    return (f"https://nsearchives.nseindia.com/content/historical/EQUITIES/"
            f"{d.year}/{mon}/cm{d.day:02d}{mon}{d.year}bhav.csv.zip")


def _looks_like_file(resp, url: str) -> bool:
    """NSE sometimes answers 200 with an HTML 'access denied' / rate-limit
    page instead of the file (seen 2026-12-12 after ~200 quick fetches)."""
    if url.endswith(".zip"):
        return resp.content[:2] == b"PK"
    # for some days (seen: 2022-08-08) NSE serves the "csv" as an .xlsx
    return (_is_xlsx(getattr(resp, "content", b""))
            or resp.text.lstrip().upper().startswith("SYMBOL"))


def _is_xlsx(content) -> bool:
    # a CSV never starts with the zip magic; an .xlsx always does
    return isinstance(content, bytes) and content[:2] == b"PK"


def _xlsx_to_text(content: bytes) -> str | None:
    """CSV text from an .xlsx reply, or None when openpyxl isn't
    installed (the caller then uses the legacy archive for that day)."""
    try:
        raw = pd.read_excel(io.BytesIO(content))
    except ImportError:
        return None
    return raw.to_csv(index=False)


def _get(url: str, d: dt.date):
    """GET with retries and backoff; None on 404 (no file for that date).
    A reply that isn't the expected file counts as a failed attempt."""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=30)
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            if not _looks_like_file(resp, url):
                snippet = resp.text[:80].replace("\n", " ")
                raise ValueError(f"not a bhavcopy file (got: {snippet!r})")
            return resp
        except Exception as exc:  # noqa: BLE001
            if attempt == MAX_RETRIES:
                raise RuntimeError(
                    f"bhavcopy fetch failed for {d}: {exc}") from exc
            wait = 15 * attempt
            print(f"[bhavcopy] {d} fetch failed ({exc}); retry in {wait}s",
                  file=sys.stderr)
            time.sleep(wait)
    return None


def _finish(out: pd.DataFrame) -> pd.DataFrame | None:
    """Keep wanted series, one row per symbol (highest-priority series),
    drop impossible bars."""
    out = out[out["series"].isin(SERIES_PRIORITY)].copy()
    if out.empty:
        return None
    rank = {s: i for i, s in enumerate(SERIES_PRIORITY)}
    out["_rank"] = out["series"].map(rank)
    out = (out.sort_values(["symbol", "_rank"])
           .drop_duplicates("symbol", keep="first").drop(columns="_rank"))
    bad = (out[["open", "high", "low", "close"]] <= 0).any(axis=1) \
        | (out["high"] < out["low"])
    return out.loc[~bad].reset_index(drop=True)


def _parse_full(text: str) -> pd.DataFrame | None:
    raw = pd.read_csv(io.StringIO(text))
    raw.columns = [c.strip() for c in raw.columns]
    # NSE's CSV has a stray leading space after every comma
    for col in ("SYMBOL", "SERIES", "DATE1"):
        raw[col] = raw[col].astype(str).str.strip()
    return _finish(pd.DataFrame({
        "symbol": raw["SYMBOL"],
        "series": raw["SERIES"],
        "date": pd.to_datetime(raw["DATE1"], format="%d-%b-%Y"),
        "open": pd.to_numeric(raw["OPEN_PRICE"], errors="coerce"),
        "high": pd.to_numeric(raw["HIGH_PRICE"], errors="coerce"),
        "low": pd.to_numeric(raw["LOW_PRICE"], errors="coerce"),
        "close": pd.to_numeric(raw["CLOSE_PRICE"], errors="coerce"),
        "volume": pd.to_numeric(raw["TTL_TRD_QNTY"], errors="coerce"),
        "delivery_pct": pd.to_numeric(raw["DELIV_PER"], errors="coerce"),
    }))


def _parse_legacy(content: bytes) -> pd.DataFrame | None:
    import zipfile
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        raw = pd.read_csv(zf.open(name))
    raw.columns = [c.strip() for c in raw.columns]
    for col in ("SYMBOL", "SERIES", "TIMESTAMP"):
        raw[col] = raw[col].astype(str).str.strip()
    return _finish(pd.DataFrame({
        "symbol": raw["SYMBOL"],
        "series": raw["SERIES"],
        "date": pd.to_datetime(raw["TIMESTAMP"], format="%d-%b-%Y"),
        "open": pd.to_numeric(raw["OPEN"], errors="coerce"),
        "high": pd.to_numeric(raw["HIGH"], errors="coerce"),
        "low": pd.to_numeric(raw["LOW"], errors="coerce"),
        "close": pd.to_numeric(raw["CLOSE"], errors="coerce"),
        "volume": pd.to_numeric(raw["TOTTRDQTY"], errors="coerce"),
        "delivery_pct": float("nan"),   # not in this file
    }))


def fetch_day(d: dt.date, legacy_fallback: bool = True
              ) -> pd.DataFrame | None:
    """One day's OHLCV (+ delivery % where available), unadjusted, for
    the series in SERIES_PRIORITY. Tries the current full bhavcopy, then
    (for older dates) the pre-July-2024 archive. `None` if NSE has
    neither file for that date (weekend/holiday — not an error)."""
    resp = _get(_bhav_url(d), d)
    if resp is not None:
        if not _is_xlsx(getattr(resp, "content", b"")):
            return _parse_full(resp.text)
        text = _xlsx_to_text(resp.content)
        if text is not None:
            return _parse_full(text)
        print(f"[bhavcopy] {d}: NSE sent Excel and openpyxl isn't "
              "installed; using the archive file (no delivery %)",
              file=sys.stderr)
    if legacy_fallback:
        resp = _get(_legacy_url(d), d)
        if resp is not None:
            return _parse_legacy(resp.content)
    return None


def _save_store(store: pd.DataFrame) -> None:
    from .data_ingest import write_parquet_atomic
    write_parquet_atomic(
        store.drop_duplicates(subset=["symbol", "date"], keep="last")
        .sort_values(["symbol", "date"]).reset_index(drop=True),
        config.BHAVCOPY_STORE, index=False)


def backfill_bhavcopy(start: dt.date, end: dt.date | None = None,
                      checkpoint_every: int = 50, pause: float = 1.0,
                      progress=print) -> dict:
    """Fetch every day in [start, end] not already in the store,
    saving every `checkpoint_every` fetched days, so an interrupted run
    resumes where it stopped. Returns a coverage report."""
    end = end or dt.date.today() - dt.timedelta(days=1)
    store = (pd.read_parquet(config.BHAVCOPY_STORE)
             if config.BHAVCOPY_STORE.exists() else pd.DataFrame())
    have = set(store["date"].dt.date) if not store.empty else set()
    days = [start + dt.timedelta(days=i)
            for i in range((end - start).days + 1)]
    # weekends too: NSE holds special sessions on them (the Diwali
    # Muhurat session fell on Sunday 8 Nov 2026); a weekend 404 is cheap
    skip = have | _load_no_session()
    todo = [d for d in days if d not in skip]
    report = {"requested": len(todo), "fetched": 0, "no_file": [],
              "legacy": 0, "failed": [], "stopped_early": False,
              "other_day": 0, "no_session": []}
    frames, since_save, fails_in_row = [], 0, 0
    try:
        report = _backfill_loop(todo, report, frames, since_save,
                                fails_in_row, store, checkpoint_every,
                                pause, progress)
    finally:
        # always keep what was fetched — Ctrl+C, a crash, or a stop
        _save_no_session(report["no_session"])
        if frames:
            # start from the latest checkpoint on disk, not the store as
            # it was before the run, or saved checkpoints would be lost
            latest = (pd.read_parquet(config.BHAVCOPY_STORE)
                      if config.BHAVCOPY_STORE.exists() else store)
            _save_store(pd.concat([latest, *frames], ignore_index=True))
    return report


MAX_FAILS_IN_ROW = 5   # NSE is throttling: stop and let the user re-run
NO_SESSION_SETTLE_DAYS = 3   # recent empty days may still get a file


def _load_no_session() -> set[dt.date]:
    import json
    path = config.BHAVCOPY_NO_SESSION
    if not path.exists():
        return set()
    try:
        return {dt.date.fromisoformat(x) for x in json.loads(path.read_text())}
    except (ValueError, TypeError):
        return set()


def _save_no_session(new: list[str]) -> None:
    import json
    if not new:
        return
    cutoff = dt.date.today() - dt.timedelta(days=NO_SESSION_SETTLE_DAYS)
    keep = {d for d in (_load_no_session()
                        | {dt.date.fromisoformat(x) for x in new})
            if d <= cutoff}
    path = config.BHAVCOPY_NO_SESSION
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(str(d) for d in keep)))
    tmp.replace(path)


def _backfill_loop(todo, report, frames, since_save, fails_in_row, store,
                   checkpoint_every, pause, progress) -> dict:
    for n, d in enumerate(todo, 1):
        try:
            df = fetch_day(d)
            fails_in_row = 0
        except RuntimeError as exc:
            report["failed"].append(str(d))
            progress(f"[bhavcopy] {d}: {exc}")
            fails_in_row += 1
            if fails_in_row >= MAX_FAILS_IN_ROW:
                report["stopped_early"] = True
                progress(f"[bhavcopy] {fails_in_row} failures in a row — NSE "
                         "is probably throttling. Progress is saved; wait "
                         "10-15 minutes and run the same command again.")
                return report
            time.sleep(pause * 10)
            continue
        if df is not None and d not in set(df["date"].dt.date):
            # NSE answers many weekend/holiday dates with the previous
            # session's file; that is not a session of its own
            report["other_day"] += 1
            df = None
            time.sleep(pause)
        if df is None:
            report["no_session"].append(str(d))
            if d.weekday() < 5:
                report["no_file"].append(str(d))
            continue     # no pause after a 404
        else:
            report["fetched"] += 1
            if df["delivery_pct"].isna().all():
                report["legacy"] += 1
            frames.append(df)
            since_save += 1
        if since_save >= checkpoint_every:
            store = pd.concat([store, *frames], ignore_index=True)
            _save_store(store)
            frames.clear()
            since_save = 0
            progress(f"[bhavcopy] {n}/{len(todo)} days checked, "
                     f"{report['fetched']} files saved")
        time.sleep(pause)
    return report


def probe(years: int = 5) -> list[tuple[str, str]]:
    """One mid-year weekday per year back to `years` ago: which NSE
    source serves it ('full', 'legacy', 'none')."""
    out = []
    today = dt.date.today()
    for y in range(today.year - years, today.year + 1):
        d = dt.date(y, 6, 12)
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
        if d >= today:
            continue
        try:
            src = ("full" if _get(_bhav_url(d), d) is not None else
                   "legacy" if _get(_legacy_url(d), d) is not None else "none")
        except RuntimeError as exc:
            src = f"error: {exc}"
        out.append((str(d), src))
    return out


def update_bhavcopy_store() -> pd.DataFrame:
    """Fetch any missing business days since the store's last date (or
    the last 10 calendar days on first run) and append. A 404 (weekend
    or holiday) is skipped, not treated as a failure — NSE's calendar is
    the source of truth, not a hardcoded holiday list."""
    if config.BHAVCOPY_STORE.exists():
        store = pd.read_parquet(config.BHAVCOPY_STORE)
        start = store["date"].max().date() + dt.timedelta(days=1)
    else:
        store = pd.DataFrame(columns=[
            "symbol", "date", "open", "high", "low", "close", "volume",
            "delivery_pct"])
        start = dt.date.today() - dt.timedelta(days=10)

    today = dt.date.today()
    frames = []
    d = start
    while d < today:
        day_df = fetch_day(d)
        if day_df is not None:
            frames.append(day_df)
        d += dt.timedelta(days=1)
        time.sleep(1)  # be polite to NSE

    if frames:
        store = pd.concat([store, *frames], ignore_index=True)
        _save_store(store)
        store = pd.read_parquet(config.BHAVCOPY_STORE)
    return store


# ---------------------------------------------------------------- corp actions
CORP_ACTIONS_URL = "https://www.nseindia.com/api/corporates-corporateActions"

# Regexes built from real NSE subject-line text (fetched 2026-07-05,
# Jan 2024-Jul 2026 window), not guessed formats:
#   "Bonus 3:1"                                              (X new : Y held)
#   "Face Value Split (Sub-Division) - From Rs10/- Per Share
#    To Re 1/- Per Share"
# also "Bonus- 1:2" (AJANTPHARM 2022-06-22)
_BONUS_RE = re.compile(r"\bbonus[\s\-:]*(\d+)\s*:\s*(\d+)", re.I)
_FACE_VALUE_RE = re.compile(
    r"from\s+r[se]\.?\s*(\d+(?:\.\d+)?)\s*/?-?\s*per\s+share\s+to\s+"
    r"r[se]\.?\s*(\d+(?:\.\d+)?)\s*/?-?\s*per\s+share", re.I)


def parse_adjustment_factor(subject: str) -> float | None:
    """Multiplicative price-adjustment factor implied by a corporate
    action's free-text `subject` line: pre-action prices are multiplied
    by this factor so the series is continuous across the action.
    Returns `None` for anything that isn't a confidently-recognised
    split or bonus — dividends, AGM notices, etc. must never produce a
    factor (fail loud / don't guess, per the project's core principle),
    and so must a split/bonus phrasing NSE describes in a way these two
    patterns don't cover; such rows should be logged and reviewed, not
    silently skipped."""
    s = subject.strip()
    m = _FACE_VALUE_RE.search(s)
    if m:
        old, new = float(m.group(1)), float(m.group(2))
        return round(new / old, 6) if old > 0 else None
    m = _BONUS_RE.search(s)
    if m:
        new_shares, held = int(m.group(1)), int(m.group(2))
        total = new_shares + held
        return round(held / total, 6) if total > 0 else None
    return None


def fetch_corporate_actions(from_date: dt.date, to_date: dt.date
                            ) -> pd.DataFrame:
    """Raw corporate-actions rows (symbol, exDate, subject, ...) for the
    date range. Splits/bonuses only are relevant here; dividends and
    other entries pass through with `factor = NaN` (see
    `parse_adjustment_factor`) rather than being filtered out, so the
    full record is auditable."""
    session = requests.Session()
    try:
        session.get("https://www.nseindia.com", headers=_HEADERS,
                    timeout=20)
    except Exception:  # noqa: BLE001
        pass  # best-effort cookie warm-up; NSE may 403 this yet still
              # set the cookies the API call below needs
    resp = session.get(
        CORP_ACTIONS_URL,
        headers={**_HEADERS, "Accept": "application/json"},
        params={"index": "equities",
                "from_date": from_date.strftime("%d-%m-%Y"),
                "to_date": to_date.strftime("%d-%m-%Y")},
        timeout=30)
    resp.raise_for_status()
    df = pd.DataFrame(resp.json())
    if df.empty:
        return df
    df["ex_date"] = pd.to_datetime(df["exDate"], format="%d-%b-%Y",
                                   errors="coerce")
    df["factor"] = df["subject"].map(parse_adjustment_factor)
    return df[["symbol", "ex_date", "subject", "series", "factor"]]


_REVIEW_RE = re.compile(r"split|sub-?division|bonus|demerger|spin.?off|"
                        r"scheme of arrangement|consolidation", re.I)


def update_corporate_actions(from_date: dt.date, to_date: dt.date | None = None,
                             chunk_days: int = 90, pause: float = 1.0
                             ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fetch NSE corporate actions for [from_date, to_date] in chunks
    (the API is happier with short ranges), merge into
    CORP_ACTIONS_STORE, and return (store, needs_review). `needs_review`
    = split/bonus/demerger-like subjects that produced no factor: a
    phrasing the parser doesn't know, or a demerger (no price ratio in
    the subject) — these must be decided by hand, never guessed."""
    to_date = to_date or dt.date.today()
    frames = []
    d = from_date
    while d <= to_date:
        e = min(d + dt.timedelta(days=chunk_days - 1), to_date)
        df = fetch_corporate_actions(d, e)
        if not df.empty:
            frames.append(df)
        d = e + dt.timedelta(days=1)
        time.sleep(pause)
    store = (pd.read_parquet(config.CORP_ACTIONS_STORE)
             if config.CORP_ACTIONS_STORE.exists() else pd.DataFrame())
    if frames:
        store = (pd.concat([store, *frames], ignore_index=True)
                 .drop_duplicates(subset=["symbol", "ex_date", "subject"],
                                  keep="last")
                 .sort_values(["symbol", "ex_date"]).reset_index(drop=True))
        from .data_ingest import write_parquet_atomic
        write_parquet_atomic(store, config.CORP_ACTIONS_STORE, index=False)
    return store, needs_review(store)


def needs_review(actions: pd.DataFrame) -> pd.DataFrame:
    if actions.empty:
        return actions
    m = actions["factor"].isna() & actions["subject"].astype(str).str.contains(
        _REVIEW_RE)
    if "factor_source" in actions.columns:
        done = set(zip(*actions.loc[actions["factor"].notna(),
                                    ["symbol", "ex_date"]].T.values))
        m &= np.array([(s, d) not in done for s, d in
                       zip(actions["symbol"], actions["ex_date"])], dtype=bool)
    return actions.loc[m, ["symbol", "ex_date", "subject"]].reset_index(drop=True)


def load_corporate_actions(with_implied: bool = True) -> pd.DataFrame:
    """The NSE actions store. `factor_source` says where each factor came
    from: 'subject' (parsed split/bonus ratio) or 'implied' (demerger /
    rights factor from ex-day closes, see `implied_factors`)."""
    if not config.CORP_ACTIONS_STORE.exists():
        return pd.DataFrame(columns=["symbol", "ex_date", "subject",
                                     "series", "factor", "factor_source"])
    acts = pd.read_parquet(config.CORP_ACTIONS_STORE)
    # re-parse: the parser improves (e.g. "Bonus- 1:2") without refetching
    acts["factor"] = acts["subject"].astype(str).map(parse_adjustment_factor)
    acts["factor_source"] = np.where(acts["factor"].notna(), "subject", None)
    if with_implied and config.IMPLIED_FACTORS_STORE.exists():
        imp = pd.read_parquet(config.IMPLIED_FACTORS_STORE)[
            ["symbol", "ex_date", "subject", "implied_factor"]]
        acts = acts.merge(imp, on=["symbol", "ex_date", "subject"],
                          how="left")
        use = acts["factor"].isna() & acts["implied_factor"].notna()
        acts.loc[use, "factor"] = acts.loc[use, "implied_factor"]
        acts.loc[use, "factor_source"] = "implied"
        acts = acts.drop(columns="implied_factor")
    man = load_manual_factors()
    if not man.empty:
        acts = _apply_manual(acts, man)
    return acts


# ---------------------------------------------------------------- manual
def load_manual_factors() -> pd.DataFrame:
    """Hand-set factors: [{symbol, ex_date, factor, note, set_on}]."""
    import json
    cols = ["symbol", "ex_date", "factor", "note", "set_on"]
    path = config.MANUAL_FACTORS_FILE
    if not path.exists():
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(json.loads(path.read_text()), columns=cols)
    df["ex_date"] = pd.to_datetime(df["ex_date"])
    return df


def _write_manual(df: pd.DataFrame) -> None:
    import json
    out = df.assign(ex_date=df["ex_date"].dt.strftime("%Y-%m-%d"))
    path = config.MANUAL_FACTORS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out.sort_values(["symbol", "ex_date"])
                              .to_dict("records"), indent=1))
    tmp.replace(path)


def set_manual_factor(symbol: str, ex_date, factor: float,
                      note: str = "") -> None:
    """Price factor for (symbol, ex_date): bars before ex_date are
    multiplied by it. For a demerger, the parent's share of the
    pre-demerger cost (NSE/the company publish the cost-of-acquisition
    split, e.g. 35.1% -> 0.351). Replaces any earlier manual entry."""
    if not 0 < float(factor) <= 50:
        raise ValueError(f"factor must be in (0, 50], got {factor}")
    ex = pd.Timestamp(ex_date).normalize()
    df = load_manual_factors()
    df = df[~((df["symbol"] == symbol) & (df["ex_date"] == ex))]
    row = pd.DataFrame([{"symbol": symbol, "ex_date": ex,
                         "factor": round(float(factor), 6), "note": note,
                         "set_on": dt.date.today().isoformat()}])
    _write_manual(pd.concat([df, row], ignore_index=True)
                  if not df.empty else row)


def remove_manual_factor(symbol: str, ex_date) -> bool:
    ex = pd.Timestamp(ex_date).normalize()
    df = load_manual_factors()
    keep = df[~((df["symbol"] == symbol) & (df["ex_date"] == ex))]
    if len(keep) == len(df):
        return False
    _write_manual(keep)
    return True


def _apply_manual(acts: pd.DataFrame, man: pd.DataFrame) -> pd.DataFrame:
    """Manual factors override parsed/implied ones on the same
    (symbol, ex_date); one with no NSE action on that date is added as
    its own row. Only one factor per (symbol, ex_date) survives."""
    acts = acts.copy()
    key = list(zip(man["symbol"], man["ex_date"]))
    hit = pd.Series([(s, d) in set(key) for s, d in
                     zip(acts["symbol"], acts["ex_date"])], index=acts.index)
    # the date's adjustment-carrying rows lose their factor...
    acts.loc[hit, "factor"] = np.nan
    acts.loc[hit, "factor_source"] = None
    rows = man.assign(subject="Manual: " + man["note"].fillna("").astype(str),
                      series="EQ", factor_source="manual")[
        ["symbol", "ex_date", "subject", "series", "factor", "factor_source"]]
    # ...and the manual row carries it, so it is counted exactly once
    return pd.concat([acts, rows], ignore_index=True).sort_values(
        ["symbol", "ex_date"]).reset_index(drop=True)


_IMPLIED_RE = re.compile(r"demerger|rights|arrangement|spin.?off", re.I)
IMPLIED_MIN, IMPLIED_NOOP = 0.02, 0.005


def implied_factors(actions: pd.DataFrame, nse_raw: pd.DataFrame,
                    yahoo: pd.DataFrame) -> pd.DataFrame:
    """Price factor for demergers and rights issues, which NSE's
    subject line gives no ratio for: on the ex-date, NSE's unadjusted
    close falls by the value that left the share; Yahoo's adjusted
    series doesn't. factor = (NSE ex-day gross return) / (Yahoo ex-day
    gross return), both over the same two dates. Kept only when it is a
    real reduction (IMPLIED_MIN < f < 1 - IMPLIED_NOOP); anything else
    (f ~ 1: nothing to adjust; f > 1: data problem) gets no factor and
    stays in `needs_review`. Returns one row per action examined."""
    cols = ["symbol", "ex_date", "subject", "implied_factor", "nse_ret",
            "yahoo_ret", "status"]
    acts = actions[actions["factor"].isna()
                   & actions["subject"].astype(str).str.contains(_IMPLIED_RE)
                   ].drop_duplicates(["symbol", "ex_date"])
    if acts.empty:
        return pd.DataFrame(columns=cols)
    n = nse_raw[nse_raw["symbol"].isin(acts["symbol"])][
        ["symbol", "date", "close"]].rename(columns={"close": "cn"})
    y = yahoo[yahoo["symbol"].isin(acts["symbol"])][
        ["symbol", "date", "close"]].rename(columns={"close": "cy"})
    m = n.merge(y, on=["symbol", "date"]).sort_values(["symbol", "date"])
    m["rn"] = m.groupby("symbol")["cn"].pct_change() + 1
    m["ry"] = m.groupby("symbol")["cy"].pct_change() + 1
    out = []
    for _, a in acts.iterrows():
        row = m[(m["symbol"] == a["symbol"]) & (m["date"] == a["ex_date"])]
        rec = {"symbol": a["symbol"], "ex_date": a["ex_date"],
               "subject": a["subject"], "implied_factor": np.nan,
               "nse_ret": np.nan, "yahoo_ret": np.nan}
        if row.empty or row[["rn", "ry"]].isna().any(axis=None):
            rec["status"] = "no prices on ex-date"
        else:
            rn, ry = float(row["rn"].iloc[0]), float(row["ry"].iloc[0])
            f = rn / ry
            rec.update(nse_ret=round(100 * (rn - 1), 2),
                       yahoo_ret=round(100 * (ry - 1), 2))
            if IMPLIED_MIN < f < 1 - IMPLIED_NOOP:
                rec["implied_factor"], rec["status"] = round(f, 6), "applied"
            elif abs(f - 1) <= IMPLIED_NOOP and abs(rn - 1) > 0.10:
                # the sources agree because Yahoo didn't adjust either
                rec["status"] = "both sources unadjusted - decide by hand"
            elif abs(f - 1) <= IMPLIED_NOOP:
                rec["status"] = "no adjustment needed"
            else:
                rec["status"] = f"implausible ({f:.3f}) - check by hand"
        out.append(rec)
    return pd.DataFrame(out, columns=cols)


def save_implied_factors(df: pd.DataFrame) -> None:
    from .data_ingest import write_parquet_atomic
    write_parquet_atomic(df.reset_index(drop=True),
                         config.IMPLIED_FACTORS_STORE, index=False)


def build_adjustment_factors(actions: pd.DataFrame) -> pd.DataFrame:
    """Per-(symbol, ex_date) cumulative adjustment factor: every bar
    strictly before `ex_date` gets multiplied by `factor` (and by every
    earlier action's factor too, since adjustments compound going back
    in time — the same convention yfinance's `auto_adjust` uses).
    Rows with `factor` NaN (unparsed or non-split/bonus) are excluded
    from the adjustment but kept in the raw `actions` table for review."""
    acts = actions.dropna(subset=["factor", "ex_date"]).copy()
    if acts.empty:
        return pd.DataFrame(columns=["symbol", "ex_date", "factor",
                                     "cum_factor"])
    acts = acts.sort_values(["symbol", "ex_date"])
    acts["cum_factor"] = (
        acts.groupby("symbol")["factor"]
        .transform(lambda f: f[::-1].cumprod()[::-1]))
    return acts[["symbol", "ex_date", "factor", "cum_factor"]].reset_index(
        drop=True)


def apply_adjustments(prices: pd.DataFrame, adj: pd.DataFrame,
                      adjust_volume: bool = False) -> pd.DataFrame:
    """Multiply OHLC (not volume, not delivery_pct) by the cumulative
    factor in effect for each bar's date — every bar strictly before an
    action's ex_date is scaled by that action's (and all later actions')
    factor.

    Each action's `date < ex_date` mask is a superset of every *later*
    action's mask (an earlier ex_date is a narrower cutoff), so actions
    must be applied latest-ex_date-first: the broad (small, single-
    action) factor gets written first, then progressively narrower
    masks correctly overwrite their subset with the larger cumulative
    factor. Applying oldest-first would let a later action's broad
    write clobber an earlier action's correct (larger) value."""
    if adj.empty:
        return prices.copy()
    out = prices.copy()
    out["_adj"] = 1.0
    for sym, g in adj.groupby("symbol"):
        mask = out["symbol"] == sym
        if not mask.any():
            continue
        for _, row in g.sort_values("ex_date", ascending=False).iterrows():
            pre = mask & (out["date"] < row["ex_date"])
            out.loc[pre, "_adj"] = row["cum_factor"]
    for col in ("open", "high", "low", "close"):
        out[col] = out[col] * out["_adj"]
    if adjust_volume and "volume" in out.columns:
        # share counts scale the other way: a 1:1 bonus doubles shares,
        # so pre-bonus volume x2 keeps volume ratios and turnover honest
        out["volume"] = out["volume"] / out["_adj"]
    return out.drop(columns="_adj")
