"""Phase 1 (NSE price history) — no network: every NSE call is mocked.

Covers: more series and the pre-Jul-2024 archive fallback in
`fetch_day`, the resumable backfill (incl. weekend special sessions),
the corporate-actions store and its review list, the PRIMARY_SOURCE read
path that stitches NSE and Yahoo, and the source comparison that the
cutover decision rests on.
"""
from __future__ import annotations

import datetime as dt
import io
import zipfile

import numpy as np
import pandas as pd
import pytest

from screener import bhavcopy, config, data_ingest, panel_store, verify


class _Resp:
    def __init__(self, text="", status_code=200, content=b""):
        self.text, self.status_code, self.content = text, status_code, content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


_FULL = (
    "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, "
    "LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, "
    "NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
    "STLTECH, BE, 11-Dec-2026, 90, 91, 93, 89, 92, 92, 91, 1000, 1, 1, 900, 90\n"
    "EMBASSY, RR, 11-Dec-2026, 400, 401, 405, 399, 404, 404, 402, 500, 1, 1, 100, 20\n"
    "DUAL, EQ, 11-Dec-2026, 10, 10, 11, 9, 10.5, 10.5, 10, 100, 1, 1, 50, 50\n"
    "DUAL, BE, 11-Dec-2026, 10, 10, 11, 9, 10.4, 10.4, 10, 5, 1, 1, 5, 100\n"
    "BOND1, GS, 11-Dec-2026, 100, 100, 100, 100, 100, 100, 100, 1, 1, 1, 1, 100\n"
)


def _legacy_zip(day="03-JUN-2022"):
    csv = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,"
           "TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
           f"OLDCO,EQ,100,110,95,105,105,100,2000,210000,{day},40,INE0,\n"
           f"BONDX,N1,100,100,100,100,100,100,1,100,{day},1,INE1,\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"cm{day.replace('-', '')}bhav.csv", csv)
    return buf.getvalue()


class TestFetchDay:
    def test_keeps_be_rr_series_and_prefers_eq(self, monkeypatch):
        monkeypatch.setattr(bhavcopy.requests, "get",
                            lambda url, headers=None, timeout=None: _Resp(_FULL))
        df = bhavcopy.fetch_day(dt.date(2026, 12, 11)).set_index("symbol")
        assert set(df.index) == {"STLTECH", "EMBASSY", "DUAL"}
        assert df.loc["DUAL", "series"] == "EQ"
        assert df.loc["DUAL", "close"] == 10.5

    def test_falls_back_to_legacy_archive(self, monkeypatch):
        def get(url, headers=None, timeout=None):
            if "sec_bhavdata_full" in url:
                return _Resp(status_code=404)
            assert "/content/historical/EQUITIES/2022/JUN/cm03JUN2022bhav" in url
            return _Resp(content=_legacy_zip())
        monkeypatch.setattr(bhavcopy.requests, "get", get)
        df = bhavcopy.fetch_day(dt.date(2022, 6, 3))
        assert list(df["symbol"]) == ["OLDCO"]
        assert df.iloc[0]["close"] == 105
        assert np.isnan(df.iloc[0]["delivery_pct"])

    def test_neither_source_is_none(self, monkeypatch):
        monkeypatch.setattr(bhavcopy.requests, "get",
                            lambda url, headers=None, timeout=None:
                            _Resp(status_code=404))
        assert bhavcopy.fetch_day(dt.date(2022, 6, 4)) is None


def _day_frame(d, symbol="AAA", close=100.0):
    return pd.DataFrame({"symbol": [symbol], "series": ["EQ"],
                         "date": [pd.Timestamp(d)], "open": [close],
                         "high": [close], "low": [close], "close": [close],
                         "volume": [100.0], "delivery_pct": [50.0]})


class TestBackfill:
    @pytest.fixture(autouse=True)
    def _store(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "bhav.parquet")

    def test_includes_weekend_sessions_and_resumes(self, monkeypatch):
        calls = []

        def fake(d, legacy_fallback=True):
            calls.append(d)
            # Sunday 8 Nov 2026: Diwali Muhurat session
            if d.weekday() >= 5 and d != dt.date(2026, 11, 8):
                return None
            return _day_frame(d)
        monkeypatch.setattr(bhavcopy, "fetch_day", fake)
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
        rep = bhavcopy.backfill_bhavcopy(dt.date(2026, 11, 2),
                                         dt.date(2026, 11, 13),
                                         checkpoint_every=3,
                                         progress=lambda m: None)
        store = pd.read_parquet(config.BHAVCOPY_STORE)
        assert pd.Timestamp("2026-11-08") in set(store["date"])
        assert rep["fetched"] == 11 and rep["no_file"] == []
        calls.clear()
        rep2 = bhavcopy.backfill_bhavcopy(dt.date(2026, 11, 2),
                                          dt.date(2026, 11, 13),
                                          progress=lambda m: None)
        assert rep2["fetched"] == 0
        assert all(c.weekday() >= 5 for c in calls)   # only the empty days

    def test_failed_day_is_reported_not_fatal(self, monkeypatch):
        def fake(d, legacy_fallback=True):
            if d == dt.date(2026, 11, 4):
                raise RuntimeError("throttled")
            return _day_frame(d) if d.weekday() < 5 else None
        monkeypatch.setattr(bhavcopy, "fetch_day", fake)
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
        rep = bhavcopy.backfill_bhavcopy(dt.date(2026, 11, 2),
                                         dt.date(2026, 11, 6),
                                         progress=lambda m: None)
        assert rep["failed"] == ["2026-11-04"] and rep["fetched"] == 4


class TestCorporateActions:
    def test_chunks_merge_and_review(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
        ranges = []

        def fake(a, b):
            ranges.append((a, b))
            if a.month == 1:
                return pd.DataFrame({
                    "symbol": ["MOTILALOFS", "VEDL", "ABC"],
                    "ex_date": pd.to_datetime(["2024-06-10", "2024-01-20",
                                               "2024-01-25"]),
                    "subject": ["Bonus 3:1", "Demerger", "Dividend - Rs 5 Per Share"],
                    "series": ["EQ"] * 3,
                    "factor": [0.25, np.nan, np.nan]})
            return pd.DataFrame()
        monkeypatch.setattr(bhavcopy, "fetch_corporate_actions", fake)
        store, review = bhavcopy.update_corporate_actions(
            dt.date(2024, 1, 1), dt.date(2024, 7, 31), chunk_days=90)
        assert len(ranges) == 3 and ranges[0] == (dt.date(2024, 1, 1),
                                                  dt.date(2024, 3, 30))
        assert len(store) == 3
        assert list(review["symbol"]) == ["VEDL"]   # dividend isn't review


def _px(symbol, dates, closes):
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"symbol": symbol, "date": pd.to_datetime(dates),
                         "open": c, "high": c, "low": c, "close": c,
                         "volume": 100.0})


class TestReadPath:
    def test_stitch_prefers_nse_and_rescales_yahoo_history(self):
        dates = pd.bdate_range("2026-01-01", periods=30)
        yahoo = _px("AAA", dates, np.linspace(90, 119, 30))   # dividend-adjusted
        nse = _px("AAA", dates[20:], np.linspace(110, 119, 10) * 1.02)
        out = data_ingest.stitch_sources(nse, yahoo).set_index("date")
        assert len(out) == 30
        assert out.loc[dates[25], "close"] == pytest.approx(
            nse.set_index("date").loc[dates[25], "close"])
        # Yahoo part carried onto NSE's level: no jump at the stitch
        jump = out["close"].pct_change().abs().max()
        assert jump < 0.03

    def test_symbol_without_nse_comes_from_yahoo(self):
        dates = pd.bdate_range("2026-01-01", periods=5)
        out = data_ingest.stitch_sources(_px("AAA", dates, [1] * 5),
                                         _px("BBB", dates, [2] * 5))
        assert set(out["symbol"]) == {"AAA", "BBB"}

    def test_primary_source_switch(self, tmp_path, monkeypatch):
        dates = pd.bdate_range("2026-01-01", periods=10)
        yahoo = _px("AAA", dates, range(100, 110))
        bhav = _px("AAA", dates, range(200, 210)).assign(delivery_pct=50.0)
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
        bhav.to_parquet(config.BHAVCOPY_STORE, index=False)
        monkeypatch.setattr(config, "PRIMARY_SOURCE", "yfinance")
        assert data_ingest.load_prices(yahoo=yahoo)["close"].iloc[0] == 100
        monkeypatch.setattr(config, "PRIMARY_SOURCE", "bhavcopy")
        assert data_ingest.load_prices(yahoo=yahoo)["close"].iloc[0] == 200
        monkeypatch.setattr(config, "PRIMARY_SOURCE", "nonsense")
        with pytest.raises(ValueError):
            data_ingest.load_prices(yahoo=yahoo)

    def test_nse_split_is_adjusted_with_volume(self, tmp_path, monkeypatch):
        dates = pd.bdate_range("2026-11-24", periods=6)
        bhav = _px("TECHM", dates, [1800, 1810, 1820, 1830, 915, 920])
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
        bhav.to_parquet(config.BHAVCOPY_STORE, index=False)
        pd.DataFrame({"symbol": ["TECHM"], "ex_date": [dates[4]],
                      "subject": ["Bonus 1:1"], "series": ["EQ"],
                      "factor": [0.5]}).to_parquet(config.CORP_ACTIONS_STORE)
        adj = data_ingest.bhavcopy_adjusted().set_index("date")
        assert adj.loc[dates[3], "close"] == pytest.approx(915)
        assert adj.loc[dates[3], "volume"] == pytest.approx(200)
        assert adj.loc[dates[4], "close"] == 915

    def test_panel_cache_rebuilds_when_source_changes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        monkeypatch.setattr(config, "PRICE_STORE", tmp_path / "nifty500" / "prices.parquet")
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
        from screener import repairs
        monkeypatch.setattr(repairs, "repairs_file",
                            lambda uid=None: tmp_path / "rep.json")
        dates = pd.bdate_range("2025-01-01", periods=80)
        prices = _px("AAA", dates, np.linspace(100, 180, 80))
        config.PRICE_STORE.parent.mkdir(parents=True)
        prices.to_parquet(config.PRICE_STORE, index=False)
        monkeypatch.setattr(config, "PRIMARY_SOURCE", "yfinance")
        panel_store.load_or_build("nifty500")
        assert panel_store._load_cached("nifty500") is not None
        monkeypatch.setattr(config, "PRIMARY_SOURCE", "bhavcopy")
        assert panel_store._load_cached("nifty500") is None


class TestCompareSources:
    def test_special_session_does_not_create_false_disagreements(self):
        """NSE has Sunday 8 Nov (Muhurat); Yahoo doesn't. Monday's return
        must be measured over the same two dates in both."""
        d_y = pd.to_datetime(["2026-11-05", "2026-11-06", "2026-11-09"])
        d_n = pd.to_datetime(["2026-11-05", "2026-11-06", "2026-11-08",
                              "2026-11-09"])
        yahoo = _px("AAA", d_y, [100, 101, 103])
        nse = _px("AAA", d_n, [100, 101, 102, 103])
        summary, bad = verify.compare_sources(yahoo, nse)
        assert bad.empty and summary.loc[0, "unexplained_days"] == 0

    def test_dividend_day_is_explained(self):
        d = pd.bdate_range("2026-08-10", periods=4)
        yahoo = _px("COALINDIA", d, [400, 404, 404, 406])
        nse = _px("COALINDIA", d, [400, 404, 390, 392])       # Rs 14 ex-div
        acts = pd.DataFrame({"symbol": ["COALINDIA"], "ex_date": [d[2]],
                             "subject": ["Interim Dividend - Rs 14 Per Share"],
                             "series": ["EQ"], "factor": [np.nan]})
        summary, bad = verify.compare_sources(yahoo, nse, actions=acts)
        assert list(bad["explained"]) == ["dividend"]
        assert summary.loc[0, "unexplained_days"] == 0

    def test_unadjusted_split_is_unexplained_without_actions(self):
        d = pd.bdate_range("2026-11-24", periods=4)
        yahoo = _px("TECHM", d, [900, 905, 910, 915])
        nse = _px("TECHM", d, [1800, 1810, 1820, 915])
        summary, bad = verify.compare_sources(yahoo, nse)
        assert list(bad["explained"]) == ["unexplained"]
        assert summary.loc[0, "unexplained_days"] == 1


class TestThrottling:
    """2026-12-12: after ~200 fast fetches NSE answered 200 with a page
    that wasn't the CSV, and the backfill crashed in the CSV parser."""

    def test_non_file_reply_is_retried_then_fails_cleanly(self, monkeypatch):
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
        monkeypatch.setattr(bhavcopy.requests, "get",
                            lambda url, headers=None, timeout=None:
                            _Resp("<html>Access Denied</html>"))
        with pytest.raises(RuntimeError, match="not a bhavcopy file"):
            bhavcopy.fetch_day(dt.date(2023, 3, 1))

    def test_recovers_when_retry_succeeds(self, monkeypatch):
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
        replies = iter([_Resp("<html>slow down</html>"), _Resp(_FULL)])
        monkeypatch.setattr(bhavcopy.requests, "get",
                            lambda url, headers=None, timeout=None: next(replies))
        assert len(bhavcopy.fetch_day(dt.date(2026, 12, 11))) == 3

    def test_stops_after_repeated_failures_and_keeps_progress(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
        good_until = dt.date(2026, 11, 10)

        def fake(d, legacy_fallback=True):
            if d.weekday() >= 5:
                return None
            if d <= good_until:
                return _day_frame(d)
            raise RuntimeError("throttled")
        monkeypatch.setattr(bhavcopy, "fetch_day", fake)
        rep = bhavcopy.backfill_bhavcopy(dt.date(2026, 11, 2),
                                         dt.date(2026, 11, 30),
                                         checkpoint_every=3,
                                         progress=lambda m: None)
        assert rep["stopped_early"]
        saved = set(pd.read_parquet(config.BHAVCOPY_STORE)["date"].dt.date)
        assert {dt.date(2026, 11, 2), dt.date(2026, 11, 10)} <= saved
        assert len(saved) == 7      # every good weekday, none lost

    def test_ctrl_c_keeps_progress(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)

        def fake(d, legacy_fallback=True):
            if d == dt.date(2026, 11, 6):
                raise KeyboardInterrupt
            return _day_frame(d) if d.weekday() < 5 else None
        monkeypatch.setattr(bhavcopy, "fetch_day", fake)
        with pytest.raises(KeyboardInterrupt):
            bhavcopy.backfill_bhavcopy(dt.date(2026, 11, 2),
                                       dt.date(2026, 11, 13),
                                       checkpoint_every=2,
                                       progress=lambda m: None)
        saved = set(pd.read_parquet(config.BHAVCOPY_STORE)["date"].dt.date)
        assert saved == {dt.date(2026, 11, d) for d in (2, 3, 4, 5)}


class TestXlsxReply:
    """2022-08-08: NSE served the full bhavcopy as an .xlsx."""

    def _xlsx_bytes(self):
        buf = io.BytesIO()
        pd.read_csv(io.StringIO(_FULL)).to_excel(buf, index=False)
        return buf.getvalue()

    def test_xlsx_is_parsed(self, monkeypatch):
        pytest.importorskip("openpyxl")
        content = self._xlsx_bytes()
        monkeypatch.setattr(bhavcopy.requests, "get",
                            lambda url, headers=None, timeout=None:
                            _Resp(content.decode("latin-1"), content=content))
        assert len(bhavcopy.fetch_day(dt.date(2022, 8, 8))) == 3

    def test_xlsx_without_openpyxl_uses_archive(self, monkeypatch):
        content = self._xlsx_bytes() if _has_openpyxl() else (
            b"PK\x03\x04" + b"[Content_Types].xml" + b"x" * 50)
        monkeypatch.setattr(bhavcopy, "_xlsx_to_text", lambda c: None)
        calls = []

        def fake_get(url, d):
            calls.append(url)
            if url.endswith(".zip"):
                return _Resp(content=b"PKzip")
            return _Resp(content.decode("latin-1"), content=content)
        monkeypatch.setattr(bhavcopy, "_get", fake_get)
        monkeypatch.setattr(bhavcopy, "_parse_legacy", lambda c: "parsed")
        assert bhavcopy.fetch_day(dt.date(2022, 8, 8)) == "parsed"
        assert calls[-1].endswith(".zip")


def _has_openpyxl():
    try:
        import openpyxl  # noqa: F401
        return True
    except ImportError:
        return False


class TestNonSessionDays:
    """NSE answers weekend dates with the previous session's file; those
    must not count as saved, and must not be re-downloaded every run."""

    def test_other_day_file_is_skipped_and_remembered(self, tmp_path,
                                                      monkeypatch):
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        monkeypatch.setattr(config, "BHAVCOPY_NO_SESSION",
                            tmp_path / "ns.json")
        monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
        calls = []

        def fake(d, legacy_fallback=True):
            calls.append(d)
            if d.weekday() == 5:                 # Saturday: Friday's file
                return _day_frame(d - dt.timedelta(days=1))
            if d.weekday() == 6:
                return None
            return _day_frame(d)
        monkeypatch.setattr(bhavcopy, "fetch_day", fake)
        start, end = dt.date(2026, 11, 2), dt.date(2026, 11, 15)
        rep = bhavcopy.backfill_bhavcopy(start, end, progress=lambda m: None)
        assert rep["fetched"] == 10 and rep["other_day"] == 2
        assert rep["no_file"] == []
        calls.clear()
        rep2 = bhavcopy.backfill_bhavcopy(start, end, progress=lambda m: None)
        assert calls == [] and rep2["requested"] == 0

    def test_recent_empty_days_are_retried(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "BHAVCOPY_NO_SESSION",
                            tmp_path / "ns.json")
        today = dt.date.today()
        bhavcopy._save_no_session([str(today - dt.timedelta(days=1)),
                                   str(today - dt.timedelta(days=30))])
        assert bhavcopy._load_no_session() == {today - dt.timedelta(days=30)}


class TestSourceCompareFindings:
    """From the first full 5-year comparison (2026-12-12)."""

    def test_bonus_with_hyphen_parses(self):
        assert bhavcopy.parse_adjustment_factor("Bonus- 1:2") == \
            pytest.approx(2 / 3, abs=1e-6)

    def _two(self, sym, closes_n, closes_y, start="2025-03-14"):
        dates = pd.bdate_range(start, periods=len(closes_n))
        n = pd.DataFrame({"symbol": sym, "date": dates, "close": closes_n})
        y = pd.DataFrame({"symbol": sym, "date": dates, "close": closes_y})
        return n, y, dates

    def test_timing_pair_is_labelled(self):
        # Yahoo repeats the prior close, then catches up next day
        n, y, _ = self._two("AAA", [100, 100, 110, 110], [100, 100, 100, 110])
        _, bad = verify.compare_sources(y, n, actions=pd.DataFrame(
            columns=["symbol", "ex_date", "subject", "factor"]))
        assert set(bad["explained"]) == {"timing"}

    def test_yahoo_early_dividend(self):
        n, y, dates = self._two("AAA", [100, 100, 100, 100],
                                [100, 100, 97, 97])
        acts = pd.DataFrame({"symbol": ["AAA"],
                             "ex_date": [dates[2] + pd.Timedelta(days=5)],
                             "subject": ["Dividend - Rs 3 Per Share"],
                             "factor": [np.nan]})
        _, bad = verify.compare_sources(y, n, actions=acts)
        assert list(bad["explained"]) == ["dividend (Yahoo early)"]

    def test_yahoo_seam(self):
        n, y, dates = self._two("AAA", [100, 100, 101, 101],
                                [100, 100, 25, 25])
        acts = pd.DataFrame({"symbol": ["AAA"],
                             "ex_date": [dates[2] + pd.Timedelta(days=60)],
                             "subject": ["Bonus 3:1"], "factor": [0.25]})
        _, bad = verify.compare_sources(y, n, actions=acts)
        assert list(bad["explained"]) == ["Yahoo seam"]

    def test_implied_demerger_factor(self):
        n, y, dates = self._two("SIE", [100, 100, 57, 58],
                                [100, 100, 97, 98.7])
        n["open"] = [100, 100, 50, 58]        # special pre-open price 50
        acts = pd.DataFrame({"symbol": ["SIE", "SIE"],
                             "ex_date": [dates[2], dates[3]],
                             "subject": ["Demerger", "Rights 1:4 @ Premium Rs 2/-"],
                             "factor": [np.nan, np.nan]})
        imp = bhavcopy.implied_factors(acts, n, y)
        dem = imp[imp["subject"] == "Demerger"].iloc[0]
        assert dem["status"] == "applied"
        # the ex-day OPEN, not the close-to-close ratio: the rally from
        # 50 to 57 after the open is a real return, kept in the series
        assert dem["implied_factor"] == pytest.approx(0.50, abs=1e-6)
        assert dem["method"] == "NSE ex-day open"
        rights = imp[imp["subject"] != "Demerger"].iloc[0]
        assert rights["status"] == "no adjustment needed"

    def test_implied_factor_used_for_prices_not_volume(self, tmp_path,
                                                       monkeypatch):
        monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
        monkeypatch.setattr(config, "IMPLIED_FACTORS_STORE",
                            tmp_path / "imp.parquet")
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        dates = pd.bdate_range("2025-04-01", periods=4)
        pd.DataFrame({"symbol": "SIE", "series": "EQ", "date": dates,
                      "open": [100, 100, 57, 57], "high": [100, 100, 57, 57],
                      "low": [100, 100, 57, 57], "close": [100, 100, 57, 57],
                      "volume": [10.0] * 4, "delivery_pct": [50.0] * 4}
                     ).to_parquet(config.BHAVCOPY_STORE)
        pd.DataFrame({"symbol": ["SIE"], "ex_date": [dates[2]],
                      "subject": ["Demerger"], "series": ["EQ"],
                      "factor": [np.nan]}).to_parquet(config.CORP_ACTIONS_STORE)
        bhavcopy.save_implied_factors(pd.DataFrame({
            "symbol": ["SIE"], "ex_date": [dates[2]], "subject": ["Demerger"],
            "implied_factor": [0.57], "nse_ret": [-43.0], "yahoo_ret": [0.0],
            "status": ["applied"]}))
        out = data_ingest.bhavcopy_adjusted()
        assert out["close"].round(4).tolist() == [57, 57, 57, 57]
        assert out["volume"].tolist() == [10.0] * 4
        assert bhavcopy.needs_review(bhavcopy.load_corporate_actions()).empty


class TestManualFactors:
    def _stores(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
        monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
        dates = pd.bdate_range("2026-04-27", periods=4)
        pd.DataFrame({"symbol": "VED", "series": "EQ", "date": dates,
                      "open": [100, 100, 35, 35], "high": [100, 100, 35, 35],
                      "low": [100, 100, 35, 35], "close": [100, 100, 35, 35],
                      "volume": [10.0] * 4, "delivery_pct": [50.0] * 4}
                     ).to_parquet(config.BHAVCOPY_STORE)
        pd.DataFrame({"symbol": ["VED"], "ex_date": [dates[2]],
                      "subject": ["Demerger"], "series": ["EQ"],
                      "factor": [np.nan]}).to_parquet(config.CORP_ACTIONS_STORE)
        return dates

    def test_manual_factor_adjusts_prices_and_clears_review(self, tmp_path,
                                                            monkeypatch):
        dates = self._stores(tmp_path, monkeypatch)
        assert len(bhavcopy.needs_review(bhavcopy.load_corporate_actions())) == 1
        bhavcopy.set_manual_factor("VED", dates[2], 0.35, "test")
        acts = bhavcopy.load_corporate_actions()
        assert bhavcopy.needs_review(acts).empty
        assert (acts["factor_source"] == "manual").sum() == 1
        out = data_ingest.bhavcopy_adjusted()
        assert out["close"].round(4).tolist() == [35, 35, 35, 35]
        assert out["volume"].tolist() == [10.0] * 4

    def test_manual_overrides_implied_once(self, tmp_path, monkeypatch):
        dates = self._stores(tmp_path, monkeypatch)
        bhavcopy.save_implied_factors(pd.DataFrame({
            "symbol": ["VED"], "ex_date": [dates[2]], "subject": ["Demerger"],
            "implied_factor": [0.5], "nse_ret": [-65.0], "yahoo_ret": [-30.0],
            "status": ["applied"]}))
        bhavcopy.set_manual_factor("VED", dates[2], 0.35)
        bhavcopy.set_manual_factor("VED", dates[2], 0.351)   # replaces
        acts = bhavcopy.load_corporate_actions()
        on_day = acts[(acts["symbol"] == "VED") & acts["factor"].notna()]
        assert on_day["factor"].tolist() == [0.351]

    def test_remove_and_validation(self, tmp_path, monkeypatch):
        dates = self._stores(tmp_path, monkeypatch)
        with pytest.raises(ValueError):
            bhavcopy.set_manual_factor("VED", dates[2], 0)
        bhavcopy.set_manual_factor("VED", dates[2], 0.35)
        assert bhavcopy.remove_manual_factor("VED", dates[2])
        assert not bhavcopy.remove_manual_factor("VED", dates[2])
        assert bhavcopy.load_manual_factors().empty


def test_demerger_over_a_suspension_uses_first_open_after():
    dates = pd.to_datetime(["2026-09-03", "2026-09-04", "2026-09-11"])
    n = pd.DataFrame({"symbol": "HEG", "date": dates,
                      "open": [710.0, 709.0, 238.1],
                      "close": [707.45, 728.25, 237.2]})
    acts = pd.DataFrame({"symbol": ["HEG"],
                         "ex_date": [pd.Timestamp("2026-09-07")],
                         "subject": ["Demerger"], "factor": [np.nan]})
    imp = bhavcopy.implied_factors(acts, n, n.iloc[:0])
    assert imp["status"].iloc[0] == "applied"
    assert imp["implied_factor"].iloc[0] == pytest.approx(238.1 / 728.25,
                                                          abs=1e-5)
    assert "after ex-date" in imp["method"].iloc[0]


def test_demerger_after_suspension_is_labelled():
    dates = pd.to_datetime(["2026-09-03", "2026-09-04", "2026-09-11",
                            "2026-09-14"])
    y = pd.DataFrame({"symbol": "HEG", "date": dates,
                      "close": [707.0, 728.0, 237.0, 240.0]})   # unadjusted
    n = y.assign(close=[231.0, 238.0, 237.0, 240.0])             # adjusted
    acts = pd.DataFrame({"symbol": ["HEG"],
                         "ex_date": [pd.Timestamp("2026-09-07")],
                         "subject": ["Demerger"], "factor": [0.327]})
    _, bad = verify.compare_sources(y, n, actions=acts)
    assert bad["explained"].tolist() == ["demerger/rights"]


class TestBenchmark:
    def _store(self):
        from screener import index_history
        dates = pd.bdate_range("2026-01-01", periods=3)
        pd.DataFrame({"index": "NIFTY 500", "date": dates, "open": 1.0,
                      "high": 1.0, "low": 1.0, "close": [100.0, 101.0, 102.0],
                      "pe": 24.0, "pb": 4.0, "div_yield": 1.26}
                     ).to_parquet(config.INDEX_CLOSES_STORE)
        return index_history

    def test_total_return_with_yahoo_prices(self, monkeypatch):
        self._store()
        monkeypatch.setattr(config, "PRIMARY_SOURCE", "yfinance")
        b = data_ingest.load_benchmark()
        assert b.round(4).tolist() == [100.0, 101.0051, 102.0102]
        assert "dividends" in data_ingest.benchmark_label()

    def test_price_index_with_nse_prices(self, monkeypatch):
        self._store()
        monkeypatch.setattr(config, "PRIMARY_SOURCE", "bhavcopy")
        assert data_ingest.load_benchmark().tolist() == [100.0, 101.0, 102.0]
        assert "price index" in data_ingest.benchmark_label()

    def test_falls_back_without_index_store(self):
        assert data_ingest.benchmark_label() == "Nifty 50 (Yahoo)"


def test_future_ex_date_does_not_adjust_prices():
    import datetime as _dt
    future = pd.Timestamp(_dt.date.today() + _dt.timedelta(days=10))
    acts = pd.DataFrame({"symbol": ["A"], "ex_date": [future],
                         "subject": ["Bonus 1:1"], "factor": [0.5]})
    assert bhavcopy.build_adjustment_factors(acts).empty


def test_backfill_refetches_days_saved_in_the_old_format(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
    monkeypatch.setattr(bhavcopy.time, "sleep", lambda s: None)
    d1, d2 = dt.date(2026, 12, 10), dt.date(2026, 12, 11)
    old = _day_frame(d1).assign(series=None)        # pre-Phase-1 row
    new = _day_frame(d2)
    pd.concat([old, new]).to_parquet(config.BHAVCOPY_STORE)
    asked = []

    def fake(d, legacy_fallback=True):
        asked.append(d)
        return pd.concat([_day_frame(d), _day_frame(d, symbol="REIT")
                          .assign(series="RR")])
    monkeypatch.setattr(bhavcopy, "fetch_day", fake)
    bhavcopy.backfill_bhavcopy(d1, d2, progress=lambda m: None)
    assert asked == [d1]
    st = pd.read_parquet(config.BHAVCOPY_STORE)
    assert set(st[st["date"] == pd.Timestamp(d1)]["symbol"]) == {"AAA", "REIT"}


def test_index_dates_in_every_nse_format():
    from screener import index_history as ih
    head = "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,P/E,P/B,Div Yield\n"
    for raw in ("06-04-2023", "06-Apr-2023", "2023-04-06", "06/04/2023"):
        df = ih.parse_day(head + f"Nifty 500,{raw},1,1,1,14800,20,3,1.4")
        assert df["date"].iloc[0] == pd.Timestamp("2023-04-06"), raw


def test_index_file_with_month_first_date_is_kept():
    from screener import index_history as ih
    df = ih.parse_day("Index Name,Index Date,Closing Index Value,Div Yield\n"
                      "Nifty 500,04-06-2023,14800,1.4")       # = 6 Apr
    got = ih._for_day(df, dt.date(2023, 4, 6))
    assert got["date"].iloc[0] == pd.Timestamp("2023-04-06")
    assert ih._for_day(df, dt.date(2023, 4, 7)) is None


def test_date_continuity_ignores_weekend_sessions_for_yahoo_store():
    days = pd.bdate_range("2026-11-02", "2026-11-13")
    bench = pd.Series(1.0, index=days.append(pd.DatetimeIndex(["2026-11-08"]))
                      .sort_values())                      # Muhurat Sunday
    prices = pd.DataFrame([(s, d) for s in ("A", "B") for d in days],
                          columns=["symbol", "date"]).assign(close=1.0)
    assert verify.check_date_continuity(prices, bench)[1] == verify.PASS


def test_source_agreement_check(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
    monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
    dates = pd.bdate_range("2026-01-01", periods=30)
    close = np.linspace(100, 110, 30)
    bhav = pd.DataFrame({"symbol": "A", "series": "EQ", "date": dates,
                         "open": close, "high": close, "low": close,
                         "close": close, "volume": 1.0, "delivery_pct": 50.0})
    bhav.to_parquet(config.BHAVCOPY_STORE)
    yahoo = bhav[["symbol", "date", "open", "high", "low", "close", "volume"]]
    name, status, detail = verify.check_source_agreement(yahoo, bhav)
    assert status == verify.PASS and "0 unexplained" in detail
