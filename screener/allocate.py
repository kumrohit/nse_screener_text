"""Portfolio allocation engine (ROADMAP Item 10).

Turns a ranked list of already-screened symbols + capital + a risk
tolerance into integer-share position sizes. This is a *sizing
calculator with documented methodology*, not a recommendation engine —
that framing holds in this module, the API, and the UI. See
TECHNICAL_DESIGN.md §12d for the full reasoning, including the explicit
non-goals: no mean-variance optimisation (estimation error dominates on
small screened subsets — DeMiguel, Garlappi & Uppal 2009), no Kelly
criterion (drawdown profile unsuitable for discretionary use), no return
forecasts, no auto-execution. Refusing these is a feature, not a gap.

Three sizing methods, all computed against the same ranked symbol list
and the same constraints (position cap, sector cap, min ticket):

  "risk"        — fixed-fractional risk sizing (Van Tharp / Turtle-style):
                  shares sized so a 2xATR(14) stop-out loses exactly
                  risk_pct% of capital.
  "inverse_vol" — naive risk parity: capital weight inversely
                  proportional to ATR% (more capital to calmer names,
                  same idea as the low-volatility literature in
                  LITERATURE.md §6, applied to sizing rather than
                  selection).
  "equal"       — 1/N. Always computed as a `baseline` alongside
                  whichever method the caller requested (unless the
                  caller requested "equal" itself) — DeMiguel, Garlappi
                  & Uppal (2009) found 1/N is the benchmark no optimiser
                  reliably beats out-of-sample on estimated inputs, so
                  it is shown for comparison rather than buried as just
                  another dropdown option.

NaN-ATR names (insufficient history) are excluded with a stated reason,
never sized blind — the same "insufficient data never silently
matches/sizes" discipline as the rest of this codebase.
"""
from __future__ import annotations

import math

import pandas as pd

from . import evaluator

METHODS = ("risk", "inverse_vol", "equal")
RISK_PRESETS = {"conservative": 0.5, "moderate": 1.0, "aggressive": 2.0}

DEFAULT_MAX_POSITIONS = 10
DEFAULT_MAX_POSITION_PCT = 15.0
DEFAULT_SECTOR_CAP_PCT = 30.0
DEFAULT_MIN_TICKET = 5000.0


def _gather_candidates(symbols: list[str], panels: dict[str, pd.DataFrame],
                       sector_by_symbol: pd.Series, max_positions: int,
                       as_of: str | None) -> tuple[list[dict], list[dict]]:
    """Resolve each ranked symbol to (entry price, ATR, sector) as of the
    given date, or an excluded-with-reason entry. Order is preserved —
    the caller's ranking (e.g. by RS percentile) decides who gets
    capital/sector-budget priority when candidates exceed the caps."""
    candidates, excluded = [], []
    for sym in symbols:
        panel = panels.get(sym)
        if panel is None:
            excluded.append({"symbol": sym, "reason": "no price data"})
            continue
        i = evaluator._row_at(panel, as_of)
        if i is None:
            excluded.append({"symbol": sym,
                             "reason": "no data as of this date"})
            continue
        entry = panel["close"].iloc[i]
        atr = panel["atr"].iloc[i]
        atr_pct = panel["atr_pct"].iloc[i]
        if pd.isna(entry) or entry <= 0:
            excluded.append({"symbol": sym, "reason": "no valid close price"})
            continue
        if pd.isna(atr) or atr <= 0:
            excluded.append({
                "symbol": sym,
                "reason": "ATR unavailable (insufficient history) — "
                         "never sized blind",
            })
            continue
        turnover = (panel["turnover_cr"].iloc[max(0, i - 19): i + 1].median()
                    if "turnover_cr" in panel.columns else float("nan"))
        candidates.append({
            "symbol": sym, "entry": float(entry), "atr": float(atr),
            "atr_pct": float(atr_pct) if pd.notna(atr_pct) else None,
            "sector": _sector_label(sector_by_symbol.get(sym)),
            "turnover_cr": float(turnover) if pd.notna(turnover) else None,
            "gap_pct": _gap_down_p95(panel, i),
        })
    return candidates, excluded


GAP_WINDOW = 250
GAP_QUANTILE = 0.95


def _gap_down_p95(panel: pd.DataFrame, i: int) -> float:
    """95th percentile of overnight gap-downs (1 - open / prior close,
    gap-ups count as 0) over the last GAP_WINDOW bars up to row i, in %.
    A stop-loss order can't fill above the next open: a stock that gaps
    through the stop loses more than the stop distance."""
    lo = max(1, i - GAP_WINDOW + 1)
    o = panel["open"].iloc[lo: i + 1].to_numpy(dtype=float)
    pc = panel["close"].iloc[lo - 1: i].to_numpy(dtype=float)
    if len(o) < 20:
        return 0.0
    gaps = pd.Series(1 - o / pc).clip(lower=0).dropna()
    return round(100 * float(gaps.quantile(GAP_QUANTILE)), 3) if len(gaps) else 0.0


UNCLASSIFIED = "Unclassified"


def _sector_label(raw) -> str:
    """Missing/NaN sector -> one shared, capped "Unclassified" bucket.
    NaN used to escape the sector cap entirely (each NaN its own key),
    while a symbol absent from the universe fell into a "—" bucket."""
    return raw if isinstance(raw, str) and raw.strip() else UNCLASSIFIED


def _risk_per_share(c: dict, realistic: bool) -> float:
    """Loss per share if stopped out. Classic: the 2xATR stop distance.
    Realistic (v2): stop distance + the stock's p95 overnight gap-down
    (stop gapped through) + round-trip costs per share."""
    stop = 2 * c["atr"]
    if not realistic:
        return stop
    from . import costs
    gap = c["entry"] * c.get("gap_pct", 0.0) / 100
    rt = c["entry"] * (costs.buy_cost_rate(c.get("turnover_cr"))
                       + costs.buy_cost_rate(c.get("turnover_cr")))
    return stop + gap + rt


def _target_values(candidates: list[dict], capital: float, method: str,
                   risk_pct: float, max_positions: int,
                   realistic: bool = False) -> None:
    """Mutates each candidate in place: sets target_value (pre-cap ₹
    the method would deploy) and a rationale prefix describing how.
    Weights are sized for the `max_positions` slots; a ranked name
    further down only takes a slot an excluded name above it left."""
    n = min(len(candidates), max_positions)
    if method == "equal":
        weight = 1.0 / n
        for c in candidates:
            c["target_value"] = capital * weight
            c["weight_note"] = f"equal weight 1/{n} ({weight * 100:.1f}%)"
    elif method == "inverse_vol":
        inv = [(1.0 / c["atr_pct"]) if c["atr_pct"] else 0.0
              for c in candidates]
        total = sum(inv[:n])
        for c, iv in zip(candidates, inv):
            w = (iv / total) if total else 1.0 / n
            c["target_value"] = capital * w
            c["weight_note"] = (f"inverse-vol weight {w * 100:.1f}% "
                               f"(ATR% {c['atr_pct']:.2f})")
    else:  # "risk"
        risk_amount = capital * risk_pct / 100
        for c in candidates:
            c["stop_distance"] = 2 * c["atr"]
            c["risk_per_share"] = _risk_per_share(c, realistic)
            shares_raw = (math.floor(risk_amount / c["risk_per_share"])
                         if c["risk_per_share"] > 0 else 0)
            c["target_value"] = shares_raw * c["entry"]
            c["risk_amount"] = risk_amount


def _apply_caps_and_build(candidates: list[dict], capital: float,
                          method: str, max_position_pct: float,
                          sector_cap_pct: float, min_ticket: float,
                          excluded: list[dict],
                          max_positions: int, realistic: bool = False,
                          heat_cap_pct: float | None = None) -> list[dict]:
    from . import costs as _costs
    heat_budget = (capital * heat_cap_pct / 100) if heat_cap_pct else None
    heat_used = 0.0
    max_position_value = capital * max_position_pct / 100
    sector_budget = capital * sector_cap_pct / 100
    sector_deployed: dict[str, float] = {}
    capital_deployed = 0.0
    positions = []

    for c in candidates:
        if len(positions) >= max_positions:
            excluded.append({"symbol": c["symbol"],
                             "reason": f"beyond max_positions ({max_positions})"})
            continue
        stop_distance = c.get("stop_distance", 2 * c["atr"])
        cap_reason = None
        target_value = c["target_value"]
        if target_value > max_position_value:
            target_value = max_position_value
            cap_reason = f"{max_position_pct:.0f}% position cap"
        sector = c["sector"]
        room = sector_budget - sector_deployed.get(sector, 0.0)
        if target_value > max(room, 0.0):
            target_value = max(room, 0.0)
            cap_reason = f"{sector_cap_pct:.0f}% sector cap ({sector})"
        # "risk" sizing computes each position independently off the risk
        # budget, with no built-in aggregate cap — without this, enough
        # positions can individually pass the per-position/sector caps
        # while summing to more than the capital actually available (a
        # real gap caught via live 500-symbol testing, not synthetic
        # data: 9 positions capped at ~15% each summed past 100%).
        capital_room = capital - capital_deployed
        if target_value > max(capital_room, 0.0):
            target_value = max(capital_room, 0.0)
            cap_reason = "remaining capital"
        # realistic: entry charges + slippage come out of the same budget,
        # so shares are bought at entry x (1 + buy cost rate)
        unit = c["entry"] * ((1 + _costs.buy_cost_rate(c.get("turnover_cr")))
                             if realistic else 1)
        risk_ps = c.get("risk_per_share") or _risk_per_share(c, realistic)
        shares = math.floor(target_value / unit) if unit > 0 else 0
        if heat_budget is not None and risk_ps > 0:
            heat_room = max(heat_budget - heat_used, 0.0)
            if shares * risk_ps > heat_room:
                shares = math.floor(heat_room / risk_ps)
                cap_reason = f"{heat_cap_pct:g}% portfolio heat cap"
        value = shares * c["entry"]
        if shares <= 0 or value < min_ticket:
            if (shares <= 0 and heat_budget is not None
                    and heat_budget - heat_used < risk_ps):
                reason = (f"portfolio heat cap ({heat_cap_pct:g}%) used up — "
                          f"₹{max(heat_budget - heat_used, 0):,.0f} of risk "
                          f"left, one share risks ₹{risk_ps:,.0f}")
            elif shares <= 0 and capital_room <= 0:
                reason = "capital fully deployed"
            elif shares <= 0 and room <= 0:
                reason = "sector cap exhausted"
            elif shares <= 0:
                reason = "position sizes to zero shares"
            else:
                reason = f"below minimum ticket size (₹{min_ticket:,.0f})"
            excluded.append({"symbol": c["symbol"], "reason": reason})
            continue

        risk_amt = shares * (risk_ps if realistic else stop_distance)
        stop_level = c["entry"] - stop_distance
        pct_of_capital = 100 * value / capital
        rt = _costs.round_trip(value, c.get("turnover_cr")) if realistic else None
        sector_deployed[sector] = sector_deployed.get(sector, 0.0) + value
        capital_deployed += value + (rt["entry"] if rt else 0.0)
        heat_used += risk_amt

        # The rationale must show the arithmetic that actually produced
        # the share count. When a cap binds, the risk formula's raw share
        # count differs from the final one — say so, and show the
        # effective (reduced) risk, or the ledger lies.
        if method == "risk":
            per = risk_ps if realistic else stop_distance
            shares_raw = (math.floor(c["risk_amount"] / per) if per > 0 else 0)
            what = ("risk per share ₹{:,.2f} (stop ₹{:,.2f} + gap {:.2f}% "
                    "+ costs)".format(per, stop_distance, c.get("gap_pct", 0))
                    if realistic else f"stop distance ₹{stop_distance:,.2f}")
            base = (f"risk ₹{c['risk_amount']:,.0f} ÷ {what} "
                    f"= {shares_raw} shares")
            if cap_reason and shares < shares_raw:
                rationale = (f"{base} → {cap_reason} limits to {shares} "
                             f"shares = ₹{value:,.0f} "
                             f"({pct_of_capital:.1f}%); effective risk "
                             f"₹{risk_amt:,.0f}")
            else:
                rationale = (f"{base} = ₹{value:,.0f} "
                             f"({pct_of_capital:.1f}%)")
        else:
            rationale = (f"{c['weight_note']} of ₹{capital:,.0f} ÷ "
                        f"entry ₹{c['entry']:,.2f} = {shares} shares "
                        f"= ₹{value:,.0f} ({pct_of_capital:.1f}%)"
                        + (f" [reduced by {cap_reason}]"
                           if cap_reason else ""))

        positions.append({
            "symbol": c["symbol"], "sector": sector,
            "entry": round(c["entry"], 2), "shares": shares,
            "value": round(value, 2),
            "pct_of_capital": round(pct_of_capital, 2),
            "stop_level": round(stop_level, 2),
            "risk": round(risk_amt, 2),
            "rationale": rationale,
            **({"gap_pct": c.get("gap_pct"),
                "turnover_cr": c.get("turnover_cr"),
                "costs": rt} if realistic else {}),
        })
    return positions


def _summarize(positions: list[dict], capital: float) -> dict:
    deployed = sum(p["value"] for p in positions)
    rt = [p["costs"] for p in positions if p.get("costs")]
    sector_totals: dict[str, float] = {}
    for p in positions:
        sector_totals[p["sector"]] = sector_totals.get(p["sector"], 0.0) \
            + p["value"]
    return {
        "deployed": round(deployed, 2),
        "cash": round(capital - deployed, 2),
        "portfolio_risk": round(sum(p["risk"] for p in positions), 2),
        "largest_sector": (max(sector_totals, key=sector_totals.get)
                          if sector_totals else None),
        "n_positions": len(positions),
        **({"round_trip_costs": round(sum(r["total"] for r in rt), 2),
            "entry_costs": round(sum(r["entry"] for r in rt), 2),
            "cash": round(capital - deployed - sum(r["entry"] for r in rt), 2),
            "heat_pct": round(100 * sum(p["risk"] for p in positions)
                              / capital, 2)} if rt else {}),
    }


def _run_method(symbols: list[str], panels: dict[str, pd.DataFrame],
                sector_by_symbol: pd.Series, capital: float, method: str,
                risk_pct: float, max_positions: int, max_position_pct: float,
                sector_cap_pct: float, min_ticket: float,
                as_of: str | None, realistic: bool = False,
                heat_cap_pct: float | None = None) -> dict:
    candidates, excluded = _gather_candidates(
        symbols, panels, sector_by_symbol, max_positions, as_of)
    if not candidates:
        return {"method": method, "positions": [], "excluded": excluded,
               "summary": _summarize([], capital)}
    _target_values(candidates, capital, method, risk_pct, max_positions,
                   realistic)
    positions = _apply_caps_and_build(
        candidates, capital, method, max_position_pct, sector_cap_pct,
        min_ticket, excluded, max_positions, realistic, heat_cap_pct)
    return {"method": method, "positions": positions, "excluded": excluded,
           "summary": _summarize(positions, capital)}


def allocate(symbols: list[str], panels: dict[str, pd.DataFrame],
            universe: pd.DataFrame | None, capital: float,
            method: str = "risk", risk_pct: float = 1.0,
            max_positions: int = DEFAULT_MAX_POSITIONS,
            max_position_pct: float = DEFAULT_MAX_POSITION_PCT,
            sector_cap_pct: float = DEFAULT_SECTOR_CAP_PCT,
            min_ticket: float = DEFAULT_MIN_TICKET,
            as_of: str | None = "latest",
            realistic: bool = False,
            heat_cap_pct: float | None = None) -> dict:
    """(ranked symbols, panels, universe, capital, params) -> allocation
    table + summary + an always-computed equal-weight baseline for
    comparison. `symbols` must already be ranked by whatever priority
    the caller wants (e.g. RS percentile) — this module doesn't re-rank."""
    if method not in METHODS:
        raise ValueError(
            f"method must be one of {METHODS}, got {method!r}")
    if capital <= 0:
        raise ValueError("capital must be positive")
    if risk_pct <= 0:
        raise ValueError("risk_pct must be positive")

    sector_by_symbol = (universe.set_index("symbol")["industry"]
                        if universe is not None else pd.Series(dtype=str))

    result = _run_method(symbols, panels, sector_by_symbol, capital, method,
                         risk_pct, max_positions, max_position_pct,
                         sector_cap_pct, min_ticket, as_of, realistic,
                         heat_cap_pct)
    result["capital"] = capital

    if method != "equal":
        baseline = _run_method(symbols, panels, sector_by_symbol, capital,
                               "equal", risk_pct, max_positions,
                               max_position_pct, sector_cap_pct, min_ticket,
                               as_of, realistic, heat_cap_pct)
        result["baseline"] = baseline

    return result
