"""Cohort performance engine — window metrics for both forward and
replay cohorts (ROADMAP Item 17, v0.15).

One engine, two callers: a forward cohort's performance defaults its
window to entry_date -> latest bar; a replay cohort gets the exact same
computation with an already-historical, already-long window available
instantly. Nothing here treats the two modes differently — `mode` only
matters for the OOS-scorecard wall in `cohorts.py`, not here.

  Window            open[entry_date] -> close[end_date], end_date
                    resolved to the trading day at-or-before it (same
                    lenient semantics `evaluator._row_at` uses
                    elsewhere) and clamped to the latest bar in the
                    shared universe calendar. `end < entry+1` (no bar
                    strictly after entry) is pending, not zero — the
                    same "no returns until a bar exists" rule Item 16's
                    forward cohorts already use.
  Equity curves     Cohort, baseline (same liquidity-passing universe,
                    `backtest.daily_baseline_returns` — a sibling of
                    Item 16's `compute_baseline`, not a fork of it),
                    and Nifty, all indexed to 100 at entry_date. The
                    cohort's own curve uses open[entry_date] as the 100
                    point (matching the entry convention exactly);
                    baseline/Nifty are indexed to 100 at entry_date's
                    close, since neither has a single "entry price" the
                    way a traded position does — a documented, minor
                    day-0 asymmetry, not an error.
  Stale symbols     Same carry-last-close-forward rule as Item 16 — a
                    symbol that stops trading before end_date is
                    flagged `stale`, never dropped from the weighted
                    aggregate.
  Sharpe            Reported only when the window is >= 60 bars;
                    shorter windows return `None` with an explicit
                    reason rather than an annualised number nobody
                    should trust on a fortnight of data.

`aggregate_current_scorecard()` (ROADMAP Item 29) reuses this same
entry_date -> latest-bar window to give the scorecard a to-date row
alongside its fixed 5/20/60-bar ones — a young cohort that hasn't
reached even the 5-bar milestone yet still contributes here, since
"how far has this one aged" isn't the question it answers. It is
deliberately NOT part of the T1 retirement rule (EVIDENCE_PROTOCOL.md
§2), which stays keyed on the frozen, point-in-time 60-bar milestone —
a live, still-drifting number would make a retirement verdict flap.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import backtest
from . import cohorts as cohorts_mod

MIN_BARS_FOR_SHARPE = 60


def _resolve_window(panels: dict[str, pd.DataFrame], entry_date: str,
                    end_date: str | None
                    ) -> tuple[pd.DatetimeIndex, str] | None:
    """(window_dates, resolved_end_str), or None if pending — end_date
    resolves against the FULL universe calendar (not just the cohort's
    own symbols), matching Item 16's `_milestone_reached` reasoning:
    the shared calendar is what lets staleness be distinguished from
    "hasn't aged that far yet" once individual symbols drop out."""
    all_dates = backtest.common_dates(panels)
    entry_ts = pd.Timestamp(entry_date)
    if end_date is None:
        resolved_end = all_dates[-1]
    else:
        end_ts = pd.Timestamp(end_date)
        idx = all_dates[all_dates <= end_ts]
        if len(idx) == 0:
            return None
        resolved_end = idx[-1]
    if resolved_end <= entry_ts:
        return None
    window = all_dates[(all_dates >= entry_ts) & (all_dates <= resolved_end)]
    return window, str(resolved_end.date())


def _symbol_window(panel: pd.DataFrame, entry_date: str,
                   window_dates: pd.DatetimeIndex
                   ) -> tuple[float, pd.Series, bool] | None:
    """(entry_px, closes-reindexed-to-window-ffilled, stale) for one
    symbol, or None if it never reached entry_date at all."""
    t = cohorts_mod._signal_row(panel, entry_date)
    if t is None:
        return None
    entry_price = panel["open"].iloc[t + 1]
    if pd.isna(entry_price) or entry_price <= 0:
        return None
    closes = panel["close"].reindex(window_dates).ffill()
    if closes.isna().all():
        return None
    stale = panel.index[-1] < window_dates[-1]
    return float(entry_price), closes, stale


def _max_drawdown(curve: pd.Series) -> dict:
    cummax = curve.cummax()
    dd = curve / cummax - 1
    trough_date = dd.idxmin()
    trough_pct = float(dd.min())
    peak_date = curve.loc[:trough_date].idxmax()
    return {"pct": round(trough_pct, 4),
           "peak_date": str(peak_date.date()),
           "trough_date": str(trough_date.date())}


# evaluate_performance is a pure function of the cohort's frozen fields
# and the data; the weekly-review table asked for each cohort once per
# screen and again on every refresh (~2 s, 21 Dec). Results are kept per
# data object (the panels dict) and handed out as copies.
_PERF_CACHE: dict = {}
_PERF_CACHE_MAX = 4000


def evaluate_performance(cohort: dict, panels: dict[str, pd.DataFrame],
                         universe_symbols: list[str],
                         min_turnover_cr: float,
                         end_date: str | None = None,
                         benchmark: pd.Series | None = None,
                         cost_pct: float = backtest.DEFAULT_COST_PCT,
                         daily_baseline: pd.Series | None = None
                         ) -> dict | None:
    import copy
    import json
    key = (id(panels), id(benchmark), len(universe_symbols), float(min_turnover_cr or 0),
           end_date, float(cost_pct),
           json.dumps({k: cohort.get(k) for k in ("cohort_id", "entry_date", "symbols", "weights",
                                                   "mode", "as_of", "status")},
                      sort_keys=True, default=str))
    hit = _PERF_CACHE.get(key)
    if hit is not None and hit[0] is panels:
        return copy.deepcopy(hit[1])
    out = _evaluate_performance(cohort, panels, universe_symbols, min_turnover_cr,
                                end_date, benchmark, cost_pct, daily_baseline)
    if len(_PERF_CACHE) >= _PERF_CACHE_MAX:
        _PERF_CACHE.clear()
    _PERF_CACHE[key] = (panels, out)
    return copy.deepcopy(out)


def _evaluate_performance(cohort: dict, panels: dict[str, pd.DataFrame],
                          universe_symbols: list[str],
                          min_turnover_cr: float,
                          end_date: str | None = None,
                          benchmark: pd.Series | None = None,
                          cost_pct: float = backtest.DEFAULT_COST_PCT,
                          daily_baseline: pd.Series | None = None
                          ) -> dict | None:
    """The locked metric set (ROADMAP Item 17): cumulative return g/n,
    excess vs. the same-entry-date universe baseline and vs. Nifty,
    annualised vol, max drawdown with dates, hit rates, best/worst
    contributors, and an equity curve — computed identically for a
    forward cohort (default end = latest bar) or a replay cohort
    (any end up to data availability). Returns None if the cohort is
    still pending, or if `end_date` resolves to no evaluable window.

    `daily_baseline` lets a caller evaluating many cohorts back-to-back
    (e.g. `aggregate_current_scorecard`) pass in one already-computed
    `backtest.daily_baseline_returns(...)` instead of this function
    recomputing it from scratch every call — that scan is O(universe
    size) (a liquidity series per symbol over its full history), so
    redoing it per cohort was the measured cost of ROADMAP Item 29's
    scorecard row on a spec with many cohorts. Single-cohort callers
    (the webapp/CLI performance panel) are unaffected: omitting it
    computes it internally exactly as before."""
    if cohort["status"] == cohorts_mod.STATUS_PENDING or cohort["entry_date"] is None:
        return None
    symbols = list(cohort["symbols"])
    weights = cohort["weights"]["by_symbol"]
    entry_date = cohort["entry_date"]

    resolved = _resolve_window(panels, entry_date, end_date)
    if resolved is None:
        return None
    window_dates, resolved_end = resolved

    per_symbol: dict[str, dict] = {}
    curves: dict[str, pd.Series] = {}
    weight_total = 0.0
    for sym in symbols:
        panel = panels.get(sym)
        if panel is None:
            continue
        sw = _symbol_window(panel, entry_date, window_dates)
        if sw is None:
            continue
        entry_px, closes, stale = sw
        end_px = float(closes.iloc[-1])
        if pd.isna(end_px):
            continue
        ret_gross = end_px / entry_px - 1
        ret_net = ret_gross - cost_pct / 100
        w = weights.get(sym, 0.0)
        weight_total += w
        sym_curve = 100 * closes / entry_px
        curves[sym] = sym_curve
        per_symbol[sym] = {
            "entry_px": round(entry_px, 2), "end_px": round(end_px, 2),
            "return_gross": round(ret_gross, 4),
            "return_net": round(ret_net, 4),
            "weight": w, "stale": stale,
            "max_drawdown": _max_drawdown(sym_curve),
        }
    if not curves or weight_total <= 0:
        return None

    # weighted cohort equity curve, renormalized to the symbols that
    # actually resolved (same renormalization Item 16's milestone
    # aggregate already uses when some symbols return None) — the set
    # of resolved symbols is fixed for the whole window (staleness only
    # changes which values are carried-forward, not membership), so one
    # fixed per-symbol multiplier applies across every date.
    frame = pd.DataFrame(curves)
    w_series = pd.Series({s: weights.get(s, 0.0) / weight_total
                          for s in curves})
    cohort_curve = frame.mul(w_series, axis=1).sum(axis=1)

    gross = float(cohort_curve.iloc[-1] / 100 - 1)
    net = gross - cost_pct / 100

    baseline_ret = (daily_baseline if daily_baseline is not None else
                   backtest.daily_baseline_returns(
                       panels, universe_symbols, min_turnover_cr))
    base_window = baseline_ret.reindex(window_dates).fillna(0.0)
    base_window.iloc[0] = 0.0  # entry_date is the "100" point, not a move
    baseline_curve = 100 * (1 + base_window).cumprod()
    baseline_gross = float(baseline_curve.iloc[-1] / 100 - 1)
    baseline_net = baseline_gross - cost_pct / 100

    nifty_curve = None
    nifty_gross = nifty_net = None
    if benchmark is not None:
        px = benchmark.reindex(window_dates).ffill().bfill()
        if px.notna().any():
            nifty_curve = 100 * px / px.iloc[0]
            nifty_gross = float(nifty_curve.iloc[-1] / 100 - 1)
            nifty_net = nifty_gross - cost_pct / 100

    daily_rets = cohort_curve.pct_change(fill_method=None).dropna()
    n_bars = len(window_dates)
    vol = (float(daily_rets.std() * np.sqrt(252))
          if len(daily_rets) > 1 else None)
    if n_bars >= MIN_BARS_FOR_SHARPE and daily_rets.std():
        sharpe = float(daily_rets.mean() / daily_rets.std() * np.sqrt(252))
        sharpe_note = None
    else:
        sharpe = None
        sharpe_note = "window too short (<60 bars)"

    max_dd = _max_drawdown(cohort_curve)

    for s, v in per_symbol.items():
        v["excess_gross"] = round(v["return_gross"] - baseline_gross, 4)
        v["excess_net"] = round(v["return_net"] - baseline_net, 4)
        # renormalized weight (w_series), not the raw stored weight, so
        # contributions sum exactly to the cohort's own gross return
        # even when some symbols didn't resolve and weight_total < 1.
        v["contribution_gross"] = round(
            float(w_series.get(s, 0.0)) * v["return_gross"], 4)

    symbol_rets = [v["return_gross"] for v in per_symbol.values()]
    hit_rate_positive = float(np.mean([r > 0 for r in symbol_rets]))
    hit_rate_vs_baseline = float(np.mean(
        [r > baseline_gross for r in symbol_rets]))

    contributors = sorted(
        ({"symbol": s, "weight": v["weight"],
          "contribution_gross": v["contribution_gross"],
          "return_gross": v["return_gross"],
          "max_drawdown_pct": v["max_drawdown"]["pct"]}
         for s, v in per_symbol.items()),
        key=lambda c: c["contribution_gross"], reverse=True)

    return {
        "entry_date": entry_date, "end_date": resolved_end,
        "n_bars": n_bars,
        "gross": round(gross, 4), "net": round(net, 4),
        "excess_gross_baseline": round(gross - baseline_gross, 4),
        "excess_net_baseline": round(net - baseline_net, 4),
        "excess_gross_nifty": (round(gross - nifty_gross, 4)
                               if nifty_gross is not None else None),
        "excess_net_nifty": (round(net - nifty_net, 4)
                             if nifty_net is not None else None),
        "annualized_vol": round(vol, 4) if vol is not None else None,
        "max_drawdown": max_dd,
        "sharpe": round(sharpe, 3) if sharpe is not None else None,
        "sharpe_note": sharpe_note,
        "hit_rate_positive": round(hit_rate_positive, 4),
        "hit_rate_vs_baseline": round(hit_rate_vs_baseline, 4),
        "contributors": contributors,
        "per_symbol": per_symbol,
        "equity_curve": {
            "dates": [str(d.date()) for d in window_dates],
            "cohort": [round(float(v), 3) for v in cohort_curve.values],
            "baseline": [round(float(v), 3) for v in baseline_curve.values],
            "nifty": ([round(float(v), 3) for v in nifty_curve.values]
                     if nifty_curve is not None else None),
        },
    }


def aggregate_current_scorecard(cohorts: list[dict],
                                panels: dict[str, pd.DataFrame],
                                universe_symbols: list[str],
                                min_turnover_cr: float) -> dict:
    """Mean/median/hit-rate on excess net, "to date" — same shape as
    `cohorts._aggregate_scorecard_horizons()`'s per-horizon dict, but
    computed from each forward cohort's live entry_date -> latest-bar
    window (`evaluate_performance`, `end_date=None`) instead of a frozen
    5/20/60-bar milestone. A cohort contributes the moment it has any
    bar past entry — it doesn't wait to age into a fixed horizon, so
    this fills in sooner (and keeps moving) where the horizon rows
    would show "insufficient"/pending for a while. Pending cohorts
    (no entry bar yet) are skipped, same as the horizon aggregation.

    Computes the universe-wide daily baseline ONCE and hands it to
    every `evaluate_performance` call (its own `daily_baseline` param)
    instead of letting each cohort recompute it independently — on a
    spec with many cohorts that O(universe size) scan repeated per
    cohort was the measured cost of this row (ROADMAP Item 29)."""
    results = []
    n_names = 0
    active = [c for c in cohorts
             if c.get("status") != cohorts_mod.STATUS_PENDING
             and c["entry_date"] is not None]
    daily_baseline = (backtest.daily_baseline_returns(
        panels, universe_symbols, min_turnover_cr) if active else None)
    for c in active:
        perf = evaluate_performance(c, panels, universe_symbols, min_turnover_cr,
                                    daily_baseline=daily_baseline)
        if perf is None:
            continue
        results.append(perf)
        n_names += len(c["symbols"])
    excess_vals = [r["excess_net_baseline"] for r in results]
    if n_names < cohorts_mod.MIN_SCORECARD_NAMES or not excess_vals:
        return {"n_cohorts": len(results), "n_names": n_names,
               "insufficient": True, "mean_excess_net": None,
               "median_excess_net": None, "hit_rate": None}
    arr = np.array(excess_vals)
    return {"n_cohorts": len(results), "n_names": n_names,
           "insufficient": False,
           "mean_excess_net": round(float(arr.mean()), 4),
           "median_excess_net": round(float(np.median(arr)), 4),
           "hit_rate": round(float((arr > 0).mean()), 4)}
