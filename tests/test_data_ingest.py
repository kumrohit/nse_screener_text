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

from screener import config, data_ingest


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
