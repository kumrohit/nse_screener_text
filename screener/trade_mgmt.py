"""Trade management for cohorts: ATR stops and pyramiding (2026-12-15).

A cohort (screener/cohorts.py) answers "did these names go up?" by
holding each one from open[entry_date] to a horizon. This module
replays the same names, same entry, same window under explicit trade
management rules, so the question becomes "would managing them with
an ATR stop, a trailing exit or a pyramid have done better than just
holding, after costs?"

Why these rules, and what the research says (sources in the README):

  * Stops only help when returns persist. Kaminski & Lo (2014) show a
    stop-loss rule cannot add expected return under a random walk, and
    can when returns are positively autocorrelated (momentum). Lo &
    Remorov (2017), on individual US stocks, find tight stops
    underperform buy-and-hold mainly through trading costs; wide stops
    do better and can match it on a risk-adjusted basis. Han, Zhou &
    Zhu (2016) find 10% stops cut momentum's worst monthly loss from
    about -50% to about -11% (gross of costs). Clare et al. (2013) find
    popular stop rules added nothing to an S&P 500 trend rule. So: wide,
    volatility-scaled stops only, costs always on, and the "hold" row
    is always shown next to them.
  * ATR stops (Wilder's average true range) scale the stop distance to
    each stock's own volatility. The Turtle rules (Faith, "Way of the
    Turtle") use N = 20-day ATR, a 2N stop, add a unit every 1/2 N up
    to 4 units, and raise every unit's stop to 2N below the latest add;
    System 2 exits on a 20-day low. LeBeau's chandelier exit trails
    3 ATR(22) below the highest high since entry.
  * Pyramiding adds exposure only to positions that are working, which
    makes outcomes more right-skewed and larger in both directions when
    a trend reverses after the last add. Its value depends on trends
    persisting after entry, which is exactly what a cohort can test.

Execution model (deliberately conservative):

  Entry          open[entry_date], the cohort convention. N (ATR) and
                 turnover are measured on the signal bar before it and
                 then frozen for the stop distance and add spacing.
  Stops          'intraday' (default): a resting stop order. If the bar
                 opens through the stop, the fill is the open (a gap
                 costs more than the stop); otherwise the stop price.
                 'close': exit at the next open after a close below the
                 stop (Lo & Remorov find a one-day delay slightly
                 better for tight stops).
  Adds           buy-stop orders at each add level; a gap above the
                 level fills at the open. If one bar reaches both an
                 add level and the stop, the add is assumed to fill
                 first and then be stopped out (the worse order).
  Trailing       updated after each close from data up to that close,
                 used from the next bar: no look-ahead.
  Costs          Zerodha delivery charges + turnover-tiered slippage
                 (screener/costs.py) on every buy and sell.
  End            a position still open at the window end is valued at
                 that close, net of selling costs ('open' in the log).
                 A stock that stopped trading is valued at its last
                 close ('stale'), never dropped.

Units: returns are per rupee of the first unit (so 'hold' is the
cohort's own return net of costs); R is P&L over 2 x N per share, the
same risk unit for every rule set; peak units / peak capital show how
much more money pyramiding put to work.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace

import numpy as np
import pandas as pd

from . import backtest, costs

R_ATR_MULT = 2.0             # 1R = 2 x N at entry, for every rule set
MIN_NAMES = 20               # below this, aggregates are flagged thin


@dataclass(frozen=True)
class Rules:
    key: str
    label: str
    stop_mult: float | None = None     # initial stop: entry - stop_mult x N
    trail: str | None = None           # None | "chandelier" | "turtle"
    trail_mult: float = 3.0            # chandelier: highest high - trail_mult x ATR
    channel_exit: int | None = None    # exit below the lowest low of n bars
    add_step: float | None = None      # add a unit every add_step x N
    max_units: int = 1
    add_size: str = "equal"            # "equal" | "halving"
    trigger: str = "intraday"          # "intraday" | "close"
    atr_period: int = 20

    def describe(self) -> str:
        parts = []
        if self.stop_mult:
            parts.append(f"stop {self.stop_mult:g} ATR({self.atr_period}) below entry")
        if self.trail == "chandelier":
            parts.append(f"trailing {self.trail_mult:g} ATR below the highest high since entry")
        if self.trail == "turtle" and self.add_step:
            parts.append(f"stop raised to {self.stop_mult:g} ATR below each add")
        if self.channel_exit:
            parts.append(f"exit on a {self.channel_exit}-day low")
        if self.add_step and self.max_units > 1:
            size = "equal units" if self.add_size == "equal" else "each add half the last"
            parts.append(f"add every {self.add_step:g} ATR up to {self.max_units} units ({size})")
        if self.stop_mult or self.trail or self.channel_exit:
            parts.append("stops fill intraday (gap: at the open)" if self.trigger == "intraday"
                         else "exit at the next open after a close below the stop")
        return "; ".join(parts) or "buy at the open, hold to the end of the window"


PRESETS: dict[str, Rules] = {r.key: r for r in (
    Rules("hold", "Hold"),
    Rules("atr_stop", "Fixed 2 ATR stop", stop_mult=2.0),
    Rules("chandelier", "Chandelier 3 ATR", stop_mult=3.0, trail="chandelier",
          trail_mult=3.0, atr_period=22),
    Rules("turtle", "Turtle: 2N stop, +1 unit every ½N (max 4)", stop_mult=2.0,
          trail="turtle", channel_exit=20, add_step=0.5, max_units=4),
    Rules("chandelier_pyramid", "Chandelier + pyramid (every 1N, halving)",
          stop_mult=3.0, trail="chandelier", trail_mult=3.0, atr_period=22,
          add_step=1.0, max_units=3, add_size="halving"),
)}


def custom_rules(**kw) -> Rules:
    """A user-defined rule set; unknown or out-of-range values are
    clamped to sensible bounds rather than rejected."""
    base = Rules("custom", "Your rules")
    clean = {}
    if kw.get("stop_mult") is not None:
        clean["stop_mult"] = float(np.clip(kw["stop_mult"], 0.5, 10))
    if kw.get("trail") in ("chandelier", "turtle"):
        clean["trail"] = kw["trail"]
    if kw.get("trail_mult") is not None:
        clean["trail_mult"] = float(np.clip(kw["trail_mult"], 0.5, 10))
    if kw.get("channel_exit"):
        clean["channel_exit"] = int(np.clip(kw["channel_exit"], 5, 100))
    if kw.get("add_step"):
        clean["add_step"] = float(np.clip(kw["add_step"], 0.25, 5))
    if kw.get("max_units"):
        clean["max_units"] = int(np.clip(kw["max_units"], 1, 6))
    if kw.get("add_size") in ("equal", "halving"):
        clean["add_size"] = kw["add_size"]
    if kw.get("trigger") in ("intraday", "close"):
        clean["trigger"] = kw["trigger"]
    if kw.get("atr_period"):
        clean["atr_period"] = int(np.clip(kw["atr_period"], 5, 100))
    return replace(base, **clean)


# ------------------------------------------------------------------ helpers
def wilder_atr(panel: pd.DataFrame, n: int) -> pd.Series:
    pc = panel["close"].shift(1)
    tr = pd.concat([panel["high"] - panel["low"], (panel["high"] - pc).abs(),
                    (panel["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def _rates(turnover_cr: float | None) -> tuple[float, float]:
    slip = costs.slippage_pct(turnover_cr) / 100
    buy = costs.buy_charges(1e6)["total"] / 1e6 + slip
    # the flat DP charge is per sell, not per rupee: ignored here
    sell = (costs.sell_charges(1e6)["total"] - costs.RATES["dp_per_sell"]) / 1e6 + slip
    return buy, sell


# ------------------------------------------------------------------ one position
def _cached(cache, key, fn):
    if cache is None:
        return fn()
    if key not in cache:
        cache[key] = fn()
    return cache[key]


def simulate(panel: pd.DataFrame, entry_date, end_date, rules: Rules,
             cache: dict | None = None) -> dict | None:
    """One stock, one rule set. None if the stock has no bar on
    entry_date or no ATR history before it."""
    ts = pd.Timestamp(entry_date)
    if ts not in panel.index:
        return None
    t0 = panel.index.get_loc(ts)
    if t0 < 1:
        return None
    end = pd.Timestamp(end_date)
    t_end = int(panel.index.searchsorted(end, side="right")) - 1
    if t_end < t0:
        return None
    stale = panel.index[t_end] < end and t_end == len(panel) - 1
    o = panel["open"].to_numpy(float)
    h = panel["high"].to_numpy(float)
    lo = panel["low"].to_numpy(float)
    c = panel["close"].to_numpy(float)
    pid = id(panel)
    atr_n = _cached(cache, (pid, "atr", rules.atr_period),
                    lambda: wilder_atr(panel, rules.atr_period).to_numpy(float))
    n_atr = atr_n[t0 - 1]
    atr20 = _cached(cache, (pid, "atr", 20),
                    lambda: wilder_atr(panel, 20).to_numpy(float))[t0 - 1]
    entry = o[t0]
    if not np.isfinite(n_atr) or n_atr <= 0 or not np.isfinite(entry) or entry <= 0:
        return None
    r_unit = R_ATR_MULT * (atr20 if np.isfinite(atr20) and atr20 > 0 else n_atr)
    turnover = (panel["turnover_cr"].iloc[max(0, t0 - 20):t0].median()
                if "turnover_cr" in panel else None)
    buy_rate, sell_rate = _rates(None if turnover is None or pd.isna(turnover)
                                 else float(turnover))
    chan = (_cached(cache, (pid, "chan", rules.channel_exit),
                    lambda: panel["low"].rolling(rules.channel_exit,
                                                 min_periods=rules.channel_exit)
                    .min().to_numpy(float)) if rules.channel_exit else None)

    fills: list[tuple[pd.Timestamp, float, float]] = []   # (date, price, shares)
    shares = 0.0
    cash = 0.0                    # realised cash flow (negative = spent)
    paid = 0.0                    # costs
    peak_capital = 0.0

    def buy(i, price, qty):
        nonlocal shares, cash, paid, peak_capital
        fills.append((panel.index[i], float(price), qty))
        shares += qty
        cash -= price * qty
        paid += price * qty * buy_rate
        peak_capital = max(peak_capital, sum(p * q for _, p, q in fills))

    buy(t0, entry, 1.0)
    stop = entry - rules.stop_mult * n_atr if rules.stop_mult else -np.inf
    initial_stop = stop
    stop_src = "initial stop"           # which rule set the current stop
    next_add = (entry + rules.add_step * n_atr
                if rules.add_step and rules.max_units > 1 else np.inf)
    last_size = 1.0
    hh = entry
    exit_i = exit_px = None
    reason = "open"
    pending_close_exit = False
    curve = []
    for i in range(t0, t_end + 1):
        day_open = o[i]
        if pending_close_exit:                 # 'close' trigger: out at this open
            exit_i, exit_px, reason = i, day_open, reason
            break
        if i > t0 and rules.trigger == "intraday" and day_open <= stop:
            exit_i, exit_px = i, day_open
            reason = "gap through stop"
            break
        # adds (buy stops), possibly several on one bar
        while len(fills) < rules.max_units and h[i] >= next_add:
            fill = max(next_add, day_open) if i > t0 else max(next_add, entry)
            size = last_size if rules.add_size == "equal" else last_size / 2
            buy(i, fill, size)
            last_size = size
            if rules.trail == "turtle" and rules.stop_mult:
                raised = fill - rules.stop_mult * n_atr
                if raised > stop:
                    stop, stop_src = raised, "raised stop"
            next_add = fill + rules.add_step * n_atr
        if rules.trigger == "intraday" and lo[i] <= stop:
            exit_i, exit_px = i, min(stop, day_open) if i > t0 else stop
            reason = stop_src
            break
        if rules.trigger == "close" and c[i] < stop:
            reason = stop_src
            if i == t_end:
                exit_i, exit_px = i, c[i]
                break
            pending_close_exit = True
        curve.append((panel.index[i], (cash + shares * c[i] - paid) / entry))
        # update trailing levels for the next bar (data through this close)
        hh = max(hh, h[i])
        if rules.trail == "chandelier" and np.isfinite(atr_n[i]):
            trail = hh - rules.trail_mult * atr_n[i]
            if trail > stop:
                stop, stop_src = trail, "trailing stop"
        if chan is not None and np.isfinite(chan[i]) and i > t0 and chan[i] > stop:
            stop, stop_src = chan[i], "channel exit"
    if exit_i is None:
        exit_i, exit_px = t_end, c[t_end]
        reason = "stale" if stale else "open"
    proceeds = shares * exit_px
    paid += proceeds * sell_rate
    pnl = cash + proceeds - paid
    if curve and curve[-1][0] == panel.index[exit_i]:
        curve[-1] = (panel.index[exit_i], pnl / entry)    # realised, after sell costs
    else:
        curve.append((panel.index[exit_i], pnl / entry))
    path = np.array([v for _, v in curve])
    avg_cost = sum(p * q for _, p, q in fills) / shares
    return {
        "entry_date": str(panel.index[t0].date()), "entry_px": round(entry, 2),
        "atr": round(float(n_atr), 2), "initial_stop": (round(float(initial_stop), 2)
                                                        if np.isfinite(initial_stop) else None),
        "exit_date": str(panel.index[exit_i].date()), "exit_px": round(float(exit_px), 2),
        "exit_reason": reason, "days_held": int(exit_i - t0 + 1),
        "units": len(fills), "shares": round(shares, 4), "avg_cost": round(avg_cost, 2),
        "adds": [{"date": str(d.date()), "px": round(p, 2), "size": q} for d, p, q in fills[1:]],
        "ret": float(pnl / entry), "r": float(pnl / r_unit),
        "costs": float(paid / entry), "peak_capital": float(peak_capital / entry),
        "mfe": float(path.max()) if len(path) else 0.0,
        "mae": float(path.min()) if len(path) else 0.0,
        "curve": [(str(d.date()), float(v)) for d, v in curve],
    }


# ------------------------------------------------------------------ cohorts
def cohort_window(cohort: dict, panels: dict, horizon: int | None):
    """(entry_date, end_date) on the shared calendar: `horizon` bars
    counted from the signal bar like the cohort milestones, or to the
    latest bar when None."""
    dates = backtest.common_dates(panels)
    entry = pd.Timestamp(cohort["entry_date"])
    pos = dates.searchsorted(entry)
    if horizon:
        target = min(pos - 1 + horizon, len(dates) - 1)
        return entry, dates[target], target < pos - 1 + horizon
    return entry, dates[-1], False


def run_cohort(cohort: dict, panels: dict, rule_sets: list[Rules],
               horizon: int | None = None, cache: dict | None = None) -> dict:
    if not cohort.get("entry_date"):
        return {"pending": True}
    cache = {} if cache is None else cache          # ATR/channel per stock, shared
    entry, end, short = cohort_window(cohort, panels, horizon)
    weights = (cohort.get("weights") or {}).get("by_symbol") or {}
    out = {"entry_date": str(entry.date()), "end_date": str(end.date()),
           "horizon": horizon, "horizon_not_reached": short, "strategies": []}
    for rules in rule_sets:
        trades = {}
        for sym in cohort["symbols"]:
            p = panels.get(sym)
            if p is None:
                continue
            res = simulate(p, entry, end, rules, cache)
            if res is not None:
                trades[sym] = res
        out["strategies"].append({"rules": rules, "trades": trades,
                                  "summary": summarize(trades, weights)})
    hold = next((s for s in out["strategies"] if s["rules"].key == "hold"), None)
    for s in out["strategies"]:
        s["summary"]["vs_hold"] = (None if hold is None or s["summary"]["ret"] is None
                                   or hold["summary"]["ret"] is None
                                   else s["summary"]["ret"] - hold["summary"]["ret"])
    return out


def summarize(trades: dict, weights: dict | None = None) -> dict:
    if not trades:
        return {"n": 0, "ret": None, "mean_r": None, "median_r": None,
                "win_rate": None, "worst": None, "best": None, "stopped": None,
                "days_held": None, "peak_capital": None, "ret_on_peak": None,
                "costs": None, "thin": True}
    syms = list(trades)
    w = np.array([float((weights or {}).get(s, 1.0)) for s in syms])
    w = w / w.sum() if w.sum() > 0 else np.full(len(syms), 1 / len(syms))
    ret = np.array([trades[s]["ret"] for s in syms])
    r = np.array([trades[s]["r"] for s in syms])
    peak = np.array([trades[s]["peak_capital"] for s in syms])
    stopped = np.array([trades[s]["exit_reason"] not in ("open", "stale") for s in syms])
    return {
        "n": len(syms), "ret": float(w @ ret), "mean_r": float(r.mean()),
        "median_r": float(np.median(r)), "win_rate": float((ret > 0).mean()),
        "worst": float(ret.min()), "best": float(ret.max()),
        "stopped": float(stopped.mean()),
        "days_held": float(np.mean([trades[s]["days_held"] for s in syms])),
        "peak_capital": float(w @ peak),
        "ret_on_peak": float((w @ ret) / (w @ peak)) if (w @ peak) > 0 else None,
        "costs": float(w @ np.array([trades[s]["costs"] for s in syms])),
        "thin": len(syms) < MIN_NAMES,
    }


def equity_curve(trades: dict, weights: dict | None = None) -> list[tuple[str, float]]:
    """Weighted cohort P&L per rupee of first units, day by day; a
    position's value stays at its realised P&L after it exits."""
    if not trades:
        return []
    series = {}
    for s, t in trades.items():
        series[s] = pd.Series({pd.Timestamp(d): v for d, v in t["curve"]})
    df = pd.DataFrame(series).sort_index().ffill().fillna(0.0)
    w = pd.Series({s: float((weights or {}).get(s, 1.0)) for s in df.columns})
    w = w / w.sum() if w.sum() > 0 else w * 0 + 1 / len(w)
    eq = df.mul(w, axis=1).sum(axis=1)
    return [(str(d.date()), float(v)) for d, v in eq.items()]


def rules_dict(r: Rules) -> dict:
    d = asdict(r)
    d["description"] = r.describe()
    return d


def aggregate(results: list[dict]) -> dict:
    """Pool every name across several cohorts' run_cohort() results:
    {strategy key: summary over all names (equal weight)}."""
    pooled: dict[str, dict] = {}
    labels: dict[str, Rules] = {}
    for res in results:
        for s in res.get("strategies", []):
            key = s["rules"].key
            labels[key] = s["rules"]
            for sym, t in s["trades"].items():
                pooled.setdefault(key, {})[f"{res['entry_date']}:{sym}"] = t
    out = {}
    hold = summarize(pooled.get("hold", {}))
    for key, trades in pooled.items():
        sm = summarize(trades)
        sm["vs_hold"] = (None if sm["ret"] is None or hold["ret"] is None
                         else sm["ret"] - hold["ret"])
        out[key] = {"rules": labels[key], "summary": sm}
    return out
