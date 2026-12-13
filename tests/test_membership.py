"""Point-in-time Nifty 500 membership (Phase 1, 2026-12-13)."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from screener import backtest, config, evaluator, membership, panel_store

REVIEW = """PRESS RELEASE
Mumbai, February 24, 2022
Revision in criteria and replacements in indices
as part of its periodic review as listed hereunder. These changes shall become effective from March
31, 2022 (close of March 30, 2022).
2) NIFTY 200
The following companies are being excluded:
Sr. No. Company Name Symbol
1 Some Ltd. SOMEONE
3) NIFTY 500
The following companies are being excluded:
Sr. No. Company Name Symbol
1 Alembic Ltd. ALEMBICLTD
Johnson Controls - Hitachi Air Conditioning India
2 JCHAC
Ltd.
The following companies are being included:
Sr. No. Company Name Symbol
1 Zomato Ltd. ZOMATO
2 PB Fintech Ltd. POLICYBZR
The above replacements will also be applicable to NIFTY500 Multicap 50:25:25 index.
4) NIFTY 100
The following company is being included:
Sr. No. Company Name Symbol
1 Other Ltd. OTHER
"""

SPINOFF = """PRESS RELEASE
Exclusion of Jio Financial Services Limited from Nifty indices
business from Reliance Industries Limited (RELIANCE) in various indices effective from July 20,
2023 (close of July 19, 2023).
Committee of NSE Indices Ltd. has decided to exclude JIOFIN from various indices as listed
hereunder effective from September 7, 2023 (close of September 6, 2023).
Sr. No. Index Name
1 Nifty 50
4 Nifty 500
"""


def test_parse_review_section_only():
    ev = membership.parse_text(REVIEW)
    got = {(e["symbol"], e["action"]) for e in ev}
    assert got == {("ALEMBICLTD", "out"), ("JCHAC", "out"),
                   ("ZOMATO", "in"), ("POLICYBZR", "in")}
    assert {e["date"] for e in ev} == {dt.date(2022, 3, 31)}


def test_spinoff_exclusion_notices_are_skipped():
    assert membership.parse_text(SPINOFF) == []


def _events(rows):
    return pd.DataFrame(rows, columns=["date", "symbol", "action"]).assign(
        date=lambda d: pd.to_datetime(d["date"]))


def test_build_walks_back_from_today():
    ev = _events([("2024-03-28", "NEW", "in"), ("2024-03-28", "OLD", "out"),
                  ("2025-09-30", "NEWER", "in"), ("2025-09-30", "NEW", "out")])
    m, check = membership.build_membership(ev, {"A", "B", "NEWER"},
                                           today=dt.date(2026, 1, 1))
    assert membership.members_on(m, "2024-01-02") == {"A", "B", "OLD"}
    assert membership.members_on(m, "2024-03-28") == {"A", "B", "NEW"}
    assert membership.members_on(m, "2025-09-29") == {"A", "B", "NEW"}
    assert membership.members_on(m, "2025-09-30") == {"A", "B", "NEWER"}
    assert (check["members_before"] == 3).all()
    assert (check["problems"] == "").all()


def test_build_flags_inconsistent_change():
    # an 'in' for a stock that isn't a member afterwards = missed release
    ev = _events([("2025-09-30", "GHOST", "in"), ("2025-09-30", "B", "out")])
    _, check = membership.build_membership(ev, {"A", "B"},
                                           today=dt.date(2026, 1, 1))
    assert "GHOST" in check["problems"].iloc[0]


def test_future_changes_are_not_applied():
    ev = _events([("2027-01-01", "X", "in"), ("2027-01-01", "A", "out")])
    m, check = membership.build_membership(ev, {"A"},
                                           today=dt.date(2026, 12, 13))
    assert membership.members_on(m, "2026-12-13") == {"A"}
    assert check["problems"].iloc[0] == "announced, not yet effective"


def test_revocations_cancel_announced_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    (tmp_path / "membership" / "pdf").mkdir(parents=True)
    for f in ("a.pdf", "b.pdf"):
        (tmp_path / "membership" / "pdf" / f).write_bytes(b"%PDF-")
    d = dt.date(2024, 9, 30)
    fake = {"a.pdf": [{"date": d, "symbol": "IDEA", "action": "out"},
                      {"date": d, "symbol": "X", "action": "in"}],
            "b.pdf": [{"date": d, "symbol": "IDEA", "action": "revoke_out"},
                      {"date": d, "symbol": "PRSMJOHNSN", "action": "out"}]}
    monkeypatch.setattr(membership, "parse_release",
                        lambda p: [dict(e, file=p.name) for e in fake[p.name]])
    ev = membership.parse_all()
    got = {(s, a) for s, a in zip(ev["symbol"], ev["action"])}
    assert got == {("X", "in"), ("PRSMJOHNSN", "out")}


# ------------------------------------------------- screens / backtests
def _panel(n=30, start="2024-01-01"):
    idx = pd.bdate_range(start, periods=n)
    close = np.linspace(100, 130, n)
    return pd.DataFrame({"open": close, "high": close, "low": close,
                         "close": close, "volume": 1e6,
                         "turnover_cr": 50.0}, index=idx)


def test_in_index_marks_membership_dates(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    (tmp_path / "nifty500").mkdir()
    m = pd.DataFrame({"symbol": ["A", "B"],
                      "start": [pd.NaT, pd.Timestamp("2024-01-15")],
                      "end": [pd.Timestamp("2024-01-22"), pd.NaT]})
    membership.save(m, "nifty500")
    panels = panel_store._mark_membership({"A": _panel(), "B": _panel()},
                                          "nifty500")
    a, b = panels["A"]["in_index"], panels["B"]["in_index"]
    assert a.loc["2024-01-19"] and not a.loc["2024-01-22"]
    assert not b.loc["2024-01-12"] and b.loc["2024-01-15"]
    assert set(panel_store.members_at(panels, "2024-01-16")) == {"A", "B"}
    assert set(panel_store.members_at(panels, "latest")) == {"B"}


def test_run_screen_skips_non_members_on_the_date():
    from screener import indicators
    idx = pd.bdate_range("2024-01-01", periods=300)
    close = np.linspace(100, 160, len(idx))
    prices = pd.concat([pd.DataFrame({"symbol": s, "date": idx, "open": close,
                                      "high": close * 1.01, "low": close * .99,
                                      "close": close, "volume": 1e6})
                        for s in ("IN", "OUT")], ignore_index=True)
    built = indicators.build_panels(prices)
    p_in, p_out = built["IN"], built["OUT"]
    p_in["in_index"] = True
    p_out["in_index"] = False
    spec = {"conditions": [{"type": "compare", "left": "close", "op": ">",
                            "right": 0}], "as_of": "latest"}
    res = evaluator.run_screen({"IN": p_in, "OUT": p_out}, spec)
    assert list(res["symbol"]) == ["IN"]


def test_backtest_eligibility_requires_membership():
    p = _panel()
    p["in_index"] = [i < 10 for i in range(len(p))]
    elig = backtest.liquidity_series(p, 0.0)
    assert elig.iloc[:10].all() and not elig.iloc[10:].any()


def test_delisted_member_is_not_a_member_later():
    live, gone = _panel(30), _panel(10)          # gone stops trading early
    live["in_index"] = True
    gone["in_index"] = True                      # in the index to the end
    panels = {"LIVE": live, "GONE": gone}
    assert set(panel_store.members_at(panels, "latest")) == {"LIVE"}
    later = live.index[20]
    assert set(panel_store.members_at(panels, later)) == {"LIVE"}
    assert set(panel_store.members_at(panels, gone.index[-1])) == {"LIVE", "GONE"}


def test_backtest_note_reflects_point_in_time_universe():
    p1, p2 = _panel(30), _panel(30)
    p1["in_index"], p2["in_index"] = True, [i < 15 for i in range(30)]
    assert backtest._point_in_time({"A": p1, "B": p2})
    p2["in_index"] = True
    assert not backtest._point_in_time({"A": p1, "B": p2})


def test_vectorised_sr_conditions_match_per_bar_evaluator():
    """backtest._vec_sr (one pass of sr.nearest_levels_series) must give
    the same answer as the screen's per-bar functions on every bar."""
    from screener import evaluator, indicators
    rng = np.random.default_rng(7)
    idx = pd.bdate_range("2023-01-02", periods=400)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, len(idx))))
    prices = pd.DataFrame({"symbol": "X", "date": idx, "open": close,
                           "high": close * (1 + rng.uniform(0, .02, len(idx))),
                           "low": close * (1 - rng.uniform(0, .02, len(idx))),
                           "close": close, "volume": 1e6})
    p = indicators.build_panels(prices)["X"]
    fn = {"breakout_resistance": evaluator.cond_breakout_resistance,
          "near_support": evaluator.cond_near_support,
          "near_resistance": evaluator.cond_near_resistance}
    for c in ({"type": "breakout_resistance", "lookback": 5},
              {"type": "breakout_resistance", "lookback": 3, "buffer_pct": 1},
              {"type": "near_support", "tolerance_pct": 2},
              {"type": "near_resistance", "tolerance_pct": 3}):
        vec = backtest._vec_sr(p, c, c["type"], {}).to_numpy()
        slow = np.array([fn[c["type"]](p, c, i) for i in range(len(p))])
        assert (vec == slow).all(), c
