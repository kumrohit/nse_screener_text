"""Typed screen spec (screener/spec.py) agrees with dsl.validate."""
from __future__ import annotations

import copy
import json

import pytest

from screener import dsl, presets, spec


def _old_ok(s) -> bool:
    try:
        dsl.validate(copy.deepcopy(s))
        return True
    except Exception:  # noqa: BLE001
        return False


def _new_ok(s) -> bool:
    try:
        spec.parse(s)
        return True
    except spec.SpecError:
        return False


def C(**c):
    return {"logic": "AND", "conditions": [c]}


INVALID = [
    {"conditions": []},
    {"logic": "XOR", "conditions": [{"type": "trend", "direction": "up"}]},
    {"conditions": [{"type": "trend", "direction": "up"}], "extra": 1},
    {"conditions": [{"type": "trend", "direction": "up"}], "as_of": "13-12-2026"},
    C(type="nope"),
    C(type="trend", direction="sideways"),
    C(type="trend", direction="up", color="red"),               # unknown key
    C(type="compare", left="close", op="=>", right="ema_50"),
    C(type="compare", left="closing", op=">", right="ema_50"),
    C(type="compare", left="close", op=">", right="ema_999"),
    C(type="compare", left="close", op=">", right="ema_50", timeframe="monthly"),
    C(type="compare", left="sma_200", op=">", right=1, timeframe="weekly"),
    C(type="change", field="close", window=-5, op=">", value_pct=3),  # look-ahead
    C(type="change", field="close", window=0, op=">", value_pct=3),
    C(type="change", field="close", window=2.5, op=">", value_pct=3),
    C(type="change", field="close", window=5, op=">", value_pct="3"),
    C(type="change", field="close", window=True, op=">", value_pct=3),
    C(type="range", field="rsi"),
    C(type="range", field="rsi", min=float("nan")),
    C(type="volume_spike", min_ratio=-1),
    C(type="near_support", tolerance_pct=150),
    C(type="near_support"),
    C(type="rs_percentile", op=">=", value=120),
    C(type="rs_percentile", op=">=", value=70, basis="vibes"),
    C(type="sector", **{"in": []}),
    C(type="sector", **{"in": ["Banks"]}),
    C(type="cap_tier", **{"in": ["micro"]}),
    C(type="sector_rank", top=3, bottom=3),
    C(type="sector_rank"),
    C(type="candle", pattern="doji"),
    C(type="divergence", kind="bullish", oscillator="macd"),
    C(type="ttm_squeeze", state="off"),
    C(type="breakout_resistance", lookback=0),
    C(type="near_support", tolerance_pct=2, timeframe="weekly"),
    C(type="persistence", field="rsi", op=">", value=50, bars=0),
]

VALID = [
    C(type="compare", left="close", op=">", right="ema_50"),
    C(type="compare", left="close", op=">", right=100),
    C(type="compare", left="close", op=">", right="ema_40", timeframe="weekly"),
    C(type="change", field="close", window=5, op=">", value_pct=-3.5),
    C(type="range", field="rsi", max=40),
    C(type="sector", **{"in": ["Healthcare", "Power"]}),
    C(type="sector_rank", bottom=2),
    C(type="breakout_resistance"),
    C(type="trend", direction="up", timeframe="daily"),
    {"conditions": [{"type": "trend", "direction": "up"}], "as_of": "2024-06-28"},
]


@pytest.mark.parametrize("s", INVALID, ids=lambda s: json.dumps(s)[:60])
def test_both_reject(s):
    assert not _old_ok(s)
    assert not _new_ok(s)


@pytest.mark.parametrize("s", VALID, ids=lambda s: json.dumps(s)[:60])
def test_both_accept_and_round_trip(s):
    assert _old_ok(s) and _new_ok(s)
    back = spec.parse(s).to_dict()
    assert json.dumps(back, sort_keys=True) == json.dumps(s, sort_keys=True)


def test_presets_agree_and_keep_their_hash():
    for p in presets.active_presets():
        s = p["spec"]
        assert _old_ok(s) == _new_ok(s), p["id"]
        if _new_ok(s):
            assert dsl.spec_hash(spec.parse(s).to_dict()) == dsl.spec_hash(s)


def test_every_condition_type_has_a_model():
    assert set(spec.condition_models()) == dsl.CONDITION_TYPES


def test_json_schema_describes_every_condition():
    schema = spec.Screen.model_json_schema()
    text = json.dumps(schema)
    for t in dsl.CONDITION_TYPES:
        assert f'"{t}"' in text
    assert "discriminator" in text
