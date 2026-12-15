"""Post-backfill verification — automates the §10 sanity checklist.

    python -m screener.cli verify

Runs structural, coverage, and indicator-sanity checks against the live
store and prints a PASS/WARN/FAIL report. Exit code 1 on any FAIL, so it
can gate a cron pipeline (backfill && verify && ...).

Checks are pure functions over dataframes so they're testable on synthetic
data without touching disk.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import config

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


def cross_source_divergence(yf_prices: pd.DataFrame,
                            bhav_prices: pd.DataFrame) -> pd.DataFrame:
    """Per (symbol, date) close-price divergence between the two data
    sources, for dates present in both — the evidence Item 3's cutover
    decision hinges on. Both closes should be on a comparable basis
    (e.g. both raw/unadjusted, or bhavcopy already run through
    `bhavcopy.apply_adjustments`) before calling this."""
    y = yf_prices[["symbol", "date", "close"]].rename(
        columns={"close": "yf_close"})
    b = bhav_prices[["symbol", "date", "close"]].rename(
        columns={"close": "bhav_close"})
    m = y.merge(b, on=["symbol", "date"], how="inner")
    m["pct_diff"] = 100 * (m["bhav_close"] / m["yf_close"] - 1).abs()
    return m.sort_values("pct_diff", ascending=False).reset_index(drop=True)


RET_DIFF_PCT = 1.0   # a day where the two sources' returns differ by more


DIVIDEND_EARLY_DAYS = 10     # Yahoo sometimes books a dividend early
TIMING_TOL = 0.5             # % — two-day gaps that cancel to within this


def _label_disagreements(bad: pd.DataFrame,
                         actions: pd.DataFrame | None) -> pd.Series:
    """Why a day's returns differ, most specific reason first:
    an action on that exact date ('dividend', 'split/bonus',
    'demerger/rights'); 'timing' — the gap reverses on the next or
    previous shared day (one source booked the move a day late; Yahoo
    repeated the prior close for ~360 stocks on 2025-03-18); 'dividend
    (Yahoo early)' — a dividend goes ex within DIVIDEND_EARLY_DAYS after;
    'Yahoo seam' — a big Yahoo-only move with a split/bonus on record
    within SEAM_LOOKAHEAD_DAYS after (Yahoo's back-adjustment stops at
    the wrong date); else 'unexplained'."""
    label = pd.Series("unexplained", index=bad.index, dtype=object)
    tol = np.maximum(TIMING_TOL, 0.15 * bad["diff"].abs())
    timing = (((bad["diff"] + bad["next_diff"]).abs() <= tol)
              & (bad["next_diff"].abs() > RET_DIFF_PCT)) | (
             ((bad["diff"] + bad["prev_diff"]).abs() <= tol)
             & (bad["prev_diff"].abs() > RET_DIFF_PCT))
    if actions is None or actions.empty:
        label[timing] = "timing"
        return label
    act = actions.dropna(subset=["ex_date"])
    subj = act["subject"].astype(str)
    # REITs pay "distributions" (interest + dividend + capital return)
    is_div = subj.str.contains("dividend|distribution", case=False)
    is_split = act["factor"].notna() & (act.get("factor_source", "subject")
                                         != "implied")
    is_dr = subj.str.contains("demerger|rights|arrangement", case=False)
    div = act[is_div][["symbol", "ex_date"]]
    split = act[is_split][["symbol", "ex_date"]]
    dr = act[is_dr][["symbol", "ex_date"]]

    def on_day(ev):
        k = set(zip(ev["symbol"], ev["ex_date"]))
        return pd.Series([(s, d) in k for s, d in zip(bad["symbol"],
                                                       bad["date"])],
                         index=bad.index)

    def ahead(ev, days):
        by = ev.groupby("symbol")["ex_date"].apply(lambda x: x.values)
        res = []
        for s, d in zip(bad["symbol"], bad["date"]):
            ex = by.get(s)
            res.append(ex is not None and bool(
                ((ex > np.datetime64(d)) &
                 (ex <= np.datetime64(d + pd.Timedelta(days=days)))).any()))
        return pd.Series(res, index=bad.index)

    seam = ((bad["ret_yahoo"].abs() > 15) & (bad["ret_nse"].abs() < 5)
            & ahead(split, SEAM_LOOKAHEAD_DAYS))
    # least specific first, so the more specific labels overwrite
    label[seam] = "Yahoo seam"
    label[ahead(div, DIVIDEND_EARLY_DAYS)] = "dividend (Yahoo early)"
    label[timing] = "timing"
    # on the ex-date, or the first day after it when trading was
    # suspended over the ex-date (HEG, Sep 2026)
    label[on_day(dr)] = "demerger/rights"
    label[_first_after(bad, dr, 15)] = "demerger/rights"
    label[on_day(div)] = "dividend"
    label[on_day(split)] = "split/bonus"
    return label


def _first_after(bad: pd.DataFrame, ev: pd.DataFrame, days: int) -> pd.Series:
    """True for the earliest disagreeing day of a symbol within `days`
    after one of its events' ex-dates."""
    hit = pd.Series(False, index=bad.index)
    if ev.empty:
        return hit
    for sym, ex in zip(ev["symbol"], ev["ex_date"]):
        # only a big one-source move — the demerger drop itself — so an
        # ordinary disagreement a few days after an ex-date isn't excused
        rows = bad[(bad["symbol"] == sym) & (bad["date"] > ex)
                   & (bad["date"] <= ex + pd.Timedelta(days=days))
                   & (bad["diff"].abs() > 15)]
        if not rows.empty:
            hit[rows["date"].idxmin()] = True
    return hit


def compare_sources(yahoo: pd.DataFrame, nse: pd.DataFrame,
                    symbols: set[str] | None = None,
                    actions: pd.DataFrame | None = None
                    ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Phase 1 gate: does NSE (split/bonus-adjusted) agree with Yahoo?

    Compares DAILY RETURNS, each measured between the SAME two dates in
    both sources (the dates both have): NSE files include special
    sessions Yahoo lacks — the Diwali Muhurat session on Sunday 8 Nov
    2026 — and returns over different intervals can't be compared.
    Levels aren't compared at all: Yahoo folds dividends into old prices
    and NSE doesn't, so levels drift apart by design.

    `actions` (the corporate-actions store) explains disagreements:
    'dividend' on a dividend ex-date (expected — Yahoo's return includes
    the payout), 'split/bonus' on one of those (one source unadjusted),
    else 'unexplained'. Returns (per-symbol summary counting only the
    unexplained days, every disagreeing day)."""
    cols = ["symbol", "date", "close"]
    y = yahoo[cols].rename(columns={"close": "close_y"})
    n = nse[cols].rename(columns={"close": "close_n"})
    m = y.merge(n, on=["symbol", "date"])
    if symbols is not None:
        m = m[m["symbol"].isin(symbols)]
    m = m.sort_values(["symbol", "date"])
    g = m.groupby("symbol")
    m["ret_yahoo"] = 100 * g["close_y"].pct_change(fill_method=None)
    m["ret_nse"] = 100 * g["close_n"].pct_change(fill_method=None)
    m = m.dropna(subset=["ret_yahoo", "ret_nse"]).copy()
    m["diff"] = (m["ret_nse"] - m["ret_yahoo"]).round(3)
    g = m.groupby("symbol")
    m["prev_diff"] = g["diff"].shift(1)
    m["next_diff"] = g["diff"].shift(-1)
    bad = m[m["diff"].abs() > RET_DIFF_PCT][
        ["symbol", "date", "ret_yahoo", "ret_nse", "diff", "prev_diff",
         "next_diff"]].copy()
    bad["explained"] = "unexplained"
    if not bad.empty:
        bad["explained"] = _label_disagreements(bad, actions)
    bad = bad.drop(columns=["prev_diff", "next_diff"])
    unexplained = bad[bad["explained"] == "unexplained"]
    summary = m.groupby("symbol").agg(
        shared_days=("date", "size"),
        first=("date", "min"), last=("date", "max"))
    summary["unexplained_days"] = unexplained.groupby("symbol").size()
    summary["explained_days"] = (bad[bad["explained"] != "unexplained"]
                                 .groupby("symbol").size())
    summary["max_unexplained_diff"] = unexplained.groupby("symbol")[
        "diff"].apply(lambda x: round(float(x.abs().max()), 2))
    summary = summary.fillna({"unexplained_days": 0, "explained_days": 0,
                              "max_unexplained_diff": 0.0})
    summary[["unexplained_days", "explained_days"]] = summary[
        ["unexplained_days", "explained_days"]].astype(int)
    summary = summary.sort_values(["unexplained_days", "max_unexplained_diff"],
                                  ascending=False).reset_index()
    return summary, bad.sort_values(["symbol", "date"]).reset_index(drop=True)


def check_cross_source(yf_prices: pd.DataFrame, bhav_prices: pd.DataFrame,
                       threshold_pct: float = 0.5
                       ) -> tuple[str, str, str]:
    """One verify-report row summarising cross-source agreement so far.
    WARN (not FAIL) on divergence — this is evidence-gathering during
    the side-by-side period, not a live-store integrity gate; a
    systematic >0.5% gap is a signal to investigate, not to refuse a
    screen (bhavcopy isn't consumed by any screen yet)."""
    if bhav_prices is None or bhav_prices.empty:
        return ("cross-source (bhavcopy)", WARN,
                "no bhavcopy data yet — run `python -m screener.cli "
                "bhavcopy-update` to start the side-by-side clock")
    div = cross_source_divergence(yf_prices, bhav_prices)
    if div.empty:
        return ("cross-source (bhavcopy)", WARN,
                "no overlapping (symbol,date) rows yet between the two "
                "stores")
    bad = div[div["pct_diff"] > threshold_pct]
    if bad.empty:
        detail = (f"{len(div)} overlapping bars, median diff "
                  f"{div['pct_diff'].median():.4f}%, max "
                  f"{div['pct_diff'].max():.4f}% — all within "
                  f"{threshold_pct}% tolerance")
    else:
        detail = (f"{len(div)} overlapping bars, median diff "
                  f"{div['pct_diff'].median():.4f}%, {len(bad)} bar(s) "
                  f"over {threshold_pct}% (e.g. "
                  f"{', '.join(bad['symbol'].unique()[:5])}) — "
                  "investigate before counting this toward cutover evidence")
    return ("cross-source (bhavcopy)", PASS if bad.empty else WARN, detail)


STORE_GAP_SYMBOL_PCT = 0.05  # >5% of eligible symbols missing a date = a
                             # store-level gap, not per-symbol staleness


SOURCE_UNEXPLAINED_MAX = 0.0005   # 0.05% of shared days


def check_source_agreement(yahoo: pd.DataFrame,
                           bhav_prices: pd.DataFrame | None
                           ) -> tuple[str, str, str]:
    """NSE (adjusted) vs Yahoo, as `source-compare` measures it: daily
    returns over the same dates, each disagreement labelled. Levels are
    not compared — Yahoo folds dividends in, NSE doesn't. PASS when
    unexplained days are under SOURCE_UNEXPLAINED_MAX of shared days."""
    name = "NSE vs Yahoo (daily returns)"
    if bhav_prices is None or bhav_prices.empty:
        return (name, WARN, "no NSE bhavcopy store yet — run "
                "`bhavcopy-backfill`")
    from . import bhavcopy, data_ingest
    syms = set(yahoo["symbol"])
    nse = data_ingest.bhavcopy_adjusted(syms)
    actions = bhavcopy.load_corporate_actions()
    if nse.empty:
        return (name, WARN, "no overlapping symbols between the stores")
    summary, bad = compare_sources(yahoo, nse, syms, actions=actions)
    shared = int(summary["shared_days"].sum())
    unexp = bad[bad["explained"] == "unexplained"]
    rate = len(unexp) / shared if shared else 0.0
    worst = (unexp.assign(a=unexp["diff"].abs())
             .sort_values("a", ascending=False)["symbol"].unique()[:5])
    detail = (f"{shared:,} shared days; {len(bad)} differ by more than "
              f"{RET_DIFF_PCT}% — {len(bad) - len(unexp)} explained "
              f"(dividends, splits, demergers, Yahoo timing), {len(unexp)} "
              f"unexplained ({100 * rate:.3f}%)")
    if len(unexp):
        detail += f", e.g. {', '.join(worst)} — see `source-compare`"
    return (name, PASS if rate < SOURCE_UNEXPLAINED_MAX else WARN, detail)


def check_date_continuity(prices: pd.DataFrame,
                          benchmark: pd.Series | None
                          ) -> tuple[str, str, str]:
    """Date-index continuity against the NSE trading calendar, using the
    benchmark series as the reference (ROADMAP Item 24) — a single-
    ticker full 5-year re-fetch on every `update`
    (`data_ingest.fetch_benchmark`), so unlike the per-symbol price
    store it never carries `incremental_update`'s own gap risk.

    Exists specifically to make the v0.20.3 bug class permanently
    detectable: a long `update` lapse used to silently leave a hole in
    the *middle* of the store's date range, invisible to every other
    check here (they only ever look at the edges — freshness, total
    depth — or per-row validity, never whether the date sequence
    itself is unbroken). A date missing for more than
    `STORE_GAP_SYMBOL_PCT` of the symbols that were already listed and
    still active on it (i.e. within that symbol's own
    [first bar, last bar] window, so a recent listing's pre-IPO
    history or a delisted symbol's post-exit gap never counts) is a
    store-level gap — FAIL, the exact class this check exists to
    catch. A smaller number of scattered single-symbol misses (a real
    trading halt/suspension, e.g. JBCHEPHARM in August 2026) is
    per-symbol staleness — WARN, a data-quality note about one name,
    not a broken pipeline."""
    if benchmark is None or len(benchmark) == 0:
        return ("date continuity", WARN,
                "no benchmark series to derive the trading calendar from")
    store_min, store_max = prices["date"].min(), prices["date"].max()
    calendar = benchmark.index[(benchmark.index >= store_min)
                               & (benchmark.index <= store_max)]
    # NSE's calendar (the NSE index series) includes special weekend
    # sessions — Diwali Muhurat, budget Saturdays/Sundays, DR drills —
    # which Yahoo carries only sometimes (1 Feb 2025 yes, Muhurat no):
    # weekend sessions count only where the store has any bar at all
    held = set(prices.loc[prices["date"].dt.day_of_week >= 5, "date"].unique())
    calendar = calendar[(calendar.day_of_week < 5) | calendar.isin(held)]
    if len(calendar) == 0:
        return ("date continuity", WARN,
                "no overlapping benchmark dates to check the store against")

    first = prices.groupby("symbol")["date"].min()
    last = prices.groupby("symbol")["date"].max()
    symbols = first.index

    has_bar = (
        prices.assign(_present=True)
        .pivot_table(index="date", columns="symbol", values="_present",
                     aggfunc="max")
        .reindex(index=calendar, columns=symbols)
        .notna()                     # only True was stored; absent = NaN
    )
    date_arr = calendar.values[:, None]
    eligible = pd.DataFrame(
        (date_arr >= first.values[None, :]) & (date_arr <= last.values[None, :]),
        index=calendar, columns=symbols)
    missing = eligible & ~has_bar

    eligible_per_date = eligible.sum(axis=1)
    missing_per_date = missing.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        frac = missing_per_date / eligible_per_date.replace(0, np.nan)

    gap_dates = frac[frac > STORE_GAP_SYMBOL_PCT].sort_values(ascending=False)
    if not gap_dates.empty:
        worst = gap_dates.index[0]
        return ("date continuity", FAIL,
                f"STORE-LEVEL GAP: {len(gap_dates)} date(s) each missing "
                f"more than {STORE_GAP_SYMBOL_PCT:.0%} of eligible symbols "
                f"(worst: {worst.date()} — {int(missing_per_date[worst])}/"
                f"{int(eligible_per_date[worst])} symbols, "
                f"{frac[worst]:.0%}) — this is the v0.20.3 failure class "
                "(a long update lapse silently leaving a mid-series hole); "
                "run `update` to backfill the missing window, then "
                "re-run verify")

    total_missing = int(missing.values.sum())
    if total_missing:
        stale_mask = missing.any(axis=0)
        n_stale = int(stale_mask.sum())
        example = ", ".join(stale_mask[stale_mask].index[:5])
        return ("date continuity", WARN,
                f"{total_missing} isolated missing (symbol,date) cell(s) "
                f"across {n_stale} symbol(s) (e.g. {example}) — no single "
                f"date exceeds the {STORE_GAP_SYMBOL_PCT:.0%} store-level "
                "threshold, consistent with scattered real trading "
                "halts/suspensions, not a pipeline gap")

    return ("date continuity", PASS,
            f"{len(calendar)} trading dates checked against "
            f"{len(symbols)} symbols, no missing bars within any symbol's "
            "own active window")


def check_screen_log(log_lines: list[str] | None,
                     rotated_lines: list[str] | None = None
                     ) -> tuple[str, str, str]:
    """Parseable-JSONL integrity check for `data/screen_log.jsonl` and,
    once size-capped rotation has kicked in (ROADMAP Item 6), its
    `screen_log.rotated.jsonl` archive too. Log writes never raise (a
    failed write can't break a screen — see webapp.py), so this is the
    only place a corrupt log would surface."""
    all_lines = list(log_lines or []) + list(rotated_lines or [])
    if not all_lines:
        return ("screen log", WARN,
                "no screens logged yet — run one from the web UI")
    required = {"ts", "as_of", "spec", "stats", "matched"}
    bad = []
    for i, line in enumerate(all_lines):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad.append(i)
            continue
        if not required.issubset(obj):
            bad.append(i)
    if bad:
        return ("screen log", FAIL,
                f"{len(bad)}/{len(all_lines)} lines unparseable or missing "
                f"required keys (first bad line: {bad[0] + 1})")
    if rotated_lines:
        detail = (f"{len(log_lines or [])} active + {len(rotated_lines)} "
                  f"rotated = {len(all_lines)} entries, all parseable")
    else:
        detail = f"{len(all_lines)} entries, all parseable"
    return ("screen log", PASS, detail)


def check_backup(backup_info: dict) -> tuple[str, str, str]:
    """One verify-report row for the latest evidence backup (ROADMAP
    Item 18 v1.0 hardening) — confirms a recent snapshot exists and its
    JSONL files parse. Doesn't check the snapshot's CONTENTS match the
    live stores (create_backup() making a byte-for-byte copy already
    guarantees that by construction) or how old it is beyond an
    informational note — a strict staleness FAIL wasn't asked for and
    would invent a threshold this check has no basis to pick."""
    if not backup_info["exists"]:
        return ("evidence backup", WARN,
                "no backup yet — run `python -m screener.cli backup`")
    if backup_info["bad_files"]:
        return ("evidence backup", FAIL,
                f"{backup_info['path']}: unparseable file(s): "
                f"{', '.join(backup_info['bad_files'])}")
    return ("evidence backup", PASS,
            f"latest snapshot: {backup_info['path']}")


def verify_store(prices: pd.DataFrame, universe: pd.DataFrame,
                 benchmark: pd.Series | None,
                 panels: dict[str, pd.DataFrame] | None = None,
                 bhav_prices: pd.DataFrame | None = None,
                 screen_log_lines: list[str] | None = None,
                 screen_log_rotated_lines: list[str] | None = None,
                 backup_info: dict | None = None,
                 splits: dict[str, pd.Series] | None = None
                 ) -> list[tuple[str, str, str]]:
    """[(check_name, status, detail), ...]

    `splits`: split/bonus history on record for the symbols with
    ratio-like drops (see `list_jumps`); None = unavailable (offline)."""
    r: list[tuple[str, str, str]] = []
    n_expected = len(universe)
    got = prices["symbol"].nunique()

    # -- coverage -----------------------------------------------------
    missing = sorted(set(universe["symbol"]) - set(prices["symbol"]))
    # coverage counts CURRENT members only: former members stay in the
    # store for history and used to push this past 100% (528/500)
    members_present = len(set(universe["symbol"]) & set(prices["symbol"]))
    former = got - members_present
    cov = 100 * members_present / max(n_expected, 1)
    status = PASS if cov >= 97 else WARN if cov >= 90 else FAIL
    detail = (f"{members_present}/{n_expected} current members ({cov:.1f}%)"
              + (f"; {former} former members kept for history" if former else ""))
    if missing:
        detail += f"; missing e.g. {', '.join(missing[:8])}" + \
                  (" …" if len(missing) > 8 else "") + \
                  " — likely NSE↔Yahoo ticker mismatches, see " \
                  "TECHNICAL_DESIGN.md §4 (alias map)"
    r.append(("symbol coverage", status, detail))

    # -- freshness ----------------------------------------------------
    latest = prices["date"].max()
    age = (pd.Timestamp.today().normalize() - latest).days
    r.append(("store freshness",
              PASS if age <= config.MAX_STALENESS_DAYS else FAIL,
              f"latest bar {latest.date()} ({age}d old, limit "
              f"{config.MAX_STALENESS_DAYS}d)"))

    # -- history depth ------------------------------------------------
    span_years = (latest - prices["date"].min()).days / 365.25
    r.append(("history depth",
              PASS if span_years >= config.HISTORY_YEARS - 0.5 else WARN,
              f"{span_years:.1f}y (target {config.HISTORY_YEARS}y)"))

    bars = prices.groupby("symbol").size()
    thin = bars[bars < 250].index.tolist()
    r.append(("per-symbol depth",
              PASS if len(thin) <= 0.05 * got else WARN,
              f"{len(thin)} symbols with <250 bars (recent listings "
              f"expected)" + (f": e.g. {', '.join(thin[:6])}" if thin else "")))

    r.append(check_date_continuity(prices, benchmark))

    # -- bar integrity ------------------------------------------------
    ohlc = prices[["open", "high", "low", "close"]]
    nan_rows = ohlc.isna().any(axis=1)
    bad_ohlc = int(((ohlc <= 0).any(axis=1) | (prices["high"] < prices["low"])
                    | nan_rows).sum())
    nan_syms = prices.loc[nan_rows, "symbol"].nunique()
    r.append(("bar integrity", PASS if bad_ohlc == 0 else FAIL,
              f"{bad_ohlc} impossible or missing-price bars across "
              f"{nan_syms} symbol(s) with NaN prices (should be 0 after "
              "_clean; re-run update)"))

    dupes = int(prices.duplicated(["symbol", "date"]).sum())
    r.append(("duplicate bars", PASS if dupes == 0 else FAIL,
              f"{dupes} duplicate (symbol,date) rows"))

    zero_vol = prices.groupby("symbol")["volume"].apply(
        lambda s: (s.tail(20) == 0).mean())
    dead = zero_vol[zero_vol > 0.5].index.tolist()
    r.append(("volume liveness", PASS if not dead else WARN,
              f"{len(dead)} symbols with >50% zero-volume in last 20 bars"
              + (f": {', '.join(dead[:6])}" if dead else "")))

    # -- corporate-action smell test ---------------------------------
    # unadjusted splits show up as huge one-day gaps; adjusted data should
    # have very few >40% single-day moves outside genuine crashes
    jl = list_jumps(prices, splits=splits, bhav=bhav_prices)
    fix = jl[jl["action"].isin([REPAIR, DROP])]
    check = jl[jl["action"] == CHECK]
    fix_syms = fix["symbol"].unique().tolist()
    r.append(("adjustment smell test",
              # WARN, not FAIL: a historical break awaiting your repair
              # decision must not block the nightly `verify && backup`
              WARN if len(fix) or len(check) else PASS,
              (f"{len(fix_syms)} symbol(s) with confirmed breaks to repair: "
               f"{', '.join(fix_syms[:8])}; " if fix_syms else "")
              + f"{len(check)} break(s) to check"
              + ("" if splits is not None else
                 " (split history unavailable)")
              + " — run `verify --jumps`"))

    # -- benchmark ----------------------------------------------------
    if benchmark is None or len(benchmark) == 0:
        r.append(("benchmark (Nifty)", FAIL,
                  "missing — rel_strength screens will refuse to run; "
                  "re-run update"))
    else:
        b_age = (pd.Timestamp.today().normalize()
                 - benchmark.index.max()).days
        r.append(("benchmark (Nifty)",
                  PASS if b_age <= config.MAX_STALENESS_DAYS else WARN,
                  f"{len(benchmark)} bars, latest "
                  f"{benchmark.index.max().date()}"))

    # -- indicator spot checks ---------------------------------------
    if panels:
        syms = sorted(panels, key=lambda s: -len(panels[s]))[:25]
        rsi_bad = ema_bad = 0
        for s in syms:
            p = panels[s]
            rsi_tail = p["rsi"].dropna().tail(250)
            if len(rsi_tail) and not rsi_tail.between(0, 100).all():
                rsi_bad += 1
            e = p[["close", "ema_50"]].dropna().tail(250)
            # EMA must stay within the price envelope loosely: mean gap <15%
            if len(e) and (np.abs(e["close"] / e["ema_50"] - 1)
                           .mean() > 0.15):
                ema_bad += 1
        r.append(("RSI bounds (25-symbol sample)",
                  PASS if rsi_bad == 0 else FAIL,
                  f"{rsi_bad} symbols with RSI outside [0,100]"))
        r.append(("EMA50 plausibility (25-symbol sample)",
                  PASS if ema_bad == 0 else WARN,
                  f"{ema_bad} symbols with mean |close/EMA50−1| >15% — "
                  "check for data gaps"))

    # -- data layer v2 side-by-side evidence (Item 3, pre-cutover) ----
    r.append(check_source_agreement(prices, bhav_prices))
    r.append(check_screen_log(screen_log_lines, screen_log_rotated_lines))
    if backup_info is not None:
        r.append(check_backup(backup_info))
    return r


def print_report(results: list[tuple[str, str, str]]) -> int:
    width = max(len(n) for n, _, _ in results)
    icon = {PASS: "✓", WARN: "!", FAIL: "✗"}
    for name, status, detail in results:
        print(f" {icon[status]} {status:<4} {name:<{width}}  {detail}")
    fails = sum(s == FAIL for _, s, _ in results)
    warns = sum(s == WARN for _, s, _ in results)
    print(f"\n{len(results)} checks: "
          f"{len(results) - fails - warns} pass, {warns} warn, "
          f"{fails} fail")
    if fails:
        print("Resolve FAILs before trusting any screen output.")
    elif warns:
        print("WARNs are usually benign (recent listings, ticker "
              "mismatches) but worth a look — details above.")
    else:
        print("Store looks healthy. Suggested next step: run the flagship "
              "query and eyeball 2-3 matches against a charting platform.")
    return 1 if fails else 0


# Price ratios (prev close / close) a split or bonus leaves behind —
# Indian bonuses are commonly 1:1, 1:2, 1:4, 1:5; splits 2:1, 5:1, 10:1.
SPLIT_RATIOS = {1.2: "6:5", 1.25: "5:4", 4 / 3: "4:3", 1.5: "3:2",
                2.0: "2:1", 3.0: "3:1", 4.0: "4:1", 5.0: "5:1",
                10.0: "10:1"}
SPLIT_RATIO_TOL = 0.035      # relative; a split day still has its own move
JUMP_MIN_MOVE = 0.15         # only moves this large are classified at all
BIG_MOVE = 0.30              # unexplained moves this large are shown by default
BAD_BAR_MIN = 0.40           # a bad bar = a move this large undone next day
MARKET_WIDE_MIN = 5          # this many big movers on one day = a market event
SEAM_LOOKAHEAD_DAYS = 400    # Yahoo's seams can sit months before the ex-date
NSE_FLAT = 0.05              # NSE raw close moved less than this = no real move

# action column: what to do with each row
REPAIR, DROP, CHECK, IGNORE = "repair", "drop bars", "check", "ignore"


def _ratio_hint(ratio: float) -> str:
    """Label of the nearest split/bonus ratio within tolerance, else ''."""
    best = min(SPLIT_RATIOS, key=lambda r: abs(ratio / r - 1))
    return SPLIT_RATIOS[best] if abs(ratio / best - 1) <= SPLIT_RATIO_TOL else ""


def _clean_ratio(ratio: float) -> float:
    """The exact split ratio nearest `ratio` if within tolerance, else
    `ratio` rounded — what a rescale repair should divide by."""
    best = min(SPLIT_RATIOS, key=lambda r: abs(ratio / r - 1))
    return round(best if abs(ratio / best - 1) <= SPLIT_RATIO_TOL else ratio, 4)


def _split_on_record(sym, date, ratio, splits) -> str:
    """'' | 'at ex-date' | 'later (seam)': a split/bonus of about this
    ratio on record within 3 days, or up to SEAM_LOOKAHEAD_DAYS after
    the break (Yahoo's back-adjustment stopping at the wrong date)."""
    rec = splits.get(sym) if splits else None
    if rec is None or len(rec) == 0:
        return ""
    match = rec[(rec / ratio - 1).abs() <= SPLIT_RATIO_TOL]
    if not len(match):
        return ""
    gap = (match.index - date).days
    if ((gap >= -3) & (gap <= 3)).any():
        return "at ex-date"
    if ((gap > 3) & (gap <= SEAM_LOOKAHEAD_DAYS)).any():
        return "later (seam)"
    return ""


def list_jumps(prices: pd.DataFrame, threshold: float = 0.40,
               splits: dict[str, pd.Series] | None = None,
               bhav: pd.DataFrame | None = None,
               show_all: bool = False) -> pd.DataFrame:
    """Classify every single-day |move| > JUMP_MIN_MOVE and say what to
    do about it (`action`), with the exact repair where one applies.

    Evidence, strongest first:
      * bad bar — the price jumps and snaps back next day (drop both bars)
      * NSE disagrees — NSE's own raw close barely moved that day, so the
        break is Yahoo's (repair; ratio = Yahoo vs NSE price)
      * split/bonus on record at the break, or up to ~13 months after it
        (Yahoo's back-adjustment stopped early) — repair
      * many stocks fell together — a market event, ignore
      * a split-like ratio on a year's first trading day — Yahoo seams
        cluster there; check
      * anything else: check if large, else ignore

    Price alone never proves a split: a 5:4 bonus and a 20% lower circuit
    look identical, and an exchange can widen a circuit (ZEEL fell 33% on
    23 Jan 2024 after the Sony deal collapsed)."""
    p = prices.sort_values(["symbol", "date"]).reset_index(drop=True)
    g = p.groupby("symbol")["close"]
    p["prev_close"] = g.shift(1)
    p["next_close"] = g.shift(-1)
    p["ret"] = p["close"] / p["prev_close"] - 1
    cols = ["symbol", "date", "prev_close", "close", "move_pct", "ratio",
            "ratio_hint", "evidence", "action", "repair"]
    cand = p.loc[p["ret"].abs() > JUMP_MIN_MOVE].copy()
    if cand.empty:
        return pd.DataFrame(columns=cols)

    movers_per_day = cand.groupby("date")["symbol"].transform("count")
    dates = pd.DatetimeIndex(sorted(p["date"].unique()))
    year_first = set(pd.Series(dates).groupby(dates.year).min())

    nse = None
    if bhav is not None and not bhav.empty:
        nse = bhav.sort_values(["symbol", "date"]).copy()
        nse["nse_ret"] = nse.groupby("symbol")["close"].pct_change(fill_method=None)
        nse = nse.set_index(["symbol", "date"])[["close", "nse_ret"]]

    rows = []
    for idx, r in cand.iterrows():
        drop_ratio = r["prev_close"] / r["close"]
        hint = _ratio_hint(drop_ratio) if drop_ratio > 1 else ""
        ev, action, repair = "", IGNORE, ""
        # bad bar: this move and the next one cancel out
        # (only for moves of BAD_BAR_MIN+: real +-16% swings that reverse
        # next day are common — e.g. results day, 4 Jun 2024)
        nxt = r["next_close"]
        bad_next = (abs(r["ret"]) >= BAD_BAR_MIN and pd.notna(nxt)
                    and abs(nxt / r["prev_close"] - 1) < 0.05)
        prev_row = p.loc[idx - 1] if idx - 1 in p.index else None
        bad_prev = (prev_row is not None and prev_row["symbol"] == r["symbol"]
                    and abs(prev_row["ret"]) >= BAD_BAR_MIN
                    and abs(r["close"] / prev_row["prev_close"] - 1) < 0.05)
        nse_row = (nse.loc[(r["symbol"], r["date"])]
                   if nse is not None and (r["symbol"], r["date"]) in nse.index
                   else None)
        record = _split_on_record(r["symbol"], r["date"], drop_ratio, splits) \
            if hint else ""
        if bad_next or bad_prev:
            ev, action = "bad bar: jumps and snaps back next day", DROP
            day = (r["date"] if bad_next else prev_row["date"]).date()
            repair = f"repair drop {r['symbol']} --dates {day}"
        elif nse_row is not None and pd.notna(nse_row["nse_ret"]) \
                and abs(nse_row["nse_ret"]) < NSE_FLAT:
            ratio = _clean_ratio(nse_row["close"] / r["close"])
            ev, action = (f"NSE close barely moved ({100 * nse_row['nse_ret']:+.1f}%)"
                          " — Yahoo's break", REPAIR)
            repair = (f"repair rescale {r['symbol']} --before {r['date'].date()}"
                      f" --ratio {ratio:g}")
        elif record:
            ev, action = f"{hint} split/bonus on record {record}", REPAIR
            repair = (f"repair rescale {r['symbol']} --before {r['date'].date()}"
                      f" --ratio {_clean_ratio(drop_ratio):g}")
        elif movers_per_day.loc[idx] >= MARKET_WIDE_MIN:
            ev = f"market event: {int(movers_per_day.loc[idx])} stocks moved >15% that day"
        elif hint and r["date"] in year_first:
            ev, action = ("split-like break on the year's first trading day "
                          "(Yahoo seams cluster here) — confirm the action", CHECK)
            repair = (f"repair rescale {r['symbol']} --before {r['date'].date()}"
                      f" --ratio {_clean_ratio(drop_ratio):g}")
        elif abs(r["ret"]) >= BIG_MOVE:
            ev, action = ("ratio matches a split/bonus, none on record — check news"
                          if hint else "large move, no clean ratio — real event? "
                          "check news (demerger, crash)"), CHECK
        else:
            ev = ("ratio matches a split/bonus, none on record — likely a "
                  "circuit move" if hint else "ordinary large move")
        rows.append({"symbol": r["symbol"], "date": r["date"],
                     "prev_close": r["prev_close"], "close": r["close"],
                     "move_pct": round(100 * r["ret"], 1),
                     "ratio": round(drop_ratio, 3), "ratio_hint": hint,
                     "evidence": ev, "action": action, "repair": repair})
    j = pd.DataFrame(rows, columns=cols)
    if not show_all:
        j = j[j["action"] != IGNORE]
    return j.sort_values(["action", "symbol", "date"]).reset_index(drop=True)
