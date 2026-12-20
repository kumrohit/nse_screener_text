"""NSE Full / ETF universes update from the bhavcopy store, not Yahoo."""
from __future__ import annotations

import pandas as pd

from screener import config, data_ingest


def _bars(sym, dates, px=100.0):
    d = pd.to_datetime(dates)
    return pd.DataFrame({"symbol": sym, "date": d, "open": px, "high": px + 1,
                         "low": px - 1, "close": px, "volume": 1000})


def test_extend_from_bhavcopy(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "PRIMARY_SOURCE", "bhavcopy")
    store = config.price_store("nse_etf")
    store.parent.mkdir(parents=True, exist_ok=True)
    pd.concat([_bars("AAA", ["2026-12-15", "2026-12-16"]),
               _bars("BBB", ["2026-12-15", "2026-12-16"]),
               _bars("GONE", ["2026-12-15"])]).to_parquet(store, index=False)
    bhav = pd.concat([
        _bars("AAA", ["2026-12-16", "2026-12-17", "2026-12-18"], 101.0),   # 16th already stored
        _bars("BBB", ["2026-12-17"], 50.0),                                # didn't trade on the 18th
        _bars("NEW", ["2026-12-17", "2026-12-18"], 10.0),                  # new listing
        _bars("OTHER", ["2026-12-18"]),                                    # not a member
    ])
    bhav["series"] = "EQ"
    uni = pd.DataFrame({"symbol": ["AAA", "BBB", "NEW"]})
    assert data_ingest._nse_only("nse_etf", bhav)
    assert not data_ingest._nse_only("nifty500", bhav)
    assert not data_ingest._nse_only("nse_etf", None)

    prices, rep = data_ingest.extend_from_bhavcopy(uni, "nse_etf", bhav)
    stored = pd.read_parquet(store)
    assert len(stored) == len(prices)
    got = prices.groupby("symbol")["date"].max().dt.strftime("%Y-%m-%d").to_dict()
    assert got == {"AAA": "2026-12-18", "BBB": "2026-12-17", "NEW": "2026-12-18", "GONE": "2026-12-15"}
    # the stored 16th bar is kept, not replaced by NSE's
    assert prices[(prices.symbol == "AAA") & (prices.date == "2026-12-16")]["close"].item() == 100.0
    assert rep["rows_added"] == 5 and rep["new_symbols"] == 1
    assert rep["as_of"] == "2026-12-18" and rep["behind"] == ["BBB"]
    msg = data_ingest.describe_update(rep)
    assert "from NSE's daily files (5 new bars, 1 new listings)" in msg and "BBB" in msg

    # idempotent: nothing new the second time, store untouched
    mtime = store.stat().st_mtime_ns
    _, rep2 = data_ingest.extend_from_bhavcopy(uni, "nse_etf", bhav)
    assert rep2["rows_added"] == 0 and store.stat().st_mtime_ns == mtime


def test_yahoo_primary_keeps_yahoo(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "PRIMARY_SOURCE", "yfinance")
    store = config.price_store("nse_full")
    store.parent.mkdir(parents=True, exist_ok=True)
    _bars("AAA", ["2026-12-15"]).to_parquet(store, index=False)
    assert not data_ingest._nse_only("nse_full", _bars("AAA", ["2026-12-16"]))
