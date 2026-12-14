"""Typed screen specification (Phase 2, 2026-12-14).

One pydantic v2 model per condition type, combined as a discriminated
union on `type`, with extra="forbid" and the same bounds `dsl.validate`
enforces. It is the contract for API v2 and the frontend condition
builder: `Screen.model_json_schema()` describes every condition, field
and allowed value, so the UI, the LLM prompt and the validator can be
generated from one place instead of drifting apart.

Parity with `dsl.validate` is a test (tests/test_spec.py): both accept
or both reject every preset, every logged screen and a set of broken
specs. Optional parameters are left unset here (no defaults injected):
the engine applies its defaults, and `model_dump(exclude_unset=True)`
gives back exactly what was sent, so spec hashes don't change.
"""
from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, ClassVar, Literal, Union

from pydantic import (BaseModel, ConfigDict, Field, StrictInt, ValidationError,
                      field_validator, model_validator)

from . import dsl

# ---------------------------------------------------------------- scalars
Op = Literal[">", ">=", "<", "<="]
DailyField = Literal[tuple(sorted(dsl.KNOWN_FIELDS))]          # type: ignore[valid-type]
AnyField = Literal[tuple(sorted(dsl.KNOWN_FIELDS | dsl.WEEKLY_FIELDS))]  # type: ignore[valid-type]
Sector = Literal[tuple(sorted(dsl.KNOWN_SECTORS))]             # type: ignore[valid-type]
CapTier = Literal[tuple(sorted(dsl.KNOWN_CAP_TIERS))]          # type: ignore[valid-type]
CandlePattern = Literal[tuple(sorted(dsl.CANDLE_PATTERNS))]    # type: ignore[valid-type]
Oscillator = Literal[tuple(sorted(dsl.DIVERGENCE_OSCILLATORS))]  # type: ignore[valid-type]

# numbers: no strings, no booleans, no inf/nan — as dsl._is_num. A whole
# number stays an int (25, not 25.0): spec hashes are taken over the JSON,
# and a changed hash would orphan a screen's run history and cohorts.
def _b(lo=None, hi=None):
    return Annotated[
        Union[Annotated[StrictInt, Field(ge=lo, le=hi)],
              Annotated[float, Field(strict=True, allow_inf_nan=False,
                                     ge=lo, le=hi)]],
        Field(union_mode="left_to_right")]


Num = _b()
Bars = Annotated[StrictInt, Field(ge=1)]           # whole bars >= 1
Pct100 = _b(0, 100)


class _Cond(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    timeframe: Literal["daily"] | None = None


class _TimeframeAware(_Cond):
    """compare / range / trend / change / cross may run on weekly bars,
    where only `dsl.WEEKLY_FIELDS` exist."""
    timeframe: Literal["daily", "weekly"] | None = None
    _field_keys: ClassVar[tuple[str, ...]] = ()

    @model_validator(mode="after")
    def _fields_for_timeframe(self):
        allowed = (dsl.WEEKLY_FIELDS if self.timeframe == "weekly"
                   else dsl.KNOWN_FIELDS)
        for k in self._field_keys:
            v = getattr(self, k, None)
            if isinstance(v, str) and v not in allowed:
                raise ValueError(f"{k}: unknown field {v!r} for "
                                 f"{self.timeframe or 'daily'} timeframe")
        return self


# ---------------------------------------------------------------- conditions
class Compare(_TimeframeAware):
    """A field against another field or a number: close > ema_50."""
    type: Literal["compare"]
    left: AnyField
    op: Op
    right: Union[AnyField, Num]
    _field_keys: ClassVar[tuple[str, ...]] = ("left", "right")


class Proximity(_Cond):
    """target within tolerance_pct of ref, in the last `lookback` bars."""
    type: Literal["proximity"]
    target: DailyField
    ref: DailyField
    tolerance_pct: _b(0, 100)
    lookback: Bars | None = None


class Trend(_TimeframeAware):
    type: Literal["trend"]
    direction: Literal["up", "down"]


class SupportAtMa(_Cond):
    """Pulled back to a moving average and held it."""
    type: Literal["support_at_ma"]
    ma: DailyField
    tolerance_pct: _b(0, 100) | None = None
    lookback: Bars | None = None


class Cross(_TimeframeAware):
    type: Literal["cross"]
    fast: AnyField
    slow: AnyField
    direction: Literal["above", "below"]
    lookback: Bars | None = None
    _field_keys: ClassVar[tuple[str, ...]] = ("fast", "slow")


class VolumeSpike(_Cond):
    """Volume at least min_ratio x its prior 20-day average."""
    type: Literal["volume_spike"]
    min_ratio: _b(0, None)


class Range(_TimeframeAware):
    type: Literal["range"]
    field: AnyField
    min: Num | None = None
    max: Num | None = None
    _field_keys: ClassVar[tuple[str, ...]] = ("field",)

    @model_validator(mode="after")
    def _one_bound(self):
        if self.min is None and self.max is None:
            raise ValueError("range needs min and/or max")
        return self


class Change(_TimeframeAware):
    """Percent change of a field over `window` bars."""
    type: Literal["change"]
    field: AnyField
    window: Bars
    op: Op
    value_pct: Num
    _field_keys: ClassVar[tuple[str, ...]] = ("field",)


class NearSupport(_Cond):
    type: Literal["near_support"]
    tolerance_pct: _b(0, 100)


class NearResistance(_Cond):
    type: Literal["near_resistance"]
    tolerance_pct: _b(0, 100)


class BreakoutResistance(_Cond):
    """Close above the nearest swing resistance as of `lookback` bars ago."""
    type: Literal["breakout_resistance"]
    lookback: Bars | None = None
    buffer_pct: _b(0, 100) | None = None


class RelStrength(_Cond):
    """Stock return minus benchmark return over `window` bars."""
    type: Literal["rel_strength"]
    window: Bars
    op: Op
    value_pct: Num


class Candle(_Cond):
    type: Literal["candle"]
    pattern: CandlePattern
    lookback: Bars | None = None


class TightRange(_Cond):
    type: Literal["tight_range"]
    max_range_pct: _b(0, 1000)
    bars: Bars | None = None


class BbSqueeze(_Cond):
    type: Literal["bb_squeeze"]
    percentile: Pct100 | None = None
    lookback: Bars | None = None


class FlatBase(_Cond):
    type: Literal["flat_base"]
    bars: Bars | None = None
    max_range_pct: _b(0, 1000) | None = None
    max_from_52w_high_pct: _b(0, 100) | None = None


class SectorIn(_Cond):
    type: Literal["sector"]
    in_: list[Sector] = Field(alias="in", min_length=1)
    model_config = ConfigDict(extra="forbid", frozen=True,
                              populate_by_name=True)


class RsPercentile(_Cond):
    """Cross-sectional percentile of return (or 12-1 momentum)."""
    type: Literal["rs_percentile"]
    op: Op
    value: Pct100
    window: Bars | None = None
    basis: Literal["return", "mom_12_1"] | None = None


class SectorRank(_Cond):
    type: Literal["sector_rank"]
    window: Bars | None = None
    top: Bars | None = None
    bottom: Bars | None = None

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.top is None) == (self.bottom is None):
            raise ValueError("sector_rank needs exactly one of top/bottom")
        return self


class Gap(_Cond):
    type: Literal["gap"]
    direction: Literal["up", "down"]
    min_gap_pct: _b(0, 100) | None = None
    lookback: Bars | None = None


class AtrPctPercentile(_Cond):
    type: Literal["atr_pct_percentile"]
    op: Op
    value: Pct100
    window: Bars | None = None


class Breadth(_Cond):
    type: Literal["breadth"]
    direction: Literal["positive", "negative"]


class ThresholdCross(_Cond):
    type: Literal["threshold_cross"]
    field: DailyField
    level: Num
    direction: Literal["above", "below"]
    lookback: Bars | None = None


class Persistence(_Cond):
    """field op value on each of the last `bars` bars."""
    type: Literal["persistence"]
    field: DailyField
    op: Op
    value: Num
    bars: Bars


class Divergence(_Cond):
    type: Literal["divergence"]
    kind: Literal["bullish", "bearish"]
    oscillator: Oscillator
    lookback: Bars | None = None


class CapTierIn(_Cond):
    type: Literal["cap_tier"]
    in_: list[CapTier] = Field(alias="in", min_length=1)
    model_config = ConfigDict(extra="forbid", frozen=True,
                              populate_by_name=True)


class NarrowRange(_Cond):
    type: Literal["narrow_range"]
    bars: Bars | None = None


class TtmSqueeze(_Cond):
    type: Literal["ttm_squeeze"]
    state: Literal["on", "fired"]


class Vcp(_Cond):
    """Volatility contraction pattern."""
    type: Literal["vcp"]
    min_contractions: Bars | None = None
    lookback: Bars | None = None


Condition = Annotated[Union[
    Compare, Proximity, Trend, SupportAtMa, Cross, VolumeSpike, Range,
    Change, NearSupport, NearResistance, BreakoutResistance, RelStrength,
    Candle, TightRange, BbSqueeze, FlatBase, SectorIn, RsPercentile,
    SectorRank, Gap, AtrPctPercentile, Breadth, ThresholdCross,
    Persistence, Divergence, CapTierIn, NarrowRange, TtmSqueeze, Vcp,
], Field(discriminator="type")]


class Screen(BaseModel):
    """A screen: conditions combined with AND/OR, optionally as of a date."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    logic: Literal["AND", "OR"] | None = None
    conditions: list[Condition] = Field(min_length=1)
    as_of: str | None = None
    universe: str | None = None

    @field_validator("as_of")
    @classmethod
    def _as_of(cls, v):
        if v not in (None, "latest"):
            dt.date.fromisoformat(v)          # ValueError -> invalid
        return v

    def to_dict(self) -> dict:
        """Back to the plain spec the engine runs (only what was set)."""
        return self.model_dump(by_alias=True, exclude_unset=True)


def parse(spec: Any) -> Screen:
    """Validate a plain spec; raises `SpecError` with readable messages."""
    try:
        return Screen.model_validate(spec)
    except ValidationError as exc:
        raise SpecError(_messages(exc)) from None


class SpecError(ValueError):
    def __init__(self, messages: list[str]):
        super().__init__("; ".join(messages))
        self.messages = messages


def _messages(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        loc = ".".join(str(p) for p in e["loc"])
        out.append(f"{loc}: {e['msg']}" if loc else e["msg"])
    return out


_CONDITION_MODELS = (
    Compare, Proximity, Trend, SupportAtMa, Cross, VolumeSpike, Range,
    Change, NearSupport, NearResistance, BreakoutResistance, RelStrength,
    Candle, TightRange, BbSqueeze, FlatBase, SectorIn, RsPercentile,
    SectorRank, Gap, AtrPctPercentile, Breadth, ThresholdCross,
    Persistence, Divergence, CapTierIn, NarrowRange, TtmSqueeze, Vcp,
)


def condition_models() -> dict[str, type[BaseModel]]:
    """{type name: model} — for the builder UI and the LLM prompt."""
    return {m.model_fields["type"].annotation.__args__[0]: m
            for m in _CONDITION_MODELS}
