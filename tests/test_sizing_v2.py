"""Sizing with Zerodha costs, gap risk and a portfolio heat cap."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from screener import allocate, costs, indicators


def _panels(n_syms=6, gap=False):
    idx = pd.bdate_range("2025-01-01", periods=300)
    rows = []
    rng = np.random.default_rng(3)
    for k in range(n_syms):
        close = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.015, len(idx))))
        opn = close * (1 - (0.04 if gap else 0.0) * (np.arange(len(idx)) % 10 == 0))
        rows.append(pd.DataFrame({"symbol": f"S{k}", "date": idx, "open": opn,
                                  "high": np.maximum(opn, close) * 1.01,
                                  "low": np.minimum(opn, close) * 0.99,
                                  "close": close, "volume": 2e6}))
    panels = indicators.build_panels(pd.concat(rows, ignore_index=True))
    uni = pd.DataFrame({"symbol": list(panels),
                        "industry": ["A", "B", "C", "D", "E", "F"][:n_syms]})
    return panels, uni


def test_zerodha_charges_on_one_lakh():
    rt = costs.round_trip(100_000, turnover_cr=150)
    # STT 0.1% x2 = 200, stamp 15, txn ~6.1, GST ~1.1, SEBI 0.2, DP 15.34
    assert rt["charges"] == pytest.approx(237.8, abs=0.5)
    assert rt["slippage"] == pytest.approx(60.0)
    assert costs.round_trip(100_000, 2)["slippage"] > rt["slippage"]


def test_classic_sizing_unchanged_by_default():
    panels, uni = _panels()
    a = allocate.allocate(list(panels), panels, uni, 1_000_000)
    assert "costs" not in a["positions"][0]
    assert "heat_pct" not in a["summary"]


def test_realistic_sizing_buys_fewer_shares_and_reports_costs():
    panels, uni = _panels(gap=True)
    syms = list(panels)
    classic = allocate.allocate(syms, panels, uni, 1_000_000, risk_pct=0.5)
    real = allocate.allocate(syms, panels, uni, 1_000_000, risk_pct=0.5,
                             realistic=True)
    c0, r0 = classic["positions"][0], real["positions"][0]
    assert r0["shares"] < c0["shares"]          # gap + costs per share
    assert r0["gap_pct"] > 3                    # the 4% gaps every 10 bars
    assert r0["costs"]["total"] > 0
    s = real["summary"]
    assert s["cash"] < 1_000_000 - s["deployed"]    # entry costs paid
    assert s["heat_pct"] == pytest.approx(
        100 * sum(p["risk"] for p in real["positions"]) / 1_000_000, abs=0.01)


def test_heat_cap_limits_total_risk():
    panels, uni = _panels()
    syms = list(panels)
    a = allocate.allocate(syms, panels, uni, 1_000_000, risk_pct=2.0,
                          max_position_pct=100, sector_cap_pct=100,
                          realistic=True, heat_cap_pct=5.0)
    assert a["summary"]["heat_pct"] <= 5.0 + 1e-6
    assert any("heat cap" in (p["rationale"] or "") for p in a["positions"]) \
        or any("heat cap" in e["reason"] for e in a["excluded"])
