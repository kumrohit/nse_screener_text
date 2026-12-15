"""ATR stops and pyramiding for cohorts (screener/trade_mgmt.py), on
hand-built price paths where every fill can be worked out on paper.

Setup used throughout: 30 flat bars (open = close = 100, high 101,
low 99) give a true range of 2 every day, so ATR = N = 2 exactly on
the signal bar; entry is the next bar's open."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from screener import trade_mgmt as tm


def _panel(path, flat=30, turnover=500.0):
    """path: list of (open, high, low, close) after the flat history."""
    rows = [(100.0, 101.0, 99.0, 100.0)] * flat + list(path)
    idx = pd.bdate_range("2026-01-01", periods=len(rows))
    df = pd.DataFrame(rows, index=idx, columns=["open", "high", "low", "close"])
    df["volume"] = 1e6
    df["turnover_cr"] = turnover
    return df


def _entry(p):
    return p.index[30]


BUY, SELL = tm._rates(500.0)


def net(gross_buys, sells):
    """P&L per rupee of a 100 first unit, after both cost legs."""
    return (sum(sells) * (1 - SELL) - sum(gross_buys) * (1 + BUY)) / 100


def test_hold_is_the_cohort_return_net_of_costs():
    p = _panel([(100, 101, 99, 100), (100, 111, 100, 110)])
    r = tm.simulate(p, _entry(p), p.index[-1], tm.PRESETS["hold"])
    assert r["exit_reason"] == "open" and r["units"] == 1
    assert r["ret"] == pytest.approx(net([100], [110]))
    assert r["r"] == pytest.approx(r["ret"] * 100 / 4)        # 1R = 2N = 4


def test_fixed_atr_stop_fills_at_the_stop():
    p = _panel([(100, 101, 99, 100), (99, 99.5, 95.5, 97), (97, 120, 97, 120)])
    r = tm.simulate(p, _entry(p), p.index[-1], tm.PRESETS["atr_stop"])
    assert r["initial_stop"] == 96.0
    assert (r["exit_reason"], r["exit_px"], r["days_held"]) == ("initial stop", 96.0, 2)
    assert r["ret"] == pytest.approx(net([100], [96]))
    assert -1.1 < r["r"] < -1.0                              # 1R lost, plus ~0.07R costs


def test_a_gap_through_the_stop_fills_at_the_open():
    p = _panel([(100, 101, 99, 100), (94, 95, 93, 94)])
    r = tm.simulate(p, _entry(p), p.index[-1], tm.PRESETS["atr_stop"])
    assert (r["exit_reason"], r["exit_px"]) == ("gap through stop", 94.0)


def test_turtle_pyramid_adds_every_half_n_and_raises_the_stop():
    # N = 2: adds at 101, 102, 103; stop after the last add = 103 - 4 = 99
    p = _panel([(100, 101.5, 99.5, 101), (101, 103.5, 100.5, 103),
                (103, 103.5, 100, 101), (100, 100, 98.5, 99)])
    r = tm.simulate(p, _entry(p), p.index[-1], tm.PRESETS["turtle"])
    assert r["units"] == 4
    assert [a["px"] for a in r["adds"]] == [101, 102, 103]
    assert (r["exit_reason"], r["exit_px"]) == ("raised stop", 99.0)
    assert r["peak_capital"] == pytest.approx(4.06)
    assert r["ret"] == pytest.approx(net([100, 101, 102, 103], [99] * 4))


def test_an_add_and_a_stop_on_one_bar_assumes_the_worse_order():
    rules = tm.custom_rules(stop_mult=2.0, trail="turtle", add_step=0.5, max_units=2)
    # one bar reaches the add (101) and the raised stop (101 - 4 = 97)
    p = _panel([(100, 100.5, 99.5, 100), (100, 101.5, 96.5, 97)])
    r = tm.simulate(p, _entry(p), p.index[-1], rules)
    assert r["units"] == 2 and r["exit_px"] == 97.0


def test_chandelier_trails_from_the_highest_high_without_look_ahead():
    # after a 120 high (ATR ~ widens slightly), stop = hh - 3 x ATR(22)
    path = [(100, 101, 99, 100)] + [(100 + k, 101 + k, 99 + k, 100 + k) for k in range(1, 20)]
    path += [(118, 118, 108, 109)]
    p = _panel(path)
    r = tm.simulate(p, _entry(p), p.index[-1], tm.PRESETS["chandelier"])
    assert r["exit_reason"] == "trailing stop"
    atr = tm.wilder_atr(p, 22)
    expected = 120 - 3 * atr.iloc[-2]          # levels from the bar before
    assert r["exit_px"] == pytest.approx(expected, abs=0.01)
    assert r["exit_px"] > r["initial_stop"]


def test_close_trigger_exits_at_the_next_open():
    rules = tm.custom_rules(stop_mult=2.0, trigger="close")
    p = _panel([(100, 101, 99, 100), (99, 99, 95, 95.5), (96.5, 97, 96, 96.5)])
    r = tm.simulate(p, _entry(p), p.index[-1], rules)
    assert (r["exit_reason"], r["exit_px"], r["exit_date"]) == (
        "initial stop", 96.5, str(p.index[-1].date()))


def test_a_stock_that_stops_trading_is_kept_as_stale():
    p = _panel([(100, 101, 99, 100), (100, 102, 99, 101)])
    r = tm.simulate(p, _entry(p), p.index[-1] + pd.Timedelta(days=10),
                    tm.PRESETS["hold"])
    assert r["exit_reason"] == "stale" and r["exit_px"] == 101


def test_no_history_means_no_trade():
    p = _panel([(100, 101, 99, 100)], flat=5)
    assert tm.simulate(p, p.index[5], p.index[-1], tm.PRESETS["atr_stop"]) is None


def test_custom_rules_are_clamped():
    r = tm.custom_rules(stop_mult=50, max_units=99, add_step=0.01, trail="bogus")
    assert (r.stop_mult, r.max_units, r.add_step, r.trail) == (10, 6, 0.25, None)
    assert "add every 0.25 ATR" in r.describe()


# ------------------------------------------------------------------ cohorts
def _cohort_panels():
    up = _panel([(100, 101, 99, 100)] + [(100 + k, 101 + k, 99 + k, 100 + k) for k in range(1, 25)])
    down = _panel([(100, 101, 99, 100)] + [(100 - k, 101 - k, 99 - k, 100 - k) for k in range(1, 25)])
    return {"UP": up, "DOWN": down}


def test_run_cohort_compares_every_rule_set_with_hold():
    panels = _cohort_panels()
    cohort = {"entry_date": str(panels["UP"].index[30].date()), "symbols": ["UP", "DOWN"],
              "weights": {"by_symbol": {"UP": 0.5, "DOWN": 0.5}}}
    res = tm.run_cohort(cohort, panels, list(tm.PRESETS.values()), horizon=20)
    by = {s["rules"].key: s for s in res["strategies"]}
    assert set(by) == set(tm.PRESETS)
    hold, stop = by["hold"]["summary"], by["atr_stop"]["summary"]
    assert hold["vs_hold"] == 0 and hold["n"] == 2 and hold["thin"]
    # the stop cuts DOWN early, so it beats holding on this pair
    assert by["atr_stop"]["trades"]["DOWN"]["exit_reason"] == "initial stop"
    assert stop["ret"] > hold["ret"] and stop["vs_hold"] > 0
    # the pyramid puts more money into UP
    assert by["turtle"]["trades"]["UP"]["units"] == 4
    assert by["turtle"]["summary"]["peak_capital"] > 1.5
    curve = tm.equity_curve(by["hold"]["trades"], cohort["weights"]["by_symbol"])
    assert curve[-1][1] == pytest.approx(hold["ret"], abs=1e-9)
    assert res["end_date"] == str(panels["UP"].index[30 - 1 + 20].date())


def test_aggregate_pools_names_across_cohorts():
    panels = _cohort_panels()
    c1 = {"entry_date": str(panels["UP"].index[30].date()), "symbols": ["UP"], "weights": {}}
    c2 = {"entry_date": str(panels["UP"].index[30].date()), "symbols": ["DOWN"], "weights": {}}
    rs = [tm.run_cohort(c, panels, [tm.PRESETS["hold"], tm.PRESETS["atr_stop"]], 20)
          for c in (c1, c2)]
    agg = tm.aggregate(rs)
    assert agg["hold"]["summary"]["n"] == 2 and agg["hold"]["summary"]["vs_hold"] == 0
    assert agg["atr_stop"]["summary"]["vs_hold"] > 0
    assert np.isfinite(agg["atr_stop"]["summary"]["mean_r"])


def test_pending_cohort():
    assert tm.run_cohort({"entry_date": None, "symbols": []}, {}, []) == {"pending": True}


# ------------------------------------------------------------------ API
def _api_cohort(monkeypatch, tmp_path, mode_as_of=True):
    from fastapi.testclient import TestClient
    from screener import cohorts, config, webapp
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    st = webapp._load_state(webapp._ACTIVE_UNIVERSE)
    panels = st.get("panels_all", st["panels"])
    syms = list(panels)[:6]
    any_panel = panels[syms[0]]
    as_of = str(any_panel.index[-90].date())
    spec = {"logic": "AND", "conditions": [
        {"type": "compare", "left": "close", "op": ">", "right": "ema_50"}]}
    c = cohorts.create_cohort(universe_id=webapp._ACTIVE_UNIVERSE, spec=spec,
                              symbols=syms, weights=cohorts.weights_from_symbols(syms),
                              name="test cohort", as_of=as_of if mode_as_of else None,
                              panels=panels)
    return TestClient(webapp.app), c


def test_api_lists_cohorts_and_compares_rules(monkeypatch, tmp_path):
    client, c = _api_cohort(monkeypatch, tmp_path)
    j = client.get("/api/v2/cohorts").json()
    item = next(x for x in j["cohorts"] if x["cohort_id"] == c["cohort_id"])
    assert item["label"] == "test cohort" and item["mode"] == "replay"
    assert item["entry_date"] and j["screens"][c["spec_hash"]] == 1

    r = client.get(f"/api/v2/cohorts/{c['cohort_id']}/trade-management?horizon=60").json()
    keys = [s["rules"]["key"] for s in r["strategies"]]
    assert keys == list(tm.PRESETS)
    hold = r["strategies"][0]
    assert hold["summary"]["vs_hold"] == 0 and hold["summary"]["n"] == 6
    assert len(hold["trades"]) == 6 and hold["curve"]
    assert "Replay cohort" in r["notes"][0]
    assert r["costs_source"].startswith("Zerodha")

    custom = client.get(f"/api/v2/cohorts/{c['cohort_id']}/trade-management"
                        "?stop_mult=1.5&trail=chandelier&max_units=2&add_step=1").json()
    assert custom["strategies"][-1]["rules"]["key"] == "custom"
    assert "1.5 ATR" in custom["strategies"][-1]["rules"]["description"]


def test_api_pools_a_screen(monkeypatch, tmp_path):
    client, c = _api_cohort(monkeypatch, tmp_path)
    url = f"/api/v2/cohorts/screen/{c['spec_hash']}/trade-management"
    assert client.get(url).status_code == 404 or client.get(url).json()["n_cohorts"] == 0
    j = client.get(url + "?include_replay=true&horizon=20").json()
    assert j["n_cohorts"] == 1 and j["n_replay"] == 1
    assert [s["rules"]["key"] for s in j["strategies"]] == list(tm.PRESETS)
    assert any("Fewer than" in n for n in j["notes"])


def test_api_unknown_cohort_is_404(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from screener import config, webapp
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert TestClient(webapp.app).get("/api/v2/cohorts/nope/trade-management").status_code == 404


def test_on_random_walks_no_rule_beats_holding():
    """Kaminski & Lo (2014): without serial correlation, a stop can't add
    expected return. A simulator in which stops look free on random walks
    has a look-ahead or fill bug."""
    rng = np.random.default_rng(42)
    n = 400
    idx = pd.bdate_range("2024-01-01", periods=n)
    panels, cohorts = {}, []
    for i in range(300):
        c = 100 * np.cumprod(1 + rng.normal(0.0003, 0.018, n))
        o = np.r_[c[0], c[:-1]]
        hi = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.006, n)))
        lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.006, n)))
        panels[f"S{i}"] = pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c,
                                        "volume": 1e6, "turnover_cr": 200.0}, index=idx)
    for k in range(10):
        cohorts.append({"entry_date": str(idx[60 + 30 * k].date()),
                        "symbols": [f"S{i}" for i in range(30 * k, 30 * k + 30)],
                        "weights": {}})
    cache: dict = {}
    agg = tm.aggregate([tm.run_cohort(c, panels, list(tm.PRESETS.values()), 60, cache)
                        for c in cohorts])
    hold = agg["hold"]["summary"]["ret"]
    for key in ("atr_stop", "chandelier", "turtle", "chandelier_pyramid"):
        # per rupee of first units; pyramids carry more capital, so compare
        # per rupee of peak capital as well
        s = agg[key]["summary"]
        assert s["ret_on_peak"] <= hold + 0.01, key
