"""Per-universe symbol-list management (ROADMAP Item 15 Phase A).

NSE publishes both the Nifty 500 constituent list (index membership,
carries a sector/industry classification) and the full exchange equity
listing (every EQ-series symbol, no sector data) as CSVs. NSE blocks
naive scrapers, so both are fetched with browser-like headers and
cached to disk. If a live fetch fails (IP block / offline), fall back
to the cached copy and warn rather than fail outright.
"""
from __future__ import annotations

import io
import sys

import pandas as pd
import requests

from . import config, storage
from .universes import DEFAULT_UNIVERSE

NSE_FULL_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
NSE_ETF_URL = "https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv"

# Curated, hand-verified broad domestic equity-index ETFs (ROADMAP
# Item 15 Phase A follow-up). NOT auto-classified from eq_etfseclist.csv's
# `Underlying` column: fetched live 2026-07-10, that column mixes fund
# names into what should be index names for a large share of its ~330
# rows (inconsistent spelling/casing on top of that), too unreliable to
# keyword-classify. Each symbol below was cross-checked against that
# live fetch and tracks a well-known broad domestic index (Nifty 50/100/
# Next 50/Bank/PSU Bank/IT/Infra/Midcap150/Healthcare, or Sensex).
# Deliberately excludes gold/silver/commodity/debt/international-index/
# money-market ETFs — "equity-index ETFs only" per the v1 scope decision.
NSE_ETF_SYMBOLS = frozenset({
    "NIFTYBEES", "NIFTYIETF", "NIFTYETF", "NIFTY1", "NIFTYBETA", "QNIFTY",
    "SETFNIF50", "HDFCNIFTY", "BSLNIFTY", "IVZINNIFTY", "LICNETFN50",
    "NIF100BEES", "NIF100IETF", "LICNFNHGP",
    "BANKBEES", "BANKNIFTY1", "ABSLBANETF", "BNKETFAXIS", "SETFNIFBK",
    "NEXT50", "NEXT50BETA", "NEXT50IETF", "ABSLNN50ET", "SETFNN50",
    "ITBEES", "INFRABEES", "MID150BEES", "MIDCAPIETF",
    "PSUBANK", "PSUBNKBEES", "HEALTHAXIS", "HEALTHIETF",
    "HDFCSENSEX", "LICNETFSEN", "SENSEXBETA", "SENSEXIETF",
})

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/csv,*/*",
    "Referer": "https://www.nseindia.com/",
}


def _fetch_csv(url: str, ufile, timeout: int = 30) -> pd.DataFrame:
    resp = requests.get(url, headers=_HEADERS, timeout=timeout)
    resp.raise_for_status()
    return pd.read_csv(io.StringIO(resp.text))


def _fetch_cap_tier_map(force_refresh: bool) -> dict[str, str]:
    """{symbol: "large"|"mid"|"small"} from NSE's own Nifty 100/Midcap
    150/Smallcap 250 constituent lists (see config.CAP_TIER_URLS for the
    SEBI-circular basis). Each tier's raw CSV is cached separately, same
    offline-fallback convention as every other fetch here — a single
    tier's fetch failing (with a cached copy available) doesn't take
    down the whole map, it just serves that tier's last-known list.
    Symbols not found in any of the three lists get no entry (the
    caller treats that as NaN — fail-safe, not guessed, same posture as
    every other optional classification in this codebase)."""
    tier_map: dict[str, str] = {}
    for tier, url in config.CAP_TIER_URLS.items():
        ufile = config.cap_tier_cache_file(tier)
        if ufile.exists() and not force_refresh:
            raw = pd.read_csv(ufile)
        else:
            try:
                raw = _fetch_csv(url, ufile)
            except Exception as exc:  # noqa: BLE001
                if ufile.exists():
                    print(f"[universe] {tier}-cap list refresh failed "
                         f"({exc}); using cached list", file=sys.stderr)
                    raw = pd.read_csv(ufile)
                else:
                    print(f"[universe] {tier}-cap list fetch failed "
                         f"({exc}) and no cached copy exists; cap_tier "
                         f"will be NaN for this tier", file=sys.stderr)
                    continue
            else:
                raw.columns = [c.strip() for c in raw.columns]
                ufile.parent.mkdir(parents=True, exist_ok=True)
                storage.write_csv_atomic(raw, ufile, index=False)
        raw.columns = [c.strip() for c in raw.columns]
        for sym in raw["Symbol"].astype(str).str.strip():
            tier_map[sym] = tier
    return tier_map


def _fetch_nifty500(force_refresh: bool, ufile) -> pd.DataFrame:
    if ufile.exists() and not force_refresh:
        return pd.read_csv(ufile)
    try:
        raw = _fetch_csv(config.NIFTY500_URL, ufile)
    except Exception as exc:  # noqa: BLE001
        if ufile.exists():
            print(f"[universe] refresh failed ({exc}); using cached list",
                  file=sys.stderr)
            return pd.read_csv(ufile)
        raise RuntimeError(
            "Could not fetch Nifty 500 list and no cached copy exists. "
            "Download ind_nifty500list.csv manually from NSE and place it "
            f"at {ufile}."
        ) from exc

    raw.columns = [c.strip().lower().replace(" ", "_") for c in raw.columns]
    cap_tier_map = _fetch_cap_tier_map(force_refresh)
    symbols = raw["symbol"].str.strip()
    df = pd.DataFrame({
        "symbol": symbols,
        "name": raw["company_name"].str.strip(),
        "industry": raw.get("industry", pd.Series(dtype=str)),
        "cap_tier": symbols.map(cap_tier_map),
    })
    df["yf_ticker"] = df["symbol"] + config.YF_SUFFIX
    ufile.parent.mkdir(parents=True, exist_ok=True)
    storage.write_csv_atomic(df, ufile, index=False)
    return df


def _fetch_nse_full(force_refresh: bool, ufile) -> pd.DataFrame:
    """Every NSE EQ-series symbol (~2,000+), vs. nifty500's ~500. NSE's
    raw listing carries no sector/industry classification (that's an
    index-methodology concept the Nifty 500 CSV has and this one
    doesn't) — `industry` is left empty rather than guessed, same
    NaN-safe handling as any other thin/missing data in this codebase."""
    if ufile.exists() and not force_refresh:
        return pd.read_csv(ufile)
    try:
        raw = _fetch_csv(NSE_FULL_URL, ufile)
    except Exception as exc:  # noqa: BLE001
        if ufile.exists():
            print(f"[universe] refresh failed ({exc}); using cached list",
                  file=sys.stderr)
            return pd.read_csv(ufile)
        raise RuntimeError(
            "Could not fetch the NSE full equity list and no cached copy "
            f"exists. Download EQUITY_L.csv manually from NSE and place "
            f"it at {ufile}."
        ) from exc

    raw.columns = [c.strip() for c in raw.columns]
    raw["SERIES"] = raw["SERIES"].astype(str).str.strip()
    eq = raw[raw["SERIES"] == "EQ"].copy()
    df = pd.DataFrame({
        "symbol": eq["SYMBOL"].astype(str).str.strip(),
        "name": eq["NAME OF COMPANY"].astype(str).str.strip(),
        "industry": pd.Series(dtype=str, index=eq.index),
        "cap_tier": pd.Series(dtype=str, index=eq.index),
    })
    df["yf_ticker"] = df["symbol"] + config.YF_SUFFIX
    ufile.parent.mkdir(parents=True, exist_ok=True)
    storage.write_csv_atomic(df, ufile, index=False)
    return df


def _fetch_nse_etf(force_refresh: bool, ufile) -> pd.DataFrame:
    """The curated NSE_ETF_SYMBOLS list, cross-referenced against a
    live fetch of NSE's ETF listing for current names — the live fetch
    supplies fresh metadata, but the *set* of symbols is the curated
    list, not whatever NSE's Underlying column would classify."""
    if ufile.exists() and not force_refresh:
        return pd.read_csv(ufile)
    try:
        raw = _fetch_csv(NSE_ETF_URL, ufile)
    except Exception as exc:  # noqa: BLE001
        if ufile.exists():
            print(f"[universe] refresh failed ({exc}); using cached list",
                  file=sys.stderr)
            return pd.read_csv(ufile)
        raise RuntimeError(
            "Could not fetch the NSE ETF list and no cached copy exists. "
            f"Download eq_etfseclist.csv manually from NSE and place it "
            f"at {ufile}."
        ) from exc

    raw.columns = [c.strip() for c in raw.columns]
    raw["Symbol"] = raw["Symbol"].astype(str).str.strip()
    sub = raw[raw["Symbol"].isin(NSE_ETF_SYMBOLS)].copy()
    df = pd.DataFrame({
        "symbol": sub["Symbol"],
        "name": sub["SecurityName"].astype(str).str.strip(),
        "industry": pd.Series(dtype=str, index=sub.index),
        "cap_tier": pd.Series(dtype=str, index=sub.index),
    })
    df["yf_ticker"] = df["symbol"] + config.YF_SUFFIX
    ufile.parent.mkdir(parents=True, exist_ok=True)
    storage.write_csv_atomic(df, ufile, index=False)
    return df


_FETCHERS = {
    "nifty500": _fetch_nifty500,
    "nse_full": _fetch_nse_full,
    "nse_etf": _fetch_nse_etf,
}

# ROADMAP Item 21 (pairs discovery) — the short-leg-in-F&O constraint.
# NSE's F&O market-lot file: one row per F&O-eligible underlying (both
# index futures — NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50 as
# of 2026-07-22 — and individual stocks), a lot size per expiry month.
# Confirmed by fetching a live file (2026-07-22): 216 rows, columns
# UNDERLYING/SYMBOL/<expiry months>. The old `archives.nseindia.com`
# host now 301-redirects this exact path to an unrelated circular PDF —
# NSE's archive migrated to `nsearchives.nseindia.com` (the same host
# `bhavcopy.py` already uses) at some point; this is exactly the "NSE
# format/URL changes without notice" hazard already documented as a
# risk in TECHNICAL_DESIGN.md §4a, now confirmed a second time on a
# different NSE archive path.
NSE_FNO_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"


def fetch_fno_eligible(force_refresh: bool = False,
                       max_age_days: float | None = None) -> set[str]:
    """The raw set of F&O-eligible underlying SYMBOLs — includes index
    futures (NIFTY, BANKNIFTY, ...) as well as individual stocks, left
    unfiltered rather than hand-maintaining an index blocklist that
    could go stale: pairs formation only ever tests membership against
    symbols already known to be real nifty500 stocks (from the sector
    candidate-pair step), so an index name in this set is simply never
    looked up and therefore harmless to leave in."""
    ufile = config.fno_list_file()
    if (max_age_days is not None and ufile.exists() and not force_refresh):
        import time as _time
        # NSE adds/drops F&O stocks and revises lot sizes a few times a
        # year; `update` passes max_age_days=7
        force_refresh = (_time.time() - ufile.stat().st_mtime) / 86400 >= max_age_days
    if ufile.exists() and not force_refresh:
        raw = pd.read_csv(ufile)
    else:
        try:
            raw = _fetch_csv(NSE_FNO_URL, ufile)
        except Exception as exc:  # noqa: BLE001
            if ufile.exists():
                print(f"[universe] F&O list refresh failed ({exc}); "
                     "using cached list", file=sys.stderr)
                raw = pd.read_csv(ufile)
            else:
                raise RuntimeError(
                    "Could not fetch the NSE F&O-eligible list and no "
                    f"cached copy exists. Download fo_mktlots.csv "
                    f"manually from NSE and place it at {ufile}."
                ) from exc
        else:
            raw.columns = [c.strip() for c in raw.columns]
            ufile.parent.mkdir(parents=True, exist_ok=True)
            storage.write_csv_atomic(raw, ufile, index=False)
    raw.columns = [c.strip() for c in raw.columns]
    return set(raw["SYMBOL"].astype(str).str.strip())


def fno_lot_sizes() -> dict[str, int]:
    """{SYMBOL: lot size} from the cached F&O market-lot file, taking
    the nearest expiry month that has a lot (the first non-blank month
    column). Empty dict if the file isn't there yet."""
    ufile = config.fno_list_file()
    if not ufile.exists():
        return {}
    raw = pd.read_csv(ufile, dtype=str)
    raw.columns = [c.strip() for c in raw.columns]
    months = [c for c in raw.columns if c not in ("UNDERLYING", "SYMBOL")]
    out = {}
    for _, r in raw.iterrows():
        for m in months:
            v = str(r[m]).strip()
            if v and v.lower() != "nan" and v.isdigit():
                out[str(r["SYMBOL"]).strip()] = int(v)
                break
    return out


def fno_file_date() -> str | None:
    ufile = config.fno_list_file()
    if not ufile.exists():
        return None
    import datetime as _dt
    return _dt.date.fromtimestamp(ufile.stat().st_mtime).isoformat()


def fetch_universe(force_refresh: bool = False,
                   universe_id: str = DEFAULT_UNIVERSE,
                   max_age_days: float | None = None) -> pd.DataFrame:
    """Return DataFrame with columns: symbol, name, industry, yf_ticker.
    Dispatches to the right fetch source/format per `universe_id` — a
    new universe plugs in here plus a registry entry, no other caller
    needs to change (ROADMAP Item 15 Phase A)."""
    ufile = config.universe_file(universe_id)
    if (max_age_days is not None and ufile.exists() and not force_refresh):
        import time as _time
        age = (_time.time() - ufile.stat().st_mtime) / 86400
        # the index list changes on review dates (end-Mar/Sep) and on
        # interim replacements; `update` passes max_age_days=1
        force_refresh = age >= max_age_days
    try:
        fetcher = _FETCHERS[universe_id]
    except KeyError:
        raise ValueError(
            f"no symbol-list fetcher registered for {universe_id!r}"
        ) from None
    return fetcher(force_refresh, ufile)
