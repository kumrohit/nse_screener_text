"""Pairs discovery engine (ROADMAP Item 21, v0.19).

Division of labour (the architecture decision — see ROADMAP.md Item 21
and TECHNICAL_DESIGN.md §12o): this module DISCOVERS and MONITORS
pairs — formation stats, live z-scores, entry signals, evidence trails.
A separate repo, pairstrader, owns the strategy: execution, sizing,
stops, P&L. Integration is a CSV export (`export_pairstrader_csv`)
pairstrader ingests. There is deliberately NO pairs P&L backtest here
— `convergence_diagnostic()` below is a screening-quality stat (did
past excursions revert, historically), not a strategy backtest (no
fills, no costs, no compounding — the same posture `cohorts.py` and
`backtest.py` already take toward *single-symbol* filters, applied
here to pairs).

This is a genuinely separate engine from the single-symbol DSL
(`dsl.py`/`evaluator.py`) on purpose: a pair condition (two prices, a
hedge ratio, a spread z-score) doesn't fit per-symbol evaluation, and
forcing it in would damage both — same reasoning that already kept the
cohort tracker and backtester as their own modules rather than DSL
condition types.

Formation methodology — locked, see ROADMAP.md Item 21:

  Candidate set        Same-sector pairs only (needs `industry` data —
                        nifty500 only until nse_full gets sector
                        mapping), both legs above the universe's
                        liquidity gate, and at least one leg F&O-
                        eligible (the short-leg constraint — Indian
                        markets have no uncovered equity short
                        selling, so the short leg of a pair MUST have
                        single-stock futures/options).
  Two ranking methods   Both computed for every surviving pair, not
                        two separate formation runs: (a) distance —
                        SSD between normalised cumulative return series
                        (Gatev, Goetzmann & Rouwenhorst 2006); (b)
                        cointegration — Engle-Granger OLS hedge ratio +
                        ADF test on the residual. Which one a caller
                        ranks/filters by is a presentation choice on
                        top of one shared stats table, not a
                        structural fork.
  Half-life             OU mean-reversion half-life fit on the spread
                        (the SAME spread the cointegration regression
                        produces, reused rather than a second
                        construction) — a tradability band [5, 40]
                        bars is flagged, not silently dropped.
  Convergence diagnostic  Of historical |z| >= 2 excursions in the
                        formation window, the fraction that reverted
                        to |z| <= 0.5 within 20 bars. Screening-quality
                        only — see the module docstring above.
  Frozen formation stats  spread mean/std and the hedge ratio are
                        computed once over the formation window and
                        frozen — the live z-score always measures
                        against that frozen baseline, the same
                        "dates/stats frozen at signal time" discipline
                        `cohorts.py` already established for single-
                        symbol milestones.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from . import config
from . import storage

FORMATION_WINDOW = 252
ENTRY_Z = 2.0
CONVERGENCE_ENTRY_Z = 2.0
CONVERGENCE_EXIT_Z = 0.5
CONVERGENCE_LOOKAHEAD = 20
HALF_LIFE_BAND = (5, 40)
ADF_P_GATE = 0.05          # Engle-Granger p-value gate (name kept: callers use it)
FDR_Q_GATE = 0.05          # Benjamini-Hochberg q-value gate for "cointegration" ranking
STABILITY_STEP = 63        # out-of-sample test length / roll step (bars)
STABILITY_MAX_WINDOWS = 8  # earlier formation windows checked (~2 years)
STABILITY_HEDGE_TOL = 0.25 # hedge ratio "held" if within +/-25% next window
STABILITY_SHORTLIST = 150  # stability is computed for the top pairs by each method
SCHEMA_VERSION = 2         # v2: log prices, Engle-Granger coint p, BH q, stability

# ROADMAP Item 21 follow-up (v0.20.0's own "perf gate missed" note,
# TECHNICAL_DESIGN.md §12o): formation's dominant cost is per-pair
# Engle-Granger/ADF (statsmodels), not shared state, so the candidate
# loop is embarrassingly parallel across a ProcessPoolExecutor — the
# same tool ROADMAP Item 20's own still-unstarted P2 named for
# `build_panels`. Below this many candidates, pool startup overhead
# (spawning worker processes) isn't worth it; measured on the real
# nifty500 store (7,303 candidates) at v0.20.0, comfortably above.
PARALLEL_MIN_CANDIDATES = 200

# Pairs formation needs real sector/industry classification — only
# nifty500 carries it today (see evaluator.SECTOR_DEPENDENT_TYPES /
# sector_data_gap_warning for the identical gap on the DSL side).
# Unlike that soft per-condition warning, this is a hard gate: a pairs
# run on a universe with no sector data would silently produce zero
# candidate pairs, which is worse than refusing outright.
SUPPORTED_UNIVERSES = ("nifty500",)


class PairsUniverseError(ValueError):
    pass


def _require_sector_data(universe_id: str, universe_df: pd.DataFrame) -> None:
    if universe_id not in SUPPORTED_UNIVERSES:
        raise PairsUniverseError(
            f"pairs discovery needs sector/industry data, only present "
            f"on {SUPPORTED_UNIVERSES!r} today — got {universe_id!r}")
    if "industry" not in universe_df.columns or \
            not universe_df["industry"].notna().any():
        raise PairsUniverseError(
            f"universe {universe_id!r} has no sector/industry data — "
            "pairs formation would silently produce zero candidates")


# ------------------------------------------------------------ candidate pairs
def _candidate_pairs(universe_df: pd.DataFrame) -> list[tuple[str, str, str]]:
    """[(symbol_a, symbol_b, sector), ...] — every unordered pair of
    symbols sharing a non-null sector, sorted for determinism (stable
    test fixtures, stable cache content)."""
    out = []
    for sector, grp in universe_df.dropna(subset=["industry"]).groupby(
            "industry"):
        symbols = sorted(grp["symbol"].tolist())
        for a, b in itertools.combinations(symbols, 2):
            out.append((a, b, sector))
    return sorted(out)


def _passes_liquidity(panel: pd.DataFrame, min_turnover_cr: float) -> bool:
    if not min_turnover_cr:
        return True
    med = panel["turnover_cr"].tail(20).median()
    return bool(pd.notna(med) and med >= min_turnover_cr)


def _resolve_short_long(symbol_a: str, symbol_b: str,
                        fno_symbols: set[str],
                        panels: dict[str, pd.DataFrame],
                        require_fno: bool = True
                        ) -> tuple[str, str] | None:
    """Which leg is the designated short (F&O-eligible), which is the
    designated long. `None` if neither leg is F&O-eligible AND
    `require_fno` is True (the default) — the pair is untradeable
    regardless of any future signal, so it's dropped at formation
    rather than carried forward only to always show
    UNTRADEABLE-THIS-SIDE. With `require_fno=False` (the locked spec's
    own "constraint toggleable but ON by default" — an exploratory mode
    for surfacing the full statistically-ranked universe regardless of
    current tradability) a neither-eligible pair is kept, falling
    through to the same tie-break as the both-eligible case below, on
    the understanding that neither direction is actually shortable
    today. Both/neither-eligible tie-break: higher recent median
    turnover becomes the short leg — an arbitrary but documented,
    reproducible convention (the locked spec names "that leg" singular,
    i.e. assumes exactly one designated short per pair; this is this
    implementation's own resolution of the tie case, not specified in
    the locked text)."""
    a_ok, b_ok = symbol_a in fno_symbols, symbol_b in fno_symbols
    if a_ok and not b_ok:
        return symbol_a, symbol_b
    if b_ok and not a_ok:
        return symbol_b, symbol_a
    if not a_ok and not b_ok and require_fno:
        return None
    turn_a = panels[symbol_a]["turnover_cr"].tail(20).median()
    turn_b = panels[symbol_b]["turnover_cr"].tail(20).median()
    if pd.isna(turn_a) or pd.isna(turn_b) or turn_b > turn_a:
        return symbol_b, symbol_a
    return symbol_a, symbol_b


# ------------------------------------------------------------ formation stats
def _ssd(norm_a: pd.Series, norm_b: pd.Series) -> float:
    """Sum of squared differences between two cumulative-return series
    normalised to 1.0 at the start of the window (Gatev, Goetzmann &
    Rouwenhorst 2006's distance measure)."""
    return float(((norm_a - norm_b) ** 2).sum())


def _engle_granger(short_px: pd.Series, long_px: pd.Series
                   ) -> tuple[float, float, float, pd.Series]:
    """OLS log(short) = intercept + hedge_ratio * log(long) + spread,
    then the Engle-Granger cointegration test (statsmodels `coint`,
    MacKinnon critical values for a residual from an estimated
    regression — a plain ADF p-value on that residual is too lenient,
    because the regression has already picked the most stationary
    combination). v2 (2026-12-15): log prices, so the hedge ratio is an
    elasticity and the spread is a log-price ratio, comparable across
    price levels; units of the long leg per short share are
    hedge_ratio * P_short / P_long (see `hedge_units`). short_px is the
    dependent variable — it's the leg that actually gets shorted.
    Returns (hedge_ratio, intercept, coint_p, spread)."""
    from statsmodels.tsa.stattools import coint

    ls, ll = np.log(short_px), np.log(long_px)
    x = np.column_stack([np.ones(len(ll)), ll.to_numpy()])
    coeffs, *_ = np.linalg.lstsq(x, ls.to_numpy(), rcond=None)
    intercept, hedge_ratio = float(coeffs[0]), float(coeffs[1])
    spread = ls - (intercept + hedge_ratio * ll)
    coint_p = float(coint(ls.to_numpy(), ll.to_numpy(), trend="c",
                          autolag="aic")[1])
    return hedge_ratio, intercept, coint_p, spread


def spread_series(row, short_close: pd.Series, long_close: pd.Series
                  ) -> pd.Series:
    """The pair's log spread on any dates, against its FROZEN formation
    intercept/hedge ratio — the one construction formation, screening
    and charts all share."""
    return np.log(short_close) - (row["intercept"]
                                  + row["hedge_ratio"] * np.log(long_close))


def hedge_units(hedge_ratio: float, short_price: float,
                long_price: float) -> float:
    """Shares of the long leg per share shorted, for a log-price hedge
    ratio: a 1% move in the short leg's value is matched by
    hedge_ratio x 1% of the long leg's value."""
    return hedge_ratio * short_price / long_price


def bh_qvalues(p: pd.Series) -> pd.Series:
    """Benjamini-Hochberg adjusted p-values (q-values) over one
    formation run's family of tests — every candidate pair that was
    actually tested. With hundreds of same-sector pairs, ~5% of
    unrelated pairs clear p < 0.05 by chance; q < 0.05 caps the
    expected share of false discoveries among those kept at 5%."""
    p = pd.Series(p, dtype=float)
    ok = p.notna()
    vals = p[ok].to_numpy()
    n = len(vals)
    q = pd.Series(np.nan, index=p.index)
    if not n:
        return q
    order = np.argsort(vals)
    ranked = vals[order] * n / np.arange(1, n + 1)
    ranked = np.minimum.accumulate(ranked[::-1])[::-1]
    out = np.empty(n)
    out[order] = np.minimum(ranked, 1.0)
    q[ok] = out
    return q


_HALF_LIFE_LAMBDA_EPS = 1e-8  # see docstring: floating-point noise floor
_HALF_LIFE_SANITY_CAP = 10_000  # bars — any real pairs-trading half-life
                                # is inside HALF_LIFE_BAND ([5,40]); this is
                                # a second, independent guard against the
                                # same failure mode, not a tuned threshold


def _half_life(spread: pd.Series) -> float | None:
    """OU mean-reversion half-life: regress d(spread) on lagged spread
    level (Delta spread_t = lambda * spread_{t-1} + const + eps);
    half-life = -ln(2)/lambda. None if the fit isn't mean-reverting
    (lambda >= 0) — the [5, 40]-bar tradability band is applied by the
    caller, not here, so a non-mean-reverting fit is reported as None
    rather than silently coerced into the band.

    The `lambda >= 0` boundary is checked against `_HALF_LIFE_LAMBDA_EPS`,
    not a bare 0, because `np.linalg.lstsq` on a perfectly-collinear or
    otherwise degenerate design can return a lambda that is theoretically
    exactly 0 but numerically a tiny floating-point-noise negative value
    (order 1e-19, observed varying by numpy/LAPACK version/platform) —
    that would otherwise slip past `lam >= 0` and blow up `-ln(2)/lam`
    into an astronomically large, meaningless "half-life" instead of the
    None a non-mean-reverting fit should report. `_HALF_LIFE_SANITY_CAP`
    is a second, independent guard on the *output* against the same
    failure mode, in case a different numerically-tiny-but-nonzero lambda
    slips through for a reason this function doesn't anticipate."""
    lagged = spread.shift(1).dropna()
    delta = spread.diff().dropna()
    lagged = lagged.loc[delta.index]
    x = np.column_stack([np.ones(len(lagged)), lagged.to_numpy()])
    y = delta.to_numpy()
    coeffs, *_ = np.linalg.lstsq(x, y, rcond=None)
    lam = float(coeffs[1])
    if lam >= -_HALF_LIFE_LAMBDA_EPS:
        return None
    half_life = float(-np.log(2) / lam)
    return half_life if half_life <= _HALF_LIFE_SANITY_CAP else None


def _convergence_diagnostic(z: pd.Series, entry: float = CONVERGENCE_ENTRY_Z,
                            exit_: float = CONVERGENCE_EXIT_Z,
                            lookahead: int = CONVERGENCE_LOOKAHEAD
                            ) -> tuple[float | None, int]:
    """Of every excursion where |z| first crosses >= entry (a maximal
    run counted once at its start, not once per bar it stays extreme),
    the fraction that reverts to |z| <= exit_ within `lookahead` bars.
    Returns (rate, n_excursions) — rate is None if there were no
    excursions to measure (not zero, which would falsely read as "it
    never reverts")."""
    extreme = (z.abs() >= entry).to_numpy()
    starts = [i for i in range(len(extreme))
             if extreme[i] and (i == 0 or not extreme[i - 1])]
    if not starts:
        return None, 0
    zn = z.to_numpy()
    reverted = 0
    for i in starts:
        window = zn[i + 1: i + 1 + lookahead]
        if len(window) and (np.abs(window) <= exit_).any():
            reverted += 1
    return reverted / len(starts), len(starts)


# ------------------------------------------------------------ formation
_STABILITY_COLUMNS = ["stab_windows", "stab_coint", "stab_hedge",
                      "stab_half_life", "oos_convergence", "oos_excursions",
                      "oos_std_ratio"]
_FORM_COLUMNS = ["symbol_a", "symbol_b", "sector", "short_leg", "long_leg",
                "both_fno", "hedge_ratio", "intercept", "coint_p", "coint_q",
                "adf_p", "ssd", "half_life", "half_life_tradable",
                "convergence_rate", "n_excursions", "spread_mean",
                "spread_std", "n_bars", "formation_end",
                *_STABILITY_COLUMNS]


def _form_one_pair(symbol_a: str, symbol_b: str, sector: str,
                   panels: dict[str, pd.DataFrame], fno_symbols: set[str],
                   require_fno: bool, formation_window: int) -> dict | None:
    """One candidate pair's full formation row, or None if it doesn't
    survive — the single source of truth for "how to form one pair,"
    called either in a plain loop (small candidate sets) or from a
    `ProcessPoolExecutor` worker (large ones, see `form_pairs`). Pure
    function: only reads its own arguments, no shared mutable state, so
    results are bit-identical regardless of which path calls it. Caller
    is expected to have already liquidity-filtered `panels` down to the
    symbols worth considering — this does not re-check liquidity."""
    panel_a, panel_b = panels[symbol_a], panels[symbol_b]
    legs = _resolve_short_long(symbol_a, symbol_b, fno_symbols, panels,
                               require_fno=require_fno)
    if legs is None:
        return None
    short_leg, long_leg = legs

    common = panel_a.index.intersection(panel_b.index)
    if len(common) < formation_window:
        return None
    window = common[-formation_window:]
    close_short = panels[short_leg].loc[window, "close"]
    close_long = panels[long_leg].loc[window, "close"]
    if close_short.isna().any() or close_long.isna().any():
        return None

    norm_a = panel_a.loc[window, "close"] / panel_a.loc[window[0], "close"]
    norm_b = panel_b.loc[window, "close"] / panel_b.loc[window[0], "close"]
    ssd = _ssd(norm_a, norm_b)

    if (close_short <= 0).any() or (close_long <= 0).any():
        return None
    hedge_ratio, intercept, coint_p, spread = _engle_granger(
        close_short, close_long)
    half_life = _half_life(spread)
    tradable_hl = (half_life is not None
                   and HALF_LIFE_BAND[0] <= half_life <= HALF_LIFE_BAND[1])
    spread_mean, spread_std = float(spread.mean()), float(spread.std())
    z = ((spread - spread_mean) / spread_std if spread_std
        else pd.Series(np.nan, index=spread.index))
    conv_rate, n_exc = _convergence_diagnostic(z)

    return {
        "symbol_a": symbol_a, "symbol_b": symbol_b, "sector": sector,
        "short_leg": short_leg, "long_leg": long_leg,
        "both_fno": symbol_a in fno_symbols and symbol_b in fno_symbols,
        "hedge_ratio": hedge_ratio, "intercept": intercept,
        "coint_p": coint_p, "adf_p": coint_p, "ssd": ssd,
        "half_life": half_life,
        "half_life_tradable": tradable_hl,
        "convergence_rate": conv_rate, "n_excursions": n_exc,
        "spread_mean": spread_mean, "spread_std": spread_std,
        "n_bars": len(window), "formation_end": str(window[-1].date()),
    }


def _stability(short_close: pd.Series, long_close: pd.Series,
               formation_window: int, step: int = STABILITY_STEP,
               max_windows: int = STABILITY_MAX_WINDOWS) -> dict:
    """Out-of-sample record from earlier history: form the pair on each
    earlier `formation_window` (ending `step`, 2*step, ... bars before
    the current one), then look at the `step` bars that followed with
    THAT window's frozen stats, and at the formation `step` bars later.
        stab_coint      of windows cointegrated (p < ADF_P_GATE), the
                        share still cointegrated one window later
        stab_hedge      share of consecutive windows whose hedge ratio
                        stayed within +/-STABILITY_HEDGE_TOL
        stab_half_life  of windows with a tradable half-life, the share
                        still tradable one window later
        oos_convergence |z| >= 2 excursions inside the out-of-sample
                        bars that reverted to |z| <= 0.5 within 20 bars
        oos_std_ratio   median out-of-sample spread std / formation std
                        (above ~1.5: the spread got wider than formed)
    None (not 0) where there was nothing to measure."""
    n = len(short_close)
    ends = [n - step * k for k in range(0, max_windows + 1)
            if n - step * k - formation_window >= 0]
    empty = {c: None for c in _STABILITY_COLUMNS}
    empty["stab_windows"] = 0
    if len(ends) < 2:
        return empty
    fits = {}
    for e in ends:
        s = short_close.iloc[e - formation_window:e]
        l = long_close.iloc[e - formation_window:e]
        hr, ic, p, spread = _engle_granger(s, l)
        hl = _half_life(spread)
        fits[e] = {"hr": hr, "ic": ic, "p": p, "mean": float(spread.mean()),
                   "std": float(spread.std()),
                   "hl_ok": hl is not None and
                   HALF_LIFE_BAND[0] <= hl <= HALF_LIFE_BAND[1]}
    coint_kept = coint_n = hedge_kept = hl_kept = hl_n = 0
    reverted = excursions = 0
    ratios = []
    for e in ends[1:]:                       # an earlier window ...
        f, nxt = fits[e], fits[e + step]     # ... and the one after it
        if f["p"] < ADF_P_GATE:
            coint_n += 1
            coint_kept += nxt["p"] < ADF_P_GATE
        if f["hr"] and abs(nxt["hr"] / f["hr"] - 1) <= STABILITY_HEDGE_TOL:
            hedge_kept += 1
        if f["hl_ok"]:
            hl_n += 1
            hl_kept += nxt["hl_ok"]
        if f["std"]:
            # excursions STARTING in the test bars; each still gets its
            # full 20-bar lookahead (into later bars where they exist),
            # so late-window excursions aren't cut short and miscounted
            end = min(n, e + step + CONVERGENCE_LOOKAHEAD)
            spread = (np.log(short_close.iloc[e:end])
                      - (f["ic"] + f["hr"] * np.log(long_close.iloc[e:end])))
            z = ((spread - f["mean"]) / f["std"]).to_numpy()
            extreme = np.abs(z) >= CONVERGENCE_ENTRY_Z
            for i in range(min(step, len(z))):
                if extreme[i] and (i == 0 or not extreme[i - 1]):
                    excursions += 1
                    window = z[i + 1:i + 1 + CONVERGENCE_LOOKAHEAD]
                    reverted += bool(len(window) and
                                     (np.abs(window) <= CONVERGENCE_EXIT_Z).any())
            ratios.append(float(spread.iloc[:step].std()) / f["std"])
    pairs_n = len(ends) - 1
    return {
        "stab_windows": pairs_n,
        "stab_coint": coint_kept / coint_n if coint_n else None,
        "stab_hedge": hedge_kept / pairs_n,
        "stab_half_life": hl_kept / hl_n if hl_n else None,
        "oos_convergence": reverted / excursions if excursions else None,
        "oos_excursions": excursions,
        "oos_std_ratio": float(np.median(ratios)) if ratios else None,
    }


def _shortlist(formed: pd.DataFrame, top: int = STABILITY_SHORTLIST
               ) -> pd.Index:
    """Rows worth an out-of-sample check: the top `top` by distance and
    every pair passing the FDR gate (capped at `top` by q)."""
    by_ssd = formed.nsmallest(top, "ssd").index
    gated = formed[formed["coint_q"] < FDR_Q_GATE].nsmallest(top, "coint_q").index
    return by_ssd.union(gated)


def _stability_task(task) -> tuple[int, dict]:
    idx, short_leg, long_leg, formation_window = task
    panels = _POOL_STATE[0]
    return idx, _stability_for(panels, short_leg, long_leg, formation_window)


def _stability_for(panels, short_leg, long_leg, formation_window) -> dict:
    common = panels[short_leg].index.intersection(panels[long_leg].index)
    s = panels[short_leg].loc[common, "close"]
    l = panels[long_leg].loc[common, "close"]
    ok = s.notna() & l.notna() & (s > 0) & (l > 0)
    return _stability(s[ok], l[ok], formation_window)


# Process-pool state (v0.20.2 parallelization). Set once per worker
# process by `_pool_init` — a `ProcessPoolExecutor` initializer, not a
# per-task argument, so each worker pickles the (slim, liquidity-
# filtered) panels dict exactly once at pool startup rather than once
# per pair. `spawn` (macOS/Windows default) re-imports this module
# fresh in every worker, so this global starts unset there — never
# read except via `_pool_worker`, which only runs inside a worker
# process after `_pool_init` has populated it.
_POOL_STATE: tuple | None = None


def _pool_init(panels: dict[str, pd.DataFrame], fno_symbols: set[str],
               require_fno: bool, formation_window: int) -> None:
    global _POOL_STATE
    _POOL_STATE = (panels, fno_symbols, require_fno, formation_window)


def _pool_worker(task: tuple[str, str, str]) -> dict | None:
    symbol_a, symbol_b, sector = task
    panels, fno_symbols, require_fno, formation_window = _POOL_STATE
    return _form_one_pair(symbol_a, symbol_b, sector, panels, fno_symbols,
                          require_fno, formation_window)


def form_pairs(universe_id: str, panels: dict[str, pd.DataFrame],
               universe_df: pd.DataFrame, min_turnover_cr: float,
               fno_symbols: set[str],
               formation_window: int = FORMATION_WINDOW,
               require_fno: bool = True,
               max_workers: int | None = None) -> pd.DataFrame:
    """One row per surviving candidate pair — both ranking methods'
    stats computed for every row (ranking/filtering by one or the
    other is a presentation choice made downstream, not here). Empty
    DataFrame (with the right columns) if nothing survives, never an
    error for "zero pairs today" — same posture as `run_screen`
    returning an empty result. `require_fno` (default True, matching
    the locked spec's "constraint toggleable but ON by default"): when
    False, pairs with neither leg F&O-eligible are kept rather than
    excluded — see `_resolve_short_long`'s docstring.

    Parallelized (v0.20.2) above `PARALLEL_MIN_CANDIDATES` candidates:
    liquidity is checked once per symbol (not once per pair — the
    original loop re-checked a symbol's liquidity for every sector-mate
    it was paired against, a redundant O(pairs) instead of O(symbols)
    cost, fixed here regardless of which path runs), then the
    Engle-Granger/ADF-dominated per-pair work (~80% of formation's
    measured wall time, profiled at v0.20.0) is distributed across
    `max_workers` processes (default `os.cpu_count()`). `executor.map`
    preserves input order, so parallel and serial output are row-for-
    row identical — verified by `tests/test_pairs.py`'s
    `TestParallelFormation`."""
    _require_sector_data(universe_id, universe_df)
    candidates = _candidate_pairs(universe_df)
    liquid = {s for s, p in panels.items()
             if _passes_liquidity(p, min_turnover_cr)}
    candidates = [(a, b, sector) for a, b, sector in candidates
                 if a in liquid and b in liquid]
    if not candidates:
        return pd.DataFrame(columns=_FORM_COLUMNS)

    if len(candidates) >= PARALLEL_MIN_CANDIDATES:
        slim = {s: panels[s][["close", "turnover_cr"]] for s in liquid}
        workers = max_workers or min(os.cpu_count() or 4, 8)
        with ProcessPoolExecutor(
                max_workers=workers, initializer=_pool_init,
                initargs=(slim, fno_symbols, require_fno, formation_window)
                ) as ex:
            chunksize = max(1, len(candidates) // (workers * 8))
            results = list(ex.map(_pool_worker, candidates,
                                  chunksize=chunksize))
    else:
        results = [_form_one_pair(a, b, sector, panels, fno_symbols,
                                  require_fno, formation_window)
                  for a, b, sector in candidates]
    rows = [r for r in results if r is not None]
    formed = pd.DataFrame(rows, columns=_FORM_COLUMNS)
    if formed.empty:
        return formed
    formed["coint_q"] = bh_qvalues(formed["coint_p"])
    formed["stab_windows"] = 0
    tasks = [(i, formed.at[i, "short_leg"], formed.at[i, "long_leg"],
              formation_window) for i in _shortlist(formed)]
    if len(tasks) >= 50 and len(candidates) >= PARALLEL_MIN_CANDIDATES:
        slim = {s: panels[s][["close"]] for s in liquid}
        workers = max_workers or min(os.cpu_count() or 4, 8)
        with ProcessPoolExecutor(
                max_workers=workers, initializer=_pool_init,
                initargs=(slim, fno_symbols, require_fno, formation_window)
                ) as ex:
            stab = list(ex.map(_stability_task, tasks,
                               chunksize=max(1, len(tasks) // (workers * 4))))
    else:
        stab = [(i, _stability_for(panels, s, l, w)) for i, s, l, w in tasks]
    for i, d in stab:
        for k, v in d.items():
            formed.at[i, k] = v
    return formed


def rank_pairs(formed: pd.DataFrame, method: str = "distance") -> pd.DataFrame:
    """A sorted VIEW of `form_pairs()`'s output — both methods' stats
    already exist on every row; this only orders them. "cointegration"
    additionally filters to the FDR gate (BH q < 0.05), since ranking by
    a p-value that failed the gate isn't a meaningful ordering;
    "distance" does not filter on ADF at all — GGR's own method never
    required cointegration to begin with."""
    if method == "cointegration":
        # v2: gate on the Benjamini-Hochberg q-value (false-discovery
        # control across the whole formation run), sort by p
        gate = (formed["coint_q"] < FDR_Q_GATE if "coint_q" in formed
                else formed["adf_p"] < ADF_P_GATE)
        key = "coint_p" if "coint_p" in formed else "adf_p"
        return formed[gate].sort_values(key).reset_index(drop=True)
    if method == "distance":
        return formed.sort_values("ssd").reset_index(drop=True)
    raise ValueError(f"method must be 'distance' or 'cointegration', "
                     f"got {method!r}")


# ------------------------------------------------------------ cache (v0.18 sidecar pattern)
def _meta_path(universe_id: str):
    return config.pairs_store(universe_id).with_suffix(".meta.json")


def _panel_mtime(universe_id: str) -> float | None:
    store = config.indicator_store(universe_id)
    return store.stat().st_mtime if store.exists() else None


# How often the pairs are re-chosen. Choosing them takes a year of
# history, so one more day barely changes the answer, and on a slow
# machine it is minutes of work. "weekly": keep the pairs until the next
# Saturday REFORM_AT (IST), after the weekly review; their live z-scores
# still move every day. "daily": re-choose after every data update.
REFORM = "weekly"
REFORM_WEEKDAY = 5                   # Saturday
REFORM_AT = (11, 0)                  # IST, after the 10:00 weekly review
_IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def reform_boundary(now: dt.datetime | None = None) -> float:
    """Epoch seconds of the most recent re-forming time (Saturday 11:00
    IST); pairs formed before it are due to be re-chosen."""
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(_IST)
    d = now.date() - dt.timedelta(days=(now.weekday() - REFORM_WEEKDAY) % 7)
    b = dt.datetime.combine(d, dt.time(*REFORM_AT), tzinfo=_IST)
    if b > now:
        b -= dt.timedelta(days=7)
    return b.timestamp()


def formed_at(universe_id: str) -> float | None:
    """When the cached pairs were chosen (epoch seconds), or None."""
    meta_path = _meta_path(universe_id)
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    return meta.get("formed_at") or meta_path.stat().st_mtime


def save(universe_id: str, formed: pd.DataFrame) -> None:
    storage.write_parquet_atomic(formed, config.pairs_store(universe_id),
                                 index=False)
    storage.write_json_atomic(_meta_path(universe_id), {
        "schema_version": SCHEMA_VERSION,
        "panel_mtime": _panel_mtime(universe_id),
        "formed_at": time.time(),
    })


def _load_cached(universe_id: str) -> pd.DataFrame | None:
    meta_path = _meta_path(universe_id)
    path = config.pairs_store(universe_id)
    if not meta_path.exists() or not path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text())
    except (json.JSONDecodeError, OSError):
        return None
    if meta.get("schema_version") != SCHEMA_VERSION:
        return None
    if meta.get("panel_mtime") != _panel_mtime(universe_id):
        if REFORM != "weekly":
            return None
        made = meta.get("formed_at") or meta_path.stat().st_mtime
        if made < reform_boundary():
            return None
    return storage.read_parquet(path)


def load_or_form(universe_id: str, panels: dict[str, pd.DataFrame],
                 universe_df: pd.DataFrame, min_turnover_cr: float,
                 fno_symbols: set[str],
                 formation_window: int = FORMATION_WINDOW,
                 require_fno: bool = True,
                 max_workers: int | None = None) -> pd.DataFrame:
    """Cache HIT: returns the cached formation table, no recomputation
    at all. Cache MISS: forms fresh and writes the cache — mirrors
    `panel_store.load_or_build()` exactly, keyed on the INDICATOR
    cache's own mtime (not the price store's) per ROADMAP Item 21's
    own "same sidecar pattern as v0.18" instruction, since formation
    is itself a downstream function of the indicator panels, not raw
    prices. Like `min_turnover_cr`, `require_fno` is NOT part of the
    cache key — the locked spec's cache-key instruction only names the
    panel mtime — so toggling it on an existing cache hit has no effect
    until the caller forces a rebuild (CLI `pairs form --refresh`)."""
    with _FORM_LOCK:     # the server's warm-up and a page load: form once
        cached = _load_cached(universe_id)
        if cached is not None:
            return cached
        # The web server and the bot both ask after an update: the second
        # waits for the first and reads its result instead of forming too.
        try:
            with storage.file_lock(f"pairs-{universe_id}", wait=1800):
                cached = _load_cached(universe_id)
                if cached is not None:
                    return cached
                formed = form_pairs(universe_id, panels, universe_df,
                                    min_turnover_cr, fno_symbols,
                                    formation_window, require_fno=require_fno,
                                    max_workers=max_workers)
                save(universe_id, formed)
                return formed
        except storage.Busy:
            pass                 # the other process is stuck: form here
        formed = form_pairs(universe_id, panels, universe_df, min_turnover_cr,
                            fno_symbols, formation_window,
                            require_fno=require_fno, max_workers=max_workers)
        save(universe_id, formed)
        return formed


import threading as _threading  # noqa: E402

_FORM_LOCK = _threading.Lock()


# ------------------------------------------------------------ live screening
def live_state(formed: pd.DataFrame, panels: dict[str, pd.DataFrame],
               entry_z: float = ENTRY_Z) -> pd.DataFrame:
    """Every formed pair with its current z against the frozen
    formation stats (see `screen_pairs`), without the |z| filter."""
    return screen_pairs(formed, panels, entry_z=entry_z, keep_all=True)


def screen_pairs(formed: pd.DataFrame, panels: dict[str, pd.DataFrame],
                 entry_z: float = ENTRY_Z,
                 keep_all: bool = False) -> pd.DataFrame:
    """Current z-score for every formed pair, against the FROZEN
    formation mean/std/hedge_ratio (never recomputed live — the same
    "frozen at signal/formation time" discipline `cohorts.py` uses).
    Only pairs with |z_now| >= entry_z are returned. Direction: z > 0
    means the short leg (F&O-eligible by construction) is priced rich
    relative to the model — short it, long the other leg, tradeable.
    z < 0 means the mean-reversion trade would need to short the LONG
    leg instead, which isn't F&O-eligible — shown but flagged
    UNTRADEABLE-THIS-SIDE, never silently dropped (the whole point of
    surfacing it is so a trader doesn't have to independently notice
    the setup is unexecutable)."""
    if formed.empty:
        return formed.assign(z_now=[], direction=[], tradeable=[],
                             days_in_signal=[])
    out_rows = []
    for _, row in formed.iterrows():
        short_leg, long_leg = row["short_leg"], row["long_leg"]
        if short_leg not in panels or long_leg not in panels:
            continue
        common = panels[short_leg].index.intersection(panels[long_leg].index)
        if not len(common):
            continue
        close_short = panels[short_leg].loc[common, "close"]
        close_long = panels[long_leg].loc[common, "close"]
        spread = spread_series(row, close_short, close_long).dropna()
        if not row["spread_std"] or spread.empty:
            continue
        z = (spread - row["spread_mean"]) / row["spread_std"]
        z_now = float(z.iloc[-1])
        if abs(z_now) < entry_z and not keep_all:
            continue
        tradeable = bool(z_now > 0)
        direction = (f"short {short_leg} / long {long_leg}" if tradeable
                    else f"UNTRADEABLE-THIS-SIDE (would need to short "
                         f"{long_leg}, not F&O-eligible)")
        extreme = (z.abs() >= entry_z).to_numpy()
        days_in_signal = 0
        for v in extreme[::-1]:
            if not v:
                break
            days_in_signal += 1
        r = row.to_dict()
        r.update(z_now=round(z_now, 3), direction=direction,
                 tradeable=tradeable, days_in_signal=days_in_signal,
                 signal=abs(z_now) >= entry_z,
                 short_close=float(close_short.iloc[-1]),
                 long_close=float(close_long.iloc[-1]),
                 z_trajectory=[round(float(v), 3) for v in z.tail(60)])
        out_rows.append(r)
    return pd.DataFrame(out_rows)


def pair_evidence(row: dict) -> dict:
    """Evidence trail for one pair — NOT `explain.py`'s condition
    pass/fail shape (pairs aren't a boolean DSL condition, they're
    ranked discovery/screening output), a dedicated shape instead."""
    return {
        "pair": f"{row['short_leg']} / {row['long_leg']}",
        "sector": row["sector"],
        "short_leg": row["short_leg"], "long_leg": row["long_leg"],
        "hedge_ratio": round(row["hedge_ratio"], 4),
        "coint_p": _r(row.get("coint_p", row.get("adf_p")), 4),
        "coint_q": _r(row.get("coint_q"), 4),
        # legacy key for the v1 page: since v2 this is the Engle-Granger p
        "adf_p": _r(row.get("coint_p", row.get("adf_p")), 4),
        "ssd": round(row["ssd"], 4),
        "half_life": (round(row["half_life"], 1)
                     if row["half_life"] is not None else None),
        "half_life_tradable": row["half_life_tradable"],
        "convergence_rate": (round(row["convergence_rate"], 3)
                            if row.get("convergence_rate") is not None
                            else None),
        "n_excursions": row["n_excursions"],
        "spread_mean": round(row["spread_mean"], 4),
        "spread_std": round(row["spread_std"], 4),
        "formation_end": row["formation_end"],
        "z_now": row.get("z_now"), "direction": row.get("direction"),
        "tradeable": row.get("tradeable"),
        "days_in_signal": row.get("days_in_signal"),
        **{c: _r(row.get(c), 3) for c in _STABILITY_COLUMNS},
    }


def _r(v, d):
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return round(float(v), d) if isinstance(v, (float, np.floating)) else v


# ------------------------------------------------------------ export
PAIRSTRADER_CSV_COLUMNS = [
    "short_leg", "long_leg", "sector", "hedge_ratio", "intercept",
    "spread_mean", "spread_std", "z_now", "direction", "tradeable",
    "days_in_signal", "half_life", "convergence_rate", "adf_p", "ssd",
    "formation_end", "price_space", "coint_q", "hedge_units",
    "short_lot", "stab_coint", "stab_hedge", "oos_convergence",
]


def export_pairstrader_csv(screened: pd.DataFrame, path) -> None:
    """CSV schema for the pairstrader integration (ROADMAP Item 21's
    "division of labour": pairstrader owns strategy/execution/P&L, this
    is the hand-off). This exact column set is THIS implementation's
    proposal, not yet agreed with the pairstrader repo (that agreement
    is explicitly out of this session's reach — a separate repo this
    session has no access to) — treat as a draft contract until
    confirmed there, same "flag it, don't silently assume" posture as
    every other cross-repo/cross-team boundary in this project."""
    screened = screened.copy()
    # v2: the spread is log(short) - (intercept + hedge_ratio*log(long));
    # hedge_units = long shares per short share at the last close
    screened["price_space"] = "log"
    if {"short_close", "long_close"} <= set(screened.columns):
        screened["hedge_units"] = [
            hedge_units(h, s, l) for h, s, l in zip(
                screened["hedge_ratio"], screened["short_close"],
                screened["long_close"])]
    cols = [c for c in PAIRSTRADER_CSV_COLUMNS if c in screened.columns]
    screened.to_csv(path, columns=cols, index=False)
