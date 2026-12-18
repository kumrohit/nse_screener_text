"""Stock-specific events (screener/events.py) and intraday bars
(screener/intraday.py): parsers on NSE-shaped payloads, refresh
bookkeeping, unusual-move detection, linking, and the API."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from screener import api_v2, config, events, intraday, webapp

REAL_REFRESH = events.refresh      # conftest stubs it for every test
NOW = "2026-12-15T19:00:00"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
    return tmp_path


# ------------------------------------------------------------------ classify
@pytest.mark.parametrize("title,detail,expected", [
    ("Financial Results", "", ("results", "high")),
    ("Credit Rating", "CRISIL has downgraded the long-term rating", ("rating", "high")),
    ("Credit Rating", "ICRA has reaffirmed the rating at AA", ("rating", "medium")),
    ("Acquisition", "", ("m&a", "medium")),
    ("Amalgamation/Merger", "", ("m&a", "high")),
    ("Disclosure under SEBI Takeover Regulations", "", ("stake_change", "medium")),
    ("General Updates", "Bank has informed the Exchange about Change in Interest Rate",
     ("guidance", "medium")),
    ("General Updates", "Company has informed the Exchange about an update", ("noise", "low")),
    ("Monitoring Agency Report", "CARE Ratings, monitoring agency", ("noise", "low")),
    ("Clarification - Financial Results", "", ("noise", "low")),
    ("Spurt in Volume", "", ("noise", "low")),
    ("Outcome of Board Meeting", "approved the unaudited financial results", ("results", "high")),
    ("Outcome of Board Meeting", "approved the appointment of an independent director",
     ("management", "medium")),
    ("Outcome of Board Meeting", "", ("board_meeting", "medium")),
    ("Press Release", "commissioned a new plant", ("operations", "medium")),
    ("Press Release", "", ("press_release", "medium")),
    ("Credit Rating- Revision", "", ("rating", "high")),
    ("Corporate Insolvency Resolution Process", "", ("default", "high")),
    ("Action(s) taken or orders passed", "", ("regulatory", "medium")),
    ("Bagging/Receiving of orders/contracts", "bagged an order worth Rs 450 crore",
     ("orders", "medium")),
    ("Resignation of Statutory Auditors", "", ("management", "high")),
    ("Cessation", "Cessation of independent director", ("management", "medium")),
    ("Updates", "Show cause notice received from SEBI", ("regulatory", "high")),
    ("Trading Window", "", ("noise", "low")),
    ("Analysts/Institutional Investor Meet/Con. Call Updates", "", ("noise", "low")),
    ("Something new", "", ("other", "low")),
])
def test_classify(title, detail, expected):
    assert events.classify(title, detail) == expected


def test_classify_calendar():
    assert events.classify_calendar("Financial Results/Dividend") == ("results", "high")
    assert events.classify_calendar("Fund Raising") == ("fund_raising", "medium")
    assert events.classify_calendar("Other business") == ("board_meeting", "medium")


# ------------------------------------------------------------------ parsers
def test_parse_announcements_accepts_field_variants():
    payload = [
        {"symbol": "TCS", "desc": "Financial Results", "an_dt": "11-Dec-2026 18:42:10",
         "attchmntText": "Results for Q3", "attchmntFile": "https://x/a.pdf",
         "seq_id": "123"},
        {"sm_symbol": "INFY", "subject": "Credit Rating",
         "sort_date": "2026-12-10 09:05:00", "details": "upgraded to AAA"},
        {"symbol": "BAD"},          # no date: dropped, never crashes
    ]
    df = events.parse_announcements({"data": payload}, NOW)
    assert list(df["symbol"]) == ["TCS", "INFY"]
    tcs = df.iloc[0]
    assert tcs["uid"] == "ann:123" and tcs["time"] == "18:42"
    assert tcs["date"] == pd.Timestamp("2026-12-11")
    assert (tcs["category"], tcs["importance"]) == ("results", "high")
    assert df.iloc[1]["category"] == "rating" and df["date"].dtype == "datetime64[ns]"


def test_parse_calendar():
    df = events.parse_calendar([{"symbol": "HDFCBANK", "company": "HDFC Bank",
                                 "purpose": "Financial Results",
                                 "bm_desc": "To consider results", "date": "17-Jan-2027"}],
                               NOW)
    r = df.iloc[0]
    assert r["date"] == pd.Timestamp("2027-01-17") and r["importance"] == "high"
    assert r["title"].startswith("Board meeting: Financial Results")


def test_parse_deals_csv_with_nse_headers():
    csv = ('"Date ","Symbol ","Security Name ","Client Name ","Buy / Sell ",'
           '"Quantity Traded ","Trade Price / Wght. Avg. Price ","Remarks "\n'
           '"12-DEC-2026","ABC","ABC Ltd","BIG FUND LP","BUY","2,500,000","410.50","-"\n'
           '"12-DEC-2026","ABC","ABC Ltd","PROMOTER CO","SELL","10,000","411.00","-"\n')
    df = events.parse_deals(csv, "bulk_deal", NOW)
    assert len(df) == 2
    big = df.iloc[0]
    assert big["value_cr"] == pytest.approx(2_500_000 * 410.5 / 1e7)
    assert big["importance"] == "high" and "BIG FUND LP bought 25.00 lakh" in big["title"]  # ₹102 cr
    assert df.iloc[1]["importance"] == "low" and "sold" in df.iloc[1]["title"]
    assert events.parse_deals("", "bulk_deal", NOW).empty


def test_parse_insider():
    df = events.parse_insider({"data": [
        {"symbol": "XYZ", "acqName": "Promoter Holdings", "personCategory": "Promoter Group",
         "tdpTransactionType": "Pledge Creation", "secAcq": "1000000", "secVal": "0",
         "acqtoDt": "10-Dec-2026"},
        {"symbol": "XYZ", "acqName": "A Director", "personCategory": "Director",
         "tdpTransactionType": "Sell", "secAcq": "5000", "secVal": "2500000",
         "acqfromDt": "09-Dec-2026"},
    ]}, NOW)
    assert list(df["category"]) == ["pledge", "insider_sell"]
    assert list(df["importance"]) == ["high", "low"]


def test_parse_fno_ban():
    text = "Securities in Ban For Trade Date 15-DEC-2026:\n1,RBLBANK\n2,SAIL\n"
    df = events.parse_fno_ban(text, dt.date(2026, 12, 15), NOW)
    assert list(df["symbol"]) == ["RBLBANK", "SAIL"] and set(df["importance"]) == {"high"}


# ------------------------------------------------------------------ refresh
class FakeClient:
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def get(self, url, params=None, as_json=True):
        self.calls.append(url)
        for f in self.fail:
            if f in url:
                raise RuntimeError("HTTP 403")
        if "corporate-announcements" in url:
            return [{"symbol": "TCS", "desc": "Financial Results",
                     "an_dt": "11-Dec-2026 18:42:10", "seq_id": "1"}]
        if "event-calendar" in url:
            return [{"symbol": "TCS", "purpose": "Financial Results",
                     "date": "08-Jan-2027"}]
        if "bulk-block" in url:
            return "Date,Symbol,Client Name,Buy / Sell,Quantity Traded,Trade Price / Wght. Avg. Price\n"
        if "corporates-pit" in url:
            return {"data": []}
        if "sec_ban" in url:
            return "Securities in Ban:\n1,SAIL\n"
        raise AssertionError(url)


def test_refresh_records_each_source_and_never_stops_on_one_failure(data_dir):
    client = FakeClient(fail=["corporates-pit"])
    rep = REAL_REFRESH(days_back=2, days_ahead=30, today=dt.date(2026, 12, 15),
                       client=client)
    assert rep["announcement"] == 1 and rep["calendar"] == 1
    assert rep["insider"].startswith("error") and rep["fno_ban"] >= 1
    status = events.read_status()
    assert status["announcement"]["ok"] and not status["insider"]["ok"]
    # second run: same uids, nothing new, store not duplicated
    rep2 = REAL_REFRESH(days_back=2, days_ahead=30, today=dt.date(2026, 12, 15),
                        client=FakeClient())
    assert rep2["announcement"] == 0
    df = events.load()
    assert df["uid"].is_unique and set(df["source"]) >= {"announcement", "calendar", "fno_ban"}


def test_windows_chunk_long_ranges():
    w = list(events._windows(dt.date(2026, 1, 1), dt.date(2026, 3, 15), 30))
    assert w[0] == (dt.date(2026, 1, 1), dt.date(2026, 1, 30))
    assert w[-1][1] == dt.date(2026, 3, 15) and len(w) == 3


def test_corporate_actions_become_events(data_dir):
    pd.DataFrame({"symbol": ["A", "A", "B"],
                  "ex_date": pd.to_datetime(["2026-01-05", "2026-06-01", "2026-03-01"]),
                  "subject": ["Dividend - Rs 5 Per Share", "Bonus 1:1", "Demerger"],
                  "series": "EQ", "factor": [np.nan, 0.5, np.nan],
                  "factor_source": None}).to_parquet(config.CORP_ACTIONS_STORE)
    df = events.corporate_action_events(["A", "B"]).set_index("title")
    assert df.loc["Ex-date: Dividend - Rs 5 Per Share", "importance"] == "low"
    assert df.loc["Ex-date: Bonus 1:1", "importance"] == "medium"
    assert df.loc["Ex-date: Demerger", "importance"] == "high"


# ------------------------------------------------------------------ unusual moves
def _panels(n=200, jump_day=150, jump=0.09, vol_spike_day=170, market_day=120):
    rng = np.random.default_rng(7)
    idx = pd.bdate_range("2026-01-01", periods=n)
    mkt = rng.normal(0, 0.008, n)
    mkt[market_day] = 0.05                     # everyone moves: not idiosyncratic
    panels, rows = {}, []
    for k in range(7):
        r = mkt + rng.normal(0, 0.01, n)
        if k == 0:
            r[jump_day] += jump                # stock-specific jump
        if k == 2:                             # 6x+ volume with a 3.5% move
            r[vol_spike_day] += 0.035
        close = 100 * np.cumprod(1 + r)
        vol = np.full(n, 1e6)
        if k in (1, 2):
            vol[vol_spike_day] = 7e6
        panels[f"S{k}"] = pd.DataFrame({"open": close, "high": close, "low": close,
                                        "close": close, "volume": vol}, index=idx)
        rows.append({"symbol": f"S{k}", "name": f"Stock {k}", "industry": "Tech"})
    bench = pd.Series(100 * np.cumprod(1 + mkt), index=idx)
    return panels, pd.DataFrame(rows), bench, idx


def test_flags_the_idiosyncratic_jump_not_the_market_day():
    panels, uni, bench, idx = _panels()
    f = events.move_frames(panels, uni, bench)
    s0 = events.flag_moves(f, "S0")
    assert idx[150] in s0.index
    assert idx[120] not in s0.index            # +5% for everyone is not news
    row = s0.loc[idx[150]]
    assert row["basis"] == "sector" and row["z"] > events.MOVE_Z
    assert row["abnormal"] == pytest.approx(0.09, abs=0.03)
    # a volume spike on an ordinary price day is not flagged on its own
    s1 = events.flag_moves(f, "S1")
    assert idx[170] not in s1.index and f.vol_ratio.loc[idx[170], "S1"] >= 6


def test_a_volume_spike_with_a_real_move_is_flagged():
    panels, uni, bench, idx = _panels()
    f = events.move_frames(panels, uni, bench)
    assert idx[170] in events.flag_moves(f, "S2").index


def test_thin_sector_falls_back_to_beta_times_market():
    panels, uni, bench, idx = _panels()
    uni.loc[uni["symbol"] == "S0", "industry"] = "Lonely"
    f = events.move_frames(panels, uni, bench)
    assert f.basis.loc[idx[150], "S0"] == "market"
    assert idx[150] in events.flag_moves(f, "S0").index


def test_movers_on_ranks_the_day():
    panels, uni, bench, idx = _panels()
    f = events.move_frames(panels, uni, bench)
    top = events.movers_on(f, idx[150])
    assert top.index[0] == "S0" and top["date"].iloc[0] == idx[150]
    assert events.movers_on(f, idx[150], symbols={"S3"}).empty


def test_link_events_takes_the_day_and_the_day_before():
    idx = pd.bdate_range("2026-12-07", periods=5)      # Mon..Fri
    moves = pd.DataFrame({"z": [5.0]}, index=[idx[2]])  # Wednesday
    ev = events._frame([
        {"uid": "a", "symbol": "X", "date": idx[1], "source": "announcement",
         "category": "results", "importance": "high", "title": "Results"},
        {"uid": "b", "symbol": "X", "date": idx[0], "source": "announcement",
         "category": "orders", "importance": "medium", "title": "too early"},
        {"uid": "c", "symbol": "X", "date": idx[2], "source": "announcement",
         "category": "noise", "importance": "low", "title": "Trading window"},
    ])
    assert events.link_events(moves, ev, idx) == {idx[2]: ["a"]}


# ------------------------------------------------------------------ API
@pytest.fixture
def live_state(monkeypatch, data_dir):
    panels, uni, bench, idx = _panels()
    st = {"mode": "live", "panels": panels, "universe": uni, "benchmark": bench,
          "as_of": str(idx[150].date())}
    monkeypatch.setattr(api_v2, "_state", lambda: st)
    api_v2._MOVES.clear()
    events.save_merged(events.parse_announcements([
        {"symbol": "S0", "desc": "Financial Results", "an_dt":
         f"{idx[149].strftime('%d-%b-%Y')} 18:30:00", "seq_id": "9"},
        {"symbol": "S0", "desc": "Financial Results", "an_dt":
         f"{(idx[150] + pd.Timedelta(days=20)).strftime('%d-%b-%Y')}", "seq_id": "10"},
    ], NOW))
    return st, idx


def test_symbol_events_api(live_state):
    st, idx = live_state
    j = TestClient(webapp.app).get("/api/v2/symbols/S0/events").json()
    assert [e["uid"] for e in j["upcoming"]] == ["ann:10"]
    assert j["recent"][0]["uid"] == "ann:9"
    jump = next(m for m in j["moves"] if m["date"] == str(idx[150].date()))
    assert jump["events"] == ["ann:9"] and jump["basis"] == "sector"
    assert {s["name"] for s in j["sources"]} == set(events.SOURCES)


def test_movers_api(live_state):
    st, idx = live_state
    j = TestClient(webapp.app).get("/api/v2/events/movers").json()
    assert j["date"] == str(idx[150].date())
    top = j["movers"][0]
    assert top["symbol"] == "S0" and top["sector"] == "Tech"
    assert [e["uid"] for e in top["linked"]] == ["ann:9"]


def test_symbol_events_explains_an_empty_store(monkeypatch, data_dir):
    j = TestClient(webapp.app).get("/api/v2/symbols/ALPHA/events").json()
    assert j["recent"] == [] and "events-refresh" in j["notes"][0]


# ------------------------------------------------------------------ intraday
def _yahoo_frame(day="2026-12-14", n=76, tz="Asia/Kolkata"):
    idx = pd.date_range(f"{day} 09:15", periods=n, freq="5min", tz=tz)
    c = np.linspace(100, 110, n)
    return pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c,
                         "Volume": np.full(n, 1000.0), "Dividends": 0.0}, index=idx)


def test_normalize_converts_to_ist_and_keeps_the_session():
    raw = _yahoo_frame(tz="UTC")               # 09:15 UTC = 14:45 IST
    df = intraday.normalize(raw)
    assert df.index.min().strftime("%H:%M") == "14:45"
    assert df.index.max().time() < dt.time(15, 30)
    assert list(df.columns) == intraday.COLUMNS and df.index.tz is None
    assert df.index.dtype == "datetime64[ns]"


def test_get_bars_caches_merges_and_serves_stale(data_dir):
    calls = []

    def fetch(sym, interval, days):
        calls.append(days)
        return intraday.normalize(_yahoo_frame("2026-12-14"))

    bars, meta = intraday.get_bars("ABC", "5m", 5, refresh=True, fetch=fetch)
    assert len(bars) == 75 and not meta["stale"]    # 09:15..15:25
    assert intraday.cache_path("ABC", "5m").exists()

    def fetch2(sym, interval, days):
        return intraday.normalize(_yahoo_frame("2026-12-15"))
    bars, _ = intraday.get_bars("ABC", "5m", 5, refresh=True, fetch=fetch2)
    assert bars.index.normalize().nunique() == 2   # the cache grew

    def broken(sym, interval, days):
        raise RuntimeError("yahoo down")
    bars, meta = intraday.get_bars("ABC", "5m", 5, refresh=True, fetch=broken)
    assert meta["stale"] and "yahoo down" in meta["error"] and len(bars) == 150
    with pytest.raises(intraday.IntradayError):
        intraday.get_bars("NEW", "5m", 5, refresh=True, fetch=broken)


def test_vwap_and_sessions():
    bars = intraday.normalize(_yahoo_frame())
    v = intraday.with_vwap(bars)
    assert v["vwap"].iloc[0] == pytest.approx(100.0)
    assert (v["vwap"] <= v["close"] + 1e-9).all()  # rising prices: vwap lags
    s = intraday.sessions(bars).iloc[0]
    assert s["volume"] == 75_000 and s["or_high"] < s["high"]
    assert s["close_30m_volume_share"] == pytest.approx(6 / 75)


def test_intraday_api(monkeypatch, data_dir):
    monkeypatch.setattr(api_v2, "_state", lambda: {"mode": "live"})
    monkeypatch.setattr(intraday, "_PROVIDERS", {
        "yfinance": lambda s, i, d: intraday.normalize(_yahoo_frame())})
    j = TestClient(webapp.app).get("/api/v2/symbols/abc/intraday?interval=5m").json()
    assert j["symbol"] == "ABC" and len(j["bars"]) == 75
    first = j["bars"][0]
    assert dt.datetime.fromtimestamp(first["t"], dt.timezone.utc).strftime("%H:%M") == "09:15"
    assert j["sessions"][0]["volume"] == 75_000 and j["source"] == "yfinance"
    bad = TestClient(webapp.app).get("/api/v2/symbols/abc/intraday?interval=7m")
    assert bad.status_code == 503


def test_intraday_in_demo_mode_is_explained():
    r = TestClient(webapp.app).get("/api/v2/symbols/ALPHA/intraday")
    assert r.status_code == 409



def test_parse_deals_json_and_loud_failures():
    j = {"data": [{"BD_DT_DATE": "12-Dec-2026", "BD_SYMBOL": "ABC", "BD_SCRIP_NAME": "ABC Ltd",
                   "BD_CLIENT_NAME": "BIG FUND", "BD_BUY_SELL": "SELL", "BD_QTY_TRD": 300000,
                   "BD_TP_WATP": 500.0, "BD_REMARKS": "-"}]}
    df = events.parse_deals(__import__("json").dumps(j), "block_deal", NOW)
    assert len(df) == 1 and df.iloc[0]["value_cr"] == pytest.approx(15.0)
    assert "BIG FUND sold 3.00 lakh" in df.iloc[0]["title"]
    assert events.parse_deals('{"data": []}', "bulk_deal", NOW).empty
    with pytest.raises(events.UnexpectedResponse, match="HTML"):
        events.parse_deals("<!DOCTYPE html><html>Access Denied</html>", "bulk_deal", NOW)
    with pytest.raises(events.UnexpectedResponse, match="no deal data"):
        events.parse_deals('{"error": "Resource not found"}', "bulk_deal", NOW)


def test_stored_rows_are_reclassified_once(data_dir):
    old = events._frame([{"uid": "a", "symbol": "X", "date": pd.Timestamp("2026-12-01"),
                          "source": "announcement", "category": "other", "importance": "low",
                          "title": "Bagging/Receiving of orders/contracts", "detail": ""}])
    events.save_merged(old)
    df = events.load()
    assert df.iloc[0]["category"] == "orders"
    assert events.read_status()["_classifier"] == events.CLASSIFIER_VERSION
    assert events.storage.read_parquet(events.store_path()).iloc[0]["category"] == "orders"


def test_deals_are_fetched_a_day_at_a_time_and_capped_days_reported(data_dir):
    class DealClient:
        def __init__(self):
            self.days = []

        def get(self, url, params=None, as_json=True, referer=None):
            assert params["from"] == params["to"]          # one day per request
            self.days.append(params["from"])
            n = events.DEALS_ROW_CAP if params["from"] == "15-12-2026" else 2
            rows = [{"BD_DT_DATE": params["from"], "BD_SYMBOL": f"S{i}",
                     "BD_CLIENT_NAME": "FUND", "BD_BUY_SELL": "BUY",
                     "BD_QTY_TRD": 100000, "BD_TP_WATP": 2000.0} for i in range(n)]
            return __import__("json").dumps({"data": rows})

    c = DealClient()
    rep = REAL_REFRESH(days_back=4, today=dt.date(2026, 12, 16), client=c,
                       sources=("bulk_deal",))
    assert c.days == ["14-12-2026", "15-12-2026", "16-12-2026"]   # 12-13 is a weekend
    assert "may be incomplete: 2026-12-15" in rep["bulk_deal"]
    assert events.read_status()["bulk_deal"]["warning"].startswith("1 day(s)")
    df = events.load()
    assert len(df) == 74 and (df["importance"] == "medium").all()   # 1 lakh x ₹2,000 = ₹20 cr


def test_reclassification_regrades_stored_deals(data_dir):
    events.save_merged(events._frame([{"uid": "d", "symbol": "X", "date": pd.Timestamp("2026-12-08"),
                                       "source": "bulk_deal", "category": "deal", "importance": "medium",
                                       "title": "Bulk deal", "value_cr": 8042.6}]))
    assert events.load().iloc[0]["importance"] == "high"
