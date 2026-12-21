"""API v2 (Phase 2) — runs on the demo data like the v1 webapp tests."""
from __future__ import annotations

import pandas as pd
from fastapi.testclient import TestClient

from screener import dsl, webapp

client = TestClient(webapp.app)

SPEC = {"logic": "AND", "conditions": [
    {"type": "compare", "left": "close", "op": ">", "right": "ema_50"}]}


def test_status_reports_data_version_and_membership():
    r = client.get("/api/v2/status")
    assert r.status_code == 200
    j = r.json()
    assert j["mode"] == "demo"
    assert "." in j["data_version"]["id"]
    assert j["membership"]["mode"] in ("point_in_time", "current_list")
    assert j["config_hash"]


def test_catalog_covers_every_condition_type():
    j = client.get("/api/v2/catalog").json()
    assert {c["type"] for c in j["conditions"]} == dsl.CONDITION_TYPES
    assert "close" in j["fields_daily"] and "ema_40" in j["fields_weekly"]
    assert j["defaults"]["breakout_resistance"]["lookback"] == 5


def test_screen_schema_is_a_discriminated_union():
    j = client.get("/api/v2/schema/screen").json()
    assert "discriminator" in str(j)


def test_validate_ok_and_errors():
    ok = client.post("/api/v2/screens/validate", json={"spec": SPEC}).json()
    assert ok["ok"] and ok["spec_hash"] == dsl.spec_hash(SPEC)
    bad = client.post("/api/v2/screens/validate", json={"spec": {
        "conditions": [{"type": "change", "field": "close", "window": -5,
                        "op": ">", "value_pct": 3}]}}).json()
    assert not bad["ok"] and any("window" in e for e in bad["errors"])


def test_presets_listed_with_hash_and_english():
    j = client.get("/api/v2/presets").json()
    assert len(j) > 10
    assert all(p["spec_hash"] == dsl.spec_hash(p["spec"]) for p in j)


def test_run_latest_and_past_date():
    r = client.post("/api/v2/screens/run", json={"spec": SPEC})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["n_matches"] == len(j["matches"]) and j["universe_size"] > 0
    assert j["data_version"] and j["as_of"]
    past = client.post("/api/v2/screens/run",
                       json={"spec": SPEC, "as_of": "2025-06-02"}).json()
    assert past["as_of"] <= "2025-06-02"


def test_run_rejects_invalid_spec_with_422():
    r = client.post("/api/v2/screens/run", json={"spec": {
        "conditions": [{"type": "trend", "direction": "sideways"}]}})
    assert r.status_code == 422


def test_openapi_lists_v2_routes():
    paths = client.get("/openapi.json").json()["paths"]
    for p in ("/api/v2/status", "/api/v2/catalog", "/api/v2/presets",
              "/api/v2/screens/run", "/api/v2/screens/validate"):
        assert p in paths


def test_symbol_detail_for_the_drawer():
    sym = client.post("/api/v2/screens/run", json={"spec": SPEC}).json()[
        "matches"][0]["symbol"]
    j = client.get(f"/api/v2/symbols/{sym}?days=60").json()
    assert j["symbol"] == sym and len(j["bars"]) == 60
    assert {"o", "h", "l", "c"} <= set(j["bars"][0])
    assert client.get("/api/v2/symbols/NOPE").status_code == 404


def test_frequent_screens_from_the_log(tmp_path, monkeypatch):
    import json as _json
    import datetime as _dt
    log = tmp_path / "log.jsonl"
    now = _dt.datetime.now().isoformat(timespec="seconds")
    other = {"conditions": [{"type": "trend", "direction": "up"}]}
    log.write_text("\n".join(_json.dumps({"ts": now, "spec": s})
                             for s in [SPEC, SPEC, other]))
    monkeypatch.setattr(webapp, "LOG_FILE", log)
    j = client.get("/api/v2/screens/frequent").json()
    assert [x["runs"] for x in j] == [2, 1]
    assert j[0]["spec_hash"] == dsl.spec_hash(SPEC)


def test_routes_are_registered_before_the_server_starts():
    """`python -m screener.webapp` runs the __main__ block as soon as it
    is reached: anything registered below it (2026-12-14: the /api/v2
    router and the /app mount) never existed on the real server."""
    import pathlib
    src = pathlib.Path(webapp.__file__).read_text()
    main = src.index('if __name__ == "__main__":')
    assert src.index("app.include_router(") < main
    assert src.index('app.mount("/app"') < main
    assert "screener.webapp:app" in src[main:]


def test_watchlist_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "WATCHLIST_FILE", tmp_path / "wl.jsonl")
    sym = client.post("/api/v2/screens/run", json={"spec": SPEC}).json()[
        "matches"][0]["symbol"]
    a = client.post("/api/v2/watchlist", json={"symbol": sym, "spec": SPEC})
    assert a.status_code == 200, a.text
    item = a.json()
    assert item["still_holds"] is True and len(item["conditions"]) == 1
    # same symbol + same screen twice -> 409; from the drawer (no spec) ok
    assert client.post("/api/v2/watchlist",
                       json={"symbol": sym, "spec": SPEC}).status_code == 409
    b = client.post("/api/v2/watchlist", json={"symbol": sym}).json()
    assert b["screen"] is None and b["still_holds"] is None
    p = client.patch(f"/api/v2/watchlist/{item['id']}",
                     json={"stop": item["close"] * 0.9, "note": "base breakout"}).json()
    assert p["note"] == "base breakout" and p["to_stop_pct"] > 0
    lst = client.get("/api/v2/watchlist").json()
    assert len(lst["items"]) == 2
    # v1 still reads the same file, including the drawer entry
    assert len(client.get("/api/watchlist").json()) == 2
    assert client.delete(f"/api/v2/watchlist/{b['id']}").status_code == 200
    assert len(client.get("/api/v2/watchlist").json()["items"]) == 1
    assert client.delete("/api/v2/watchlist/nope").status_code == 404


def test_sizing_from_a_screen_with_costs_and_heat():
    r = client.post("/api/v2/sizing", json={"spec": SPEC, "capital": 1_000_000,
                                            "risk_pct": 1.0, "heat_cap_pct": 6})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["positions"] and j["positions"][0]["costs"]["total"] > 0
    assert j["summary"]["heat_pct"] <= 6.0001
    assert abs(sum(s["pct"] for s in j["sectors"])
               - 100 * j["summary"]["deployed"] / 1_000_000) < 0.05
    assert j["baseline"] is not None and j["costs_source"].startswith("Zerodha")
    classic = client.post("/api/v2/sizing", json={"spec": SPEC, "capital": 1_000_000,
                                                  "realistic": False, "heat_cap_pct": None}).json()
    assert classic["positions"][0]["costs"] is None
    assert client.post("/api/v2/sizing", json={"capital": 1}).status_code == 422


# ------------------------------------------------------------------ pairs
def _pairs_fixture(monkeypatch, shock_z=None):
    import numpy as np
    from screener import api_v2, pairs
    from tests.test_pairs import _cointegrated_prices, _mk_panel, _universe_df
    pa, pb, _ = _cointegrated_prices(n=252 + 63 * 2, phi=0.8, seed=11)
    panels = {"A": _mk_panel(pa), "B": _mk_panel(pb)}
    formed = pairs.form_pairs("nifty500", panels,
                              _universe_df([("A", "Tech"), ("B", "Tech")]), 0, {"A"})
    if shock_z is not None:          # push today's z to shock_z
        r = formed.iloc[0]
        target = r["spread_mean"] + shock_z * r["spread_std"]
        lc = panels["B"]["close"].iloc[-1]
        new = np.exp(target + r["intercept"] + r["hedge_ratio"] * np.log(lc))
        closes = panels["A"]["close"].copy()
        closes.iloc[-1] = new
        p = _mk_panel(closes.to_numpy())
        p.index = closes.index
        panels["A"] = p
    st = {"panels": panels, "as_of": str(panels["A"].index[-1].date())}
    monkeypatch.setattr(api_v2, "_pairs_inputs",
                        lambda: (st, formed, {"A"}, {"A": 500}))
    return formed


def test_pairs_list_reports_formation_and_live_z(monkeypatch):
    _pairs_fixture(monkeypatch, shock_z=2.6)
    j = client.get("/api/v2/pairs?entry_z=2").json()
    assert j["formation"]["n_formed"] == 1
    assert j["formation"]["expected_by_chance"] == 0.05
    row = j["pairs"][0]
    assert row["short_leg"] == "A" and row["short_lot"] == 500
    assert row["signal"] and row["tradeable"] and row["z_now"] > 2
    assert row["lot_notional"] > 0 and row["hedge_units"] > 0
    assert len(row["z_trail"]) == 60
    assert row["stab_windows"] == 2
    assert j["n_signals"] == 1


def test_pairs_signals_only_and_cointegration_note(monkeypatch):
    _pairs_fixture(monkeypatch)
    j = client.get("/api/v2/pairs?signals_only=true&entry_z=50").json()
    assert j["pairs"] == [] and j["n_signals"] == 0
    j = client.get("/api/v2/pairs?method=cointegration").json()
    assert j["method"] == "cointegration"
    if j["formation"]["n_q05"] == 0:
        assert "false-discovery" in j["notes"][0]


def test_pair_detail_and_export(monkeypatch):
    _pairs_fixture(monkeypatch, shock_z=2.6)
    j = client.get("/api/v2/pairs/detail?short=A&long=B").json()
    assert j["points"] and abs(j["points"][-1]["z"] - j["row"]["z_now"]) < 0.01
    assert j["points"][0]["short"] == 100.0
    assert j["formation_start"] < j["formation_end"]
    assert j["long_shares_per_lot"] > 0
    assert client.get("/api/v2/pairs/detail?short=B&long=A").status_code == 404
    r = client.get("/api/v2/pairs/export.csv")
    assert r.status_code == 200 and r.text.startswith("short_leg,long_leg")
    assert "log" in r.text and ",500," in r.text


def test_pairs_in_demo_mode_explain_instead_of_500():
    r = client.get("/api/v2/pairs")
    assert r.status_code == 409 and "backfill" in r.json()["detail"]


# ---------------------------------------------------------------- screens page parity
def test_parse_needs_a_key_and_returns_a_checked_spec(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = client.post("/api/v2/screens/parse", json={"text": "above the 50 ema"})
    assert r.status_code == 503 and "ANTHROPIC_API_KEY" in r.json()["detail"][0]
    from screener import parser
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(parser, "parse_with_assumptions", lambda t: (SPEC, ["logic AND"]))
    j = client.post("/api/v2/screens/parse", json={"text": "above the 50 ema"}).json()
    assert j["spec_hash"] == dsl.spec_hash(j["spec"]) and j["assumptions"] == ["logic AND"]
    monkeypatch.setattr(parser, "parse_with_assumptions",
                        lambda t: ({"conditions": [{"type": "nope"}]}, []))
    assert client.post("/api/v2/screens/parse", json={"text": "gibberish"}).status_code == 422


def test_backtest_v2_is_typed_and_matches_v1():
    from screener import presets
    spec = presets.active_presets()[0]["spec"]
    v2 = client.post("/api/v2/screens/backtest", json={"spec": spec, "horizons": [20, 5]}).json()
    v1 = client.post("/api/backtest", json={"spec": spec, "horizons": [5, 20]}).json()
    assert [h["horizon"] for h in v2["horizons"]] == [5, 20]
    assert v2["n_events"] == v1["n_events_total"]
    assert v2["horizons"][1]["excess_net_mean"] == v1["horizons"]["20"]["excess_net"]["mean"]
    assert sum(t["n"] for t in v2["timeline"]) == v1["n_events_total"]
    bad = client.post("/api/v2/screens/backtest", json={"spec": {"conditions": []}})
    assert bad.status_code == 422


def test_cohort_create_from_the_screens_page(tmp_path, monkeypatch):
    from screener import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    r = client.post("/api/v2/cohorts", json={"spec": SPEC, "symbols": ["pullbk", "STEADY"], "name": "test"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["n_symbols"] == 2 and j["spec_hash"] == dsl.spec_hash(SPEC) and j["mode"] == "forward"
    assert client.post("/api/v2/cohorts", json={"spec": SPEC, "symbols": []}).status_code == 422


def test_watch_item_has_day_change():
    r = client.post("/api/v2/watchlist", json={"symbol": "PULLBK"})
    assert r.status_code == 200, r.text
    item = r.json()
    from screener import api_v2
    p = api_v2._state()["panels"]["PULLBK"]
    want = round(100 * (p["close"].iloc[-1] / p["close"].iloc[-2] - 1), 2)
    assert item["day_pct"] == want
    client.delete(f"/api/v2/watchlist/{item['id']}")


# ---------------------------------------------------------------- universes
def test_universes_list_and_switch(tmp_path, monkeypatch):
    from screener import config, webapp
    lst = client.get("/api/v2/universes").json()
    assert [u["id"] for u in lst] == ["nifty500", "nse_full", "nse_etf"]
    assert sum(u["active"] for u in lst) == 1
    assert client.post("/api/v2/universes/active", json={"id": "nope"}).status_code == 422
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)           # no stores at all
    r = client.post("/api/v2/universes/active", json={"id": "nse_etf"})
    assert r.status_code == 409 and "backfill --universe nse_etf" in r.json()["detail"][0]

    loaded = []
    demo_state = webapp._load_state("nifty500")                  # tests run in demo mode
    monkeypatch.setattr(config, "price_store", lambda uid="nifty500": tmp_path / "x")
    pd.DataFrame({"date": pd.to_datetime(["2026-12-18"]), "symbol": ["X"],
                  "close": [1.0]}).to_parquet(tmp_path / "x")
    monkeypatch.setattr(webapp, "_load_state",
                        lambda uid="nifty500": loaded.append(uid) or {**demo_state, "universe_id": uid})
    monkeypatch.setattr(webapp, "_ACTIVE_UNIVERSE", "nifty500")
    webapp._state["nse_full"] = {"big": True}
    try:
        st = client.post("/api/v2/universes/active", json={"id": "nse_etf"})
        assert st.status_code == 200, st.text
        j = st.json()
        assert j["universe_id"] == "nse_etf" and j["universe_name"] == "NSE Equity ETFs"
        assert j["features"]["pairs"] is False and j["features"]["movers"] is False
        assert "nse_full" not in webapp._state                   # other universes evicted
        assert client.get("/api/v2/pairs").status_code == 422
    finally:
        webapp._ACTIVE_UNIVERSE = "nifty500"


def test_run_logs_only_when_asked():
    from screener import webapp
    n = lambda: len(webapp.LOG_FILE.read_text().splitlines()) if webapp.LOG_FILE.exists() else 0  # noqa: E731
    before = n()
    assert client.post("/api/v2/screens/run", json={"spec": SPEC}).status_code == 200
    assert n() == before                                   # Today's auto-refresh: not logged
    r = client.post("/api/v2/screens/run", json={"spec": SPEC, "log": True}).json()
    assert n() == before + 1
    import json
    e = json.loads(webapp.LOG_FILE.read_text().splitlines()[-1])
    assert e["spec_hash"] == r["spec_hash"] and e["matched"] == [m["symbol"] for m in r["matches"]]
    freq = client.get("/api/v2/screens/frequent").json()
    assert any(f["runs"] >= 1 for f in freq)


def test_near_misses_fail_exactly_one_condition():
    from screener import presets
    p = next(x for x in presets.active_presets() if x["id"] == "weekly_up_daily_dip")
    j = client.post("/api/v2/screens/near-misses", json={"spec": p["spec"]}).json()
    assert j["n"] == len(j["near_misses"]) > 0 and j["note"] is None
    assert sum(b["n"] for b in j["blockers"]) == j["n"]
    matched = {m["symbol"] for m in client.post("/api/v2/screens/run", json={"spec": p["spec"]}).json()["matches"]}
    for m in j["near_misses"]:
        assert m["symbol"] not in matched and m["failed"] and m["evidence"]
    one = {"conditions": [{"type": "compare", "left": "close", "op": ">", "right": "ema_50"}]}
    assert client.post("/api/v2/screens/near-misses", json={"spec": one}).json()["note"]


def test_scorecards_follow_the_protocol(tmp_path, monkeypatch):
    from screener import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert client.get("/api/v2/scorecards").json() == []
    client.post("/api/v2/cohorts", json={"spec": SPEC, "symbols": ["PULLBK"], "name": "t"})
    rows = client.get("/api/v2/scorecards").json()
    assert len(rows) == 1
    r = rows[0]
    assert r["n_forward"] == 1 and r["verdict"] == "insufficient_evidence" and not r["eligible"]
    assert not r["promotion"] and "5 more forward cohort(s)" in r["needs"]
    one = client.get(f"/api/v2/scorecards/{r['spec_hash']}").json()
    assert one["n_forward"] == 1


def test_universe_without_industries_does_not_crash(monkeypatch):
    """NSE Full / ETF universes carry no industry: watchlist, symbol and
    near-miss rows must show null, not crash (seen 20 Dec) or say 'nan'."""
    import numpy as np

    from screener import api_v2
    st = api_v2._state()
    uni = st["universe"].copy()
    uni["industry"] = np.nan
    monkeypatch.setitem(st, "universe", uni)
    item = client.post("/api/v2/watchlist", json={"symbol": "PULLBK"}).json()
    try:
        r = client.get("/api/v2/watchlist")
        assert r.status_code == 200, r.text
        assert all(i["industry"] is None for i in r.json()["items"])
        assert client.get("/api/v2/symbols/PULLBK").json()["industry"] is None
    finally:
        client.delete(f"/api/v2/watchlist/{item['id']}")
    assert api_v2._text(float("nan")) is None and api_v2._text("Banks") == "Banks"


def test_follow_and_picks(tmp_path, monkeypatch):
    from screener import config, presets
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert client.get("/api/v2/screens/followed").json() == []
    p = next(x for x in presets.active_presets() if x["id"] == "weekly_up_daily_dip")
    rows = client.post("/api/v2/screens/followed",
                       json={"name": "Screening for: dip", "spec": {**p["spec"], "as_of": "2026-01-02"}}).json()
    assert len(rows) == 1 and rows[0]["name"] == "Dip" and "as_of" not in rows[0]["spec"]
    again = client.post("/api/v2/screens/followed", json={"name": "Dip again", "spec": p["spec"]}).json()
    assert len(again) == 1 and again[0]["name"] == "Dip again"        # same screen: replaced, not duplicated
    assert client.post("/api/v2/screens/followed", json={"name": "x", "spec": {"conditions": []}}).status_code == 422
    pk = client.get("/api/v2/picks", params={"min_turnover_cr": 0, "n": 3}).json()
    assert pk["screens"][0]["source"] == "followed"
    run_syms = {m["symbol"] for m in client.post("/api/v2/screens/run", json={"spec": p["spec"]}).json()["matches"]}
    assert {x["symbol"] for x in pk["picks"]} <= run_syms and len(pk["picks"]) <= 3
    vr = [x["vol_ratio"] or 0 for x in pk["picks"]]
    assert vr == sorted(vr, reverse=True)
    for x in pk["picks"]:
        assert x["stop"] is None or x["stop"] < x["close"]
    strict = client.get("/api/v2/picks", params={"min_turnover_cr": 1e9}).json()
    assert strict["picks"] == [] and strict["considered"] == pk["considered"]
    by_value = client.get("/api/v2/picks", params={"min_turnover_cr": 0, "rank": "turnover"}).json()
    to = [x["turnover_cr"] or 0 for x in by_value["picks"]]
    assert to == sorted(to, reverse=True)
    assert client.delete(f"/api/v2/screens/followed/{rows[0]['spec_hash']}").json() == []


def test_picks_callable_directly_as_the_bot_does():
    """The bot calls api_v2.picks(n=5) in-process: defaults must be plain
    values, not FastAPI Query objects (found 21 Dec: TypeError)."""
    from screener import api_v2
    out = api_v2.picks(n=5)
    assert out.min_turnover_cr == 5.0 and out.rank == "rel_volume"
