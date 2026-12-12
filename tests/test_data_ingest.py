"""Tests for screener.data_ingest — the update pipeline that keeps the
price stores current.

`incremental_update()` had zero test coverage before this file. That's
how a hardcoded "last 10 calendar days" fetch window survived: after
any lapse longer than 10 days (a stalled cron, a machine left off for a
few weeks), it silently left everything between the store's old last
date and the new fetch's start date unfetched forever — a permanent
internal gap that none of `verify`'s checks catch, since they only look
at the store's edges (freshness, total depth), not date continuity.
"""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from screener import config, data_ingest, panel_store


@pytest.fixture(autouse=True)
def _isolate_history_meta(tmp_path, monkeypatch):
    """history_meta.json would otherwise land in the real data/ dir."""
    monkeypatch.setattr(data_ingest, "_history_meta_path",
                        lambda universe_id: tmp_path / "history_meta.json")


def _write_store(path, dates, symbol="AAA"):
    df = pd.DataFrame({
        "date": pd.to_datetime(list(dates)),
        "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 100,
        "symbol": symbol,
    })
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return df


def _fake_universe():
    return pd.DataFrame({"symbol": ["AAA"], "yf_ticker": ["AAA.NS"]})


class TestIncrementalUpdateWindow:
    def test_long_lapse_fetches_from_last_stored_date(self, tmp_path,
                                                       monkeypatch):
        """After a 40-day lapse, the fetch window must start at (or
        before) the store's actual last date, not today-10 days."""
        store = tmp_path / "prices.parquet"
        old_last_date = dt.date.today() - dt.timedelta(days=40)
        _write_store(store, [old_last_date])
        monkeypatch.setattr(config, "price_store", lambda universe_id=None: store)

        captured_starts = []

        def fake_download_chunk(tickers, start):
            captured_starts.append(start)
            return pd.DataFrame()

        monkeypatch.setattr(data_ingest, "_download_chunk", fake_download_chunk)

        data_ingest.incremental_update(_fake_universe(), universe_id="nifty500")

        requested_start = dt.date.fromisoformat(captured_starts[0])
        assert requested_start <= old_last_date, (
            f"fetch started at {requested_start}, after the store's last "
            f"date {old_last_date} — this reopens the silent-gap bug"
        )

    def test_recent_store_keeps_ten_day_correction_floor(self, tmp_path,
                                                          monkeypatch):
        """Normal daily-cadence case (last stored date within 10 days):
        the trailing-10-day re-fetch for late corrections is unchanged."""
        store = tmp_path / "prices.parquet"
        recent_date = dt.date.today() - dt.timedelta(days=2)
        _write_store(store, [recent_date])
        monkeypatch.setattr(config, "price_store", lambda universe_id=None: store)
        # AAA is a recent listing whose full history is already confirmed,
        # so it is NOT re-fetched as a short-history symbol
        data_ingest._save_history_meta("nifty500",
                                       {"AAA": recent_date.isoformat()})

        captured_starts = []
        monkeypatch.setattr(
            data_ingest, "_download_chunk",
            lambda tickers, start: captured_starts.append(start) or pd.DataFrame(),
        )

        data_ingest.incremental_update(_fake_universe(), universe_id="nifty500")

        expected = (dt.date.today() - dt.timedelta(days=10)).isoformat()
        assert captured_starts[0] == expected

    def test_gap_is_actually_closed_end_to_end(self, tmp_path, monkeypatch):
        """A store 15 days stale, updated against a fake remote that only
        returns rows on/after the requested `start` (like the real
        yfinance API), must end up with no internal date gap."""
        store = tmp_path / "prices.parquet"
        old_last_date = dt.date.today() - dt.timedelta(days=15)
        _write_store(store, [old_last_date])
        monkeypatch.setattr(config, "price_store", lambda universe_id=None: store)

        remote_dates = pd.date_range(
            old_last_date + dt.timedelta(days=1), dt.date.today(), freq="D")

        def fake_download_chunk(tickers, start):
            start_ts = pd.Timestamp(start)
            available = [d for d in remote_dates if d >= start_ts]
            if not available:
                return pd.DataFrame()
            return pd.DataFrame({
                "date": available,
                "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                "volume": 100, "symbol": "AAA",
            })

        monkeypatch.setattr(data_ingest, "_download_chunk", fake_download_chunk)

        result = data_ingest.incremental_update(_fake_universe(),
                                                 universe_id="nifty500")

        all_dates = sorted(result["date"].dt.date.unique())
        gaps = [(d1, d2) for d1, d2 in zip(all_dates, all_dates[1:])
                if (d2 - d1).days > 1]
        assert not gaps, f"internal gap(s) remain after update: {gaps}"


def _bars(symbol, start, end):
    dates = pd.bdate_range(start, end)
    return pd.DataFrame({"date": dates, "open": 10.0, "high": 11.0,
                         "low": 9.0, "close": 10.0, "volume": 1000,
                         "symbol": symbol})


class TestUniverseSync:
    """2026-12 regression: after the Nifty 500 rebalance, 28 new members
    got only the last 8 bars (fetch started at the store's last date) and
    were silently dropped by build_panels' 60-bar minimum, while 29
    former members kept being screened on frozen 2026-12-04 bars."""

    def _universe(self, *symbols):
        return pd.DataFrame({"symbol": list(symbols),
                             "yf_ticker": [f"{s}.NS" for s in symbols]})

    def test_new_member_gets_full_history(self):
        window_open = data_ingest._history_start()
        prices = _bars("OLD", window_open, dt.date.today())
        needs, starts = data_ingest.plan_update(
            prices, self._universe("OLD", "NEW"))
        assert needs == ["NEW.NS"]
        assert sum(len(v) for v in starts.values()) == 1

    def test_short_history_member_is_refetched(self):
        window_open = data_ingest._history_start()
        prices = pd.concat([
            _bars("OLD", window_open, dt.date.today()),
            _bars("KSB", dt.date.today() - dt.timedelta(days=12),
                  dt.date.today())])
        needs, _ = data_ingest.plan_update(prices, self._universe("OLD", "KSB"))
        assert needs == ["KSB.NS"]

    def test_confirmed_recent_listing_is_not_refetched(self):
        listed = dt.date.today() - dt.timedelta(days=200)
        prices = _bars("IPO", listed, dt.date.today())
        needs, starts = data_ingest.plan_update(
            prices, self._universe("IPO"),
            history_meta={"IPO": listed.isoformat()})
        assert needs == []
        assert list(starts.values()) == [["IPO.NS"]]

    def test_each_symbol_starts_from_its_own_last_bar(self):
        window_open = data_ingest._history_start()
        lapsed = dt.date.today() - dt.timedelta(days=40)
        prices = pd.concat([_bars("FRESH", window_open, dt.date.today()),
                            _bars("LAPSED", window_open, lapsed)])
        _, starts = data_ingest.plan_update(
            prices, self._universe("FRESH", "LAPSED"))
        by_ticker = {t: s for s, ts in starts.items() for t in ts}
        assert dt.date.fromisoformat(by_ticker["LAPSED.NS"]) <= lapsed
        assert by_ticker["FRESH.NS"] == (
            dt.date.today() - dt.timedelta(days=10)).isoformat()

    def test_update_end_to_end_fills_new_member(self, tmp_path, monkeypatch):
        store = tmp_path / "prices.parquet"
        window_open = data_ingest._history_start()
        prices = pd.concat([_bars("OLD", window_open, dt.date.today()),
                            _bars("NEW", dt.date.today() - dt.timedelta(days=12),
                                  dt.date.today())])
        prices.to_parquet(store, index=False)
        monkeypatch.setattr(config, "price_store",
                            lambda universe_id=None: store)

        def fake_download(tickers, start):
            return pd.concat([_bars(t.removesuffix(".NS"), start,
                                    dt.date.today()) for t in tickers])
        monkeypatch.setattr(data_ingest, "_download_chunk", fake_download)

        out = data_ingest.incremental_update(self._universe("OLD", "NEW"),
                                             universe_id="nifty500")
        assert (out["symbol"] == "NEW").sum() > 1000
        meta = data_ingest._load_history_meta("nifty500")
        assert meta["NEW"] == str(pd.bdate_range(window_open, dt.date.today())[0].date())
        # second run: history confirmed, NEW is no longer re-fetched
        needs, _ = data_ingest.plan_update(out, self._universe("OLD", "NEW"),
                                           history_meta=meta)
        assert needs == []

    def test_former_members_are_not_screened(self):
        panels = {"STAY": pd.DataFrame(), "LEFT": pd.DataFrame()}
        uni = pd.DataFrame({"symbol": ["STAY", "JOINED"]})
        assert set(panel_store.current_members(panels, uni)) == {"STAY"}
        assert panel_store.current_members(panels, None) is panels
