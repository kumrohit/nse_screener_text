"""Filter DSL — the contract between the NL parser and the evaluator.

A screen is a JSON object:

{
  "logic": "AND" | "OR",
  "conditions": [ <condition>, ... ],
  "as_of": "latest"            # ISO date supported for historical screens
}

Condition types (v1):

1. compare      — {"type":"compare","left":"close","op":">","right":"ema_50"}
                  right may be a field name or a number.
2. proximity    — {"type":"proximity","target":"low","ref":"ema_50",
                   "tolerance_pct":1.5,"lookback":3}
                  True if `target` came within tolerance of `ref` in the
                  last `lookback` bars.
3. trend        — {"type":"trend","direction":"up"|"down"}
                  Canonical definition (up): close > ema_50 > ema_200
                  AND ema_50 slope > 0. Down is the mirror.
4. support_at_ma — {"type":"support_at_ma","ma":"ema_50",
                    "tolerance_pct":1.5,"lookback":3}
                  Canonical "taking support": within the lookback window the
                  low touched the MA (within tolerance) while the close held
                  at/above it, and the latest close is above the MA.
5. cross        — {"type":"cross","fast":"ema_20","slow":"ema_50",
                   "direction":"above"|"below","lookback":3}
6. volume_spike — {"type":"volume_spike","min_ratio":1.5}
7. range        — {"type":"range","field":"rsi","min":40,"max":60}
8. change       — {"type":"change","field":"close","window":21,
                   "op":">","value_pct":10}

Every field name must exist in the indicator panel — validation fails loud
otherwise. This module also renders the compiled screen back to plain
English so the user can confirm the interpretation before trusting results.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

VALID_OPS = {">", ">=", "<", "<="}

KNOWN_FIELDS = {
    "open", "high", "low", "close", "volume",
    "ema_10", "ema_20", "ema_50", "ema_100", "ema_200",
    "ema_10_slope", "ema_20_slope", "ema_50_slope", "ema_100_slope",
    "ema_200_slope",
    "sma_20", "sma_50", "sma_150", "sma_200",
    "sma_20_slope", "sma_50_slope", "sma_150_slope", "sma_200_slope",
    "rsi", "atr", "atr_pct", "adx", "plus_di", "minus_di", "adx_slope",
    "stoch_k", "stoch_d",
    "macd", "macd_signal", "macd_hist",
    "bb_upper", "bb_lower", "bb_width_pct", "kc_upper", "kc_lower",
    "vol_avg_20", "vol_ratio", "turnover_cr",
    "high_52w", "low_52w", "pct_from_52w_high", "pct_from_52w_low",
    "roc_5", "roc_21", "roc_63", "roc_126", "roc_252", "mom_12_1",
    "delivery_pct", "delivery_pct_avg_20", "delivery_ratio",
    "info_discreteness", "id_pos_frac", "id_neg_frac",
}

CONDITION_TYPES = {
    "compare", "proximity", "trend", "support_at_ma", "cross",
    "volume_spike", "range", "change",
    "near_support", "near_resistance", "breakout_resistance",
    "rel_strength",
    "candle", "tight_range", "bb_squeeze", "flat_base",
    "sector", "rs_percentile", "sector_rank", "gap",
    "atr_pct_percentile", "breadth",
    "threshold_cross", "persistence", "divergence",
    "cap_tier",
    "narrow_range", "ttm_squeeze", "vcp",
}

# divergence.oscillator — the oscillators a divergence check can compare
# against a price pivot. Not "stoch_d": %D is already a smoothed average
# of %K, and the book's construction (and this implementation) reads the
# turn off the faster line.
DIVERGENCE_OSCILLATORS = {"rsi", "stoch_k"}

# Basis a `rs_percentile` condition ranks stocks by — see LITERATURE.md §1.
# "return": the existing window-bar simple close return (unchanged
# default). "mom_12_1": Jegadeesh-Titman 12-1 skip-month momentum, ignores
# `window` (mom_12_1 has a fixed 252/21-bar construction).
RS_PERCENTILE_BASES = {"return", "mom_12_1"}

# Nifty 500 universe file's exact industry strings (NSE classification).
# `sector` conditions validate against this so an unmapped adjective fails
# loud instead of matching nothing silently.
KNOWN_SECTORS = {
    "Automobile and Auto Components", "Capital Goods", "Chemicals",
    "Construction", "Construction Materials", "Consumer Durables",
    "Consumer Services", "Diversified", "Fast Moving Consumer Goods",
    "Financial Services", "Healthcare", "Information Technology",
    "Media Entertainment & Publication", "Metals & Mining",
    "Oil Gas & Consumable Fuels", "Power", "Realty", "Services",
    "Telecommunication", "Textiles",
}

# Market-cap tier (SEBI circular SEBI/HO/IMD/DF3/CIR/P/2017/114, 6 Oct
# 2017): large = top 100 by full market cap, mid = next 150 (rank
# 101-250), small = next 250 (rank 251-500) — NSE's own Nifty 100/Midcap
# 150/Smallcap 250 indices directly implement this. nifty500-only, same
# posture as KNOWN_SECTORS (nse_full/nse_etf carry no classification).
KNOWN_CAP_TIERS = {"large", "mid", "small"}

CANDLE_PATTERNS = {
    "inside_bar", "nr7", "bullish_engulfing", "bearish_engulfing",
    "hammer", "shooting_star",
}

# Fields available on the weekly panel (subset — see indicators.compute_weekly_panel)
WEEKLY_FIELDS = {
    "open", "high", "low", "close", "volume",
    "ema_10", "ema_20", "ema_40",
    "ema_10_slope", "ema_20_slope", "ema_40_slope",
    "rsi", "roc_4", "roc_13",
}
# Condition types that accept an optional "timeframe": "daily"|"weekly"
TIMEFRAME_AWARE = {"compare", "range", "trend", "change", "cross"}


class DSLValidationError(ValueError):
    pass


# Keys each condition type may carry besides "type" and "timeframe".
# Anything else is rejected: a misspelt "tolerence_pct" used to be
# ignored silently and the default 1.5 applied (2026-12-12 review).
ALLOWED_KEYS = {
    "compare": {"left", "op", "right"},
    "proximity": {"target", "ref", "tolerance_pct", "lookback"},
    "trend": {"direction"},
    "support_at_ma": {"ma", "tolerance_pct", "lookback"},
    "cross": {"fast", "slow", "direction", "lookback"},
    "volume_spike": {"min_ratio"},
    "range": {"field", "min", "max"},
    "change": {"field", "window", "op", "value_pct"},
    "near_support": {"tolerance_pct"},
    "near_resistance": {"tolerance_pct"},
    "breakout_resistance": {"lookback", "buffer_pct"},
    "rel_strength": {"window", "op", "value_pct"},
    "candle": {"pattern", "lookback"},
    "tight_range": {"bars", "max_range_pct"},
    "bb_squeeze": {"percentile", "lookback"},
    "flat_base": {"bars", "max_range_pct", "max_from_52w_high_pct"},
    "sector": {"in"},
    "rs_percentile": {"window", "basis", "op", "value"},
    "sector_rank": {"window", "top", "bottom"},
    "gap": {"direction", "min_gap_pct", "lookback"},
    "atr_pct_percentile": {"window", "op", "value"},
    "breadth": {"direction"},
    "threshold_cross": {"field", "level", "direction", "lookback"},
    "persistence": {"field", "op", "value", "bars"},
    "divergence": {"kind", "oscillator", "lookback"},
    "cap_tier": {"in"},
    "narrow_range": {"bars"},
    "ttm_squeeze": {"state"},
    "vcp": {"min_contractions", "lookback"},
}
TOP_LEVEL_KEYS = {"logic", "conditions", "as_of", "universe"}

# Bar-count keys: whole numbers >= 1. A negative `change.window` used to
# read FUTURE bars (s.iloc[i + 5]) — look-ahead through validation.
POSITIVE_INT_KEYS = ("lookback", "window", "bars", "min_contractions")
# (min, max) bounds for numeric thresholds; None = unbounded
NUMERIC_BOUNDS = {
    "tolerance_pct": (0, 100), "buffer_pct": (0, 100),
    "min_gap_pct": (0, 100), "max_range_pct": (0, 1000),
    "max_from_52w_high_pct": (0, 100), "min_ratio": (0, None),
    "percentile": (0, 100), "value_pct": (None, None),
    "level": (None, None), "min": (None, None), "max": (None, None),
}
PERCENTILE_VALUE_TYPES = {"rs_percentile", "atr_pct_percentile"}


def _is_num(x: Any) -> bool:
    import math
    return (isinstance(x, (int, float)) and not isinstance(x, bool)
            and math.isfinite(x))


def _check_generic(c: dict) -> None:
    ctype = c["type"]
    extra = set(c) - ALLOWED_KEYS[ctype] - {"type", "timeframe"}
    if extra:
        raise DSLValidationError(
            f"condition {ctype}: unknown key(s) {sorted(extra)}; allowed: "
            f"{sorted(ALLOWED_KEYS[ctype])}")
    for k in POSITIVE_INT_KEYS:
        if k in c and not (isinstance(c[k], int) and not isinstance(c[k], bool)
                           and c[k] >= 1):
            raise DSLValidationError(
                f"condition {ctype}: {k} must be a whole number >= 1, "
                f"got {c[k]!r}")
    for k, (lo, hi) in NUMERIC_BOUNDS.items():
        if k not in c:
            continue
        v = c[k]
        if not _is_num(v):
            raise DSLValidationError(
                f"condition {ctype}: {k} must be a number, got {v!r}")
        if (lo is not None and v < lo) or (hi is not None and v > hi):
            raise DSLValidationError(
                f"condition {ctype}: {k}={v} outside [{lo}, {hi}]")
    if "value" in c:
        if not _is_num(c["value"]):
            raise DSLValidationError(
                f"condition {ctype}: value must be a number, got {c['value']!r}")
        if ctype in PERCENTILE_VALUE_TYPES and not 0 <= c["value"] <= 100:
            raise DSLValidationError(
                f"condition {ctype}: value is a percentile, 0-100, "
                f"got {c['value']}")
    if ctype == "compare" and not isinstance(c["right"], str) \
            and not _is_num(c["right"]):
        raise DSLValidationError(
            f"compare.right must be a field name or a number, "
            f"got {c['right']!r}")


def _check_as_of(as_of: Any) -> None:
    import datetime as _dt
    if as_of in (None, "latest"):
        return
    try:
        _dt.date.fromisoformat(str(as_of))
    except ValueError:
        raise DSLValidationError(
            f"as_of must be 'latest' or YYYY-MM-DD, got {as_of!r}") from None


def _require(cond: dict, keys: list[str]) -> None:
    missing = [k for k in keys if k not in cond]
    if missing:
        raise DSLValidationError(
            f"condition {cond.get('type')}: missing keys {missing}")


def _check_field(name: Any, where: str) -> None:
    if not isinstance(name, str) or name not in KNOWN_FIELDS:
        raise DSLValidationError(
            f"{where}: unknown field '{name}'. "
            f"Must be one of the indicator panel columns.")


def validate(screen: dict) -> dict:
    if not isinstance(screen, dict):
        raise DSLValidationError("screen must be a JSON object")
    logic = screen.get("logic", "AND")
    if logic not in ("AND", "OR"):
        raise DSLValidationError(f"logic must be AND/OR, got {logic!r}")
    conds = screen.get("conditions")
    if not isinstance(conds, list) or not conds:
        raise DSLValidationError("conditions must be a non-empty list")
    extra_top = set(screen) - TOP_LEVEL_KEYS
    if extra_top:
        raise DSLValidationError(
            f"unknown top-level key(s) {sorted(extra_top)}")
    _check_as_of(screen.get("as_of"))

    for c in conds:
        if not isinstance(c, dict):
            raise DSLValidationError(
                f"each condition must be an object, got {c!r}")
        ctype = c.get("type")
        if ctype not in CONDITION_TYPES:
            raise DSLValidationError(f"unknown condition type {ctype!r}")

        tf = c.get("timeframe", "daily")
        if tf not in ("daily", "weekly"):
            raise DSLValidationError(f"timeframe must be daily/weekly, got {tf!r}")
        if tf == "weekly" and ctype not in TIMEFRAME_AWARE:
            raise DSLValidationError(
                f"condition '{ctype}' does not support weekly timeframe")
        fields_ok = WEEKLY_FIELDS if tf == "weekly" else KNOWN_FIELDS

        def _check_field(name, where, _ok=fields_ok, _tf=tf):
            if not isinstance(name, str) or name not in _ok:
                raise DSLValidationError(
                    f"{where}: unknown field '{name}' for {_tf} timeframe.")

        if ctype == "compare":
            _require(c, ["left", "op", "right"])
            _check_field(c["left"], "compare.left")
            if not isinstance(c["right"], (int, float)):
                _check_field(c["right"], "compare.right")
            if c["op"] not in VALID_OPS:
                raise DSLValidationError(f"bad op {c['op']!r}")
        elif ctype == "proximity":
            _require(c, ["target", "ref", "tolerance_pct"])
            _check_field(c["target"], "proximity.target")
            _check_field(c["ref"], "proximity.ref")
        elif ctype == "trend":
            if c.get("direction") not in ("up", "down"):
                raise DSLValidationError("trend.direction must be up/down")
        elif ctype == "support_at_ma":
            _require(c, ["ma"])
            _check_field(c["ma"], "support_at_ma.ma")
        elif ctype == "cross":
            _require(c, ["fast", "slow", "direction"])
            _check_field(c["fast"], "cross.fast")
            _check_field(c["slow"], "cross.slow")
            if c["direction"] not in ("above", "below"):
                raise DSLValidationError("cross.direction must be above/below")
        elif ctype == "volume_spike":
            _require(c, ["min_ratio"])
        elif ctype == "range":
            _require(c, ["field"])
            _check_field(c["field"], "range.field")
            if "min" not in c and "max" not in c:
                raise DSLValidationError("range needs min and/or max")
        elif ctype == "change":
            _require(c, ["field", "window", "op", "value_pct"])
            _check_field(c["field"], "change.field")
            if c["op"] not in VALID_OPS:
                raise DSLValidationError(f"bad op {c['op']!r}")
        elif ctype in ("near_support", "near_resistance"):
            _require(c, ["tolerance_pct"])
        elif ctype == "breakout_resistance":
            pass  # lookback optional, defaults applied in evaluator
        elif ctype == "rel_strength":
            _require(c, ["window", "op", "value_pct"])
            if c["op"] not in VALID_OPS:
                raise DSLValidationError(f"bad op {c['op']!r}")
        elif ctype == "candle":
            _require(c, ["pattern"])
            if c["pattern"] not in CANDLE_PATTERNS:
                raise DSLValidationError(
                    f"unknown candle pattern {c['pattern']!r}; "
                    f"one of {sorted(CANDLE_PATTERNS)}")
        elif ctype == "tight_range":
            _require(c, ["max_range_pct"])
        elif ctype == "bb_squeeze":
            pass  # percentile/lookback have defaults
        elif ctype == "flat_base":
            pass  # all keys have defaults
        elif ctype == "gap":
            _require(c, ["direction"])
            if c["direction"] not in ("up", "down"):
                raise DSLValidationError("gap.direction must be up/down")
        elif ctype == "sector":
            _require(c, ["in"])
            sectors = c["in"]
            if not isinstance(sectors, list) or not sectors:
                raise DSLValidationError("sector.in must be a non-empty list")
            unknown = [s for s in sectors if s not in KNOWN_SECTORS]
            if unknown:
                raise DSLValidationError(
                    f"sector.in: unknown sector(s) {unknown}. "
                    f"Must be one of {sorted(KNOWN_SECTORS)}")
        elif ctype == "rs_percentile":
            _require(c, ["op", "value"])
            if c["op"] not in VALID_OPS:
                raise DSLValidationError(f"bad op {c['op']!r}")
            basis = c.get("basis", "return")
            if basis not in RS_PERCENTILE_BASES:
                raise DSLValidationError(
                    f"rs_percentile.basis must be one of "
                    f"{sorted(RS_PERCENTILE_BASES)}, got {basis!r}")
        elif ctype == "atr_pct_percentile":
            _require(c, ["op", "value"])
            if c["op"] not in VALID_OPS:
                raise DSLValidationError(f"bad op {c['op']!r}")
        elif ctype == "sector_rank":
            has_top, has_bottom = "top" in c, "bottom" in c
            if has_top == has_bottom:
                raise DSLValidationError(
                    "sector_rank needs exactly one of 'top'/'bottom'")
            n = c.get("top", c.get("bottom"))
            if not isinstance(n, int) or n < 1:
                raise DSLValidationError(
                    "sector_rank top/bottom must be a positive integer")
        elif ctype == "breadth":
            if c.get("direction") not in ("positive", "negative"):
                raise DSLValidationError(
                    "breadth.direction must be positive/negative")
        elif ctype == "threshold_cross":
            _require(c, ["field", "level", "direction"])
            _check_field(c["field"], "threshold_cross.field")
            if c["direction"] not in ("above", "below"):
                raise DSLValidationError(
                    "threshold_cross.direction must be above/below")
        elif ctype == "persistence":
            _require(c, ["field", "op", "value", "bars"])
            _check_field(c["field"], "persistence.field")
            if c["op"] not in VALID_OPS:
                raise DSLValidationError(f"bad op {c['op']!r}")
            if not isinstance(c["bars"], int) or c["bars"] < 1:
                raise DSLValidationError(
                    "persistence.bars must be a positive integer")
        elif ctype == "divergence":
            _require(c, ["kind", "oscillator"])
            if c["kind"] not in ("bullish", "bearish"):
                raise DSLValidationError(
                    "divergence.kind must be bullish/bearish")
            if c["oscillator"] not in DIVERGENCE_OSCILLATORS:
                raise DSLValidationError(
                    f"divergence.oscillator must be one of "
                    f"{sorted(DIVERGENCE_OSCILLATORS)}")
        elif ctype == "cap_tier":
            _require(c, ["in"])
            tiers = c["in"]
            if not isinstance(tiers, list) or not tiers:
                raise DSLValidationError("cap_tier.in must be a non-empty list")
            unknown = [t for t in tiers if t not in KNOWN_CAP_TIERS]
            if unknown:
                raise DSLValidationError(
                    f"cap_tier.in: unknown tier(s) {unknown}. "
                    f"Must be one of {sorted(KNOWN_CAP_TIERS)}")
        elif ctype == "narrow_range":
            pass  # bars has a default
        elif ctype == "ttm_squeeze":
            _require(c, ["state"])
            if c["state"] not in ("on", "fired"):
                raise DSLValidationError(
                    "ttm_squeeze.state must be on/fired")
        elif ctype == "vcp":
            pass  # min_contractions/lookback have defaults
        _check_generic(c)
    return screen


# ---------------------------------------------------------------- echo
def _fmt_field(f: Any) -> str:
    return str(f) if isinstance(f, (int, float)) else f.upper().replace(
        "_", " ")


def describe_condition(c: dict) -> str:
    """Plain-English rendering of a single condition."""
    parts: list[str] = []
    _append_condition(parts, c)
    return parts[0] if parts else str(c)


def describe(screen: dict) -> str:
    parts: list[str] = []
    for c in screen["conditions"]:
        _append_condition(parts, c)
    joiner = " AND " if screen.get("logic", "AND") == "AND" else " OR "
    return "Screening for: " + joiner.join(parts)


def _append_condition(parts: list, c: dict) -> None:
        t = c["type"]
        if t == "compare":
            parts.append(f"{_fmt_field(c['left'])} {c['op']} "
                         f"{_fmt_field(c['right'])}")
        elif t == "proximity":
            parts.append(
                f"{_fmt_field(c['target'])} within {c['tolerance_pct']}% of "
                f"{_fmt_field(c['ref'])} in last {c.get('lookback', 3)} bars")
        elif t == "trend":
            d = c["direction"]
            parts.append(
                f"{'up' if d == 'up' else 'down'}trend (close "
                f"{'>' if d == 'up' else '<'} EMA50 "
                f"{'>' if d == 'up' else '<'} EMA200, EMA50 "
                f"{'rising' if d == 'up' else 'falling'})")
        elif t == "support_at_ma":
            parts.append(
                f"took support at {_fmt_field(c['ma'])} within last "
                f"{c.get('lookback', 3)} bars (low touched within "
                f"{c.get('tolerance_pct', 1.5)}%, close held above)")
        elif t == "cross":
            parts.append(
                f"{_fmt_field(c['fast'])} crossed {c['direction']} "
                f"{_fmt_field(c['slow'])} in last {c.get('lookback', 3)} bars")
        elif t == "volume_spike":
            parts.append(f"volume ≥ {c['min_ratio']}× its 20-day average")
        elif t == "range":
            lo, hi = c.get("min"), c.get("max")
            if lo is not None and hi is not None:
                parts.append(f"{_fmt_field(c['field'])} between {lo} and {hi}")
            elif lo is not None:
                parts.append(f"{_fmt_field(c['field'])} ≥ {lo}")
            else:
                parts.append(f"{_fmt_field(c['field'])} ≤ {hi}")
        elif t == "change":
            parts.append(
                f"{_fmt_field(c['field'])} {c['window']}-bar change "
                f"{c['op']} {c['value_pct']}%")
        elif t == "near_support":
            parts.append(
                f"close within {c['tolerance_pct']}% of nearest swing "
                "support level")
        elif t == "near_resistance":
            parts.append(
                f"close within {c['tolerance_pct']}% below nearest swing "
                "resistance level")
        elif t == "breakout_resistance":
            parts.append(
                f"broke above a prior resistance level within last "
                f"{c.get('lookback', 5)} bars")
        elif t == "rel_strength":
            parts.append(
                f"{c['window']}-bar return minus Nifty {c['op']} "
                f"{c['value_pct']}%")
        elif t == "candle":
            nm = c["pattern"].replace("_", " ")
            lb = c.get("lookback", 1)
            parts.append(f"{nm} candle" +
                         (f" within last {lb} bars" if lb > 1 else
                          " on the latest bar"))
        elif t == "tight_range":
            parts.append(
                f"{c.get('bars', 10)}-bar range ≤ {c['max_range_pct']}%")
        elif t == "bb_squeeze":
            parts.append(
                f"Bollinger bandwidth in bottom {c.get('percentile', 20)}% "
                f"of its {c.get('lookback', 252)}-bar history")
        elif t == "flat_base":
            parts.append(
                f"flat base: {c.get('bars', 20)}-bar range ≤ "
                f"{c.get('max_range_pct', 12)}% within "
                f"{c.get('max_from_52w_high_pct', 15)}% of 52-week high")
        elif t == "gap":
            parts.append(
                f"gapped {c['direction']} ≥ {c.get('min_gap_pct', 2.0)}% "
                f"(open vs prior close) within last "
                f"{c.get('lookback', 3)} bars")
        elif t == "sector":
            parts.append("sector in " + ", ".join(c["in"]))
        elif t == "rs_percentile":
            if c.get("basis") == "mom_12_1":
                parts.append(
                    f"12-1 momentum (12-month return, most recent month "
                    f"excluded) percentile {c['op']} {c['value']}")
            else:
                parts.append(
                    f"{c.get('window', 63)}-bar relative-strength "
                    f"percentile {c['op']} {c['value']}")
        elif t == "atr_pct_percentile":
            parts.append(
                f"volatility (ATR%) percentile {c['op']} {c['value']} "
                f"vs. the universe")
        elif t == "sector_rank":
            w = c.get("window", 63)
            if "top" in c:
                parts.append(
                    f"stock's sector in the top {c['top']} by "
                    f"{w}-bar equal-weight momentum")
            else:
                parts.append(
                    f"stock's sector in the bottom {c['bottom']} by "
                    f"{w}-bar equal-weight momentum")
        elif t == "breadth":
            parts.append(
                f"market breadth {c['direction']} "
                f"({'≥' if c['direction'] == 'positive' else '<'}50% of "
                f"the universe above its 200-day SMA)")
        elif t == "threshold_cross":
            parts.append(
                f"{_fmt_field(c['field'])} crossed {c['direction']} "
                f"{c['level']} in last {c.get('lookback', 3)} bars")
        elif t == "persistence":
            parts.append(
                f"{_fmt_field(c['field'])} {c['op']} {c['value']} for "
                f"all of the last {c['bars']} bars")
        elif t == "divergence":
            parts.append(
                f"{c['kind']} divergence ({c['oscillator']}, confirmed "
                f"pivots within last {c.get('lookback', 40)} bars)")
        elif t == "cap_tier":
            parts.append("market-cap tier in " + ", ".join(c["in"]))
        elif t == "narrow_range":
            bars = c.get("bars", 7)
            parts.append(f"narrowest {bars}-bar range (NR{bars})")
        elif t == "ttm_squeeze":
            if c["state"] == "on":
                parts.append("in a squeeze (Bollinger Bands inside "
                             "Keltner Channel)")
            else:
                parts.append("squeeze just fired (Bollinger Bands broke "
                             "back outside the Keltner Channel)")
        elif t == "vcp":
            parts.append(
                f"volatility contraction pattern: >= "
                f"{c.get('min_contractions', 2)} progressively smaller "
                f"pullbacks within {c.get('lookback', 130)} bars, still "
                f"basing near the top")
        if c.get("timeframe") == "weekly" and parts:
            parts[-1] += " [weekly]"


# ---------------------------------------------------------------- canonicalisation
# Optional keys each condition type fills from a canonical default when the
# caller omits them — used both by the golden-query harness (comparing
# parser output to a fixture after filling in the same defaults) and by
# screen-diffing (recognising "the same screen, run again" regardless of
# key order or which optional defaults were spelled out explicitly).
CANON_DEFAULTS = {
    "support_at_ma": {"tolerance_pct": 1.5, "lookback": 3},
    "proximity": {"lookback": 3},
    "cross": {"lookback": 3},
    "breakout_resistance": {"lookback": 5, "buffer_pct": 0},
    "candle": {"lookback": 1},
    "bb_squeeze": {"percentile": 20, "lookback": 252},
    "flat_base": {"bars": 20, "max_range_pct": 12,
                  "max_from_52w_high_pct": 15},
    "tight_range": {"bars": 10},
    "rs_percentile": {"window": 63, "basis": "return"},
    "sector_rank": {"window": 63},
    "gap": {"min_gap_pct": 2.0, "lookback": 3},
    "threshold_cross": {"lookback": 3},
    "divergence": {"lookback": 40},
    "narrow_range": {"bars": 7},
    "vcp": {"min_contractions": 2, "lookback": 130},
}


def canonicalize_conditions(conditions: list[dict]) -> list[dict]:
    """Defaults filled in, sorted into a stable order."""
    conds = []
    for c in conditions:
        c = {**CANON_DEFAULTS.get(c["type"], {}), **c}
        c.setdefault("timeframe", "daily")
        conds.append(c)
    return sorted(conds, key=lambda c: json.dumps(c, sort_keys=True))


def spec_hash(screen: dict) -> str:
    """Stable hash identifying "the same screen" regardless of as_of,
    key order, or which optional defaults the caller spelled out
    explicitly — used to find the previous run of an equivalent spec
    for screen-diffing ("what changed since last run")."""
    canon = {"logic": screen.get("logic", "AND"),
            "conditions": canonicalize_conditions(screen["conditions"])}
    return hashlib.sha256(
        json.dumps(canon, sort_keys=True).encode()).hexdigest()[:16]
