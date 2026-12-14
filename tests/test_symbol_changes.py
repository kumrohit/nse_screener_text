"""NSE symbol renames (Phase 1, 2026-12-13)."""
from __future__ import annotations

import pandas as pd
import pytest

from screener import config, data_ingest, symbol_changes

CSV = """NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE
 Tata Motors Limited,TELCO,TATAMOTORS,26-DEC-2003
 Tata Motors Passenger Vehicles Limited,TATAMOTORS,TMPV,24-OCT-2025
 Eternal Limited,ZOMATO,ETERNAL,09-APR-2025
 Old Co,OLDCO,NEWCO,01-JUN-2024
"""


@pytest.fixture
def changes():
    return symbol_changes.parse(CSV)


def _bars(rows):
    return pd.DataFrame(rows, columns=["symbol", "date", "close"]).assign(
        date=lambda d: pd.to_datetime(d["date"]))


def test_parse(changes):
    assert len(changes) == 4
    assert changes.iloc[-1]["new"] == "TMPV"


def test_renames_before_effective_date_only(changes):
    bars = _bars([("TATAMOTORS", "2025-10-23", 400.0),
                  ("TMPV", "2025-10-24", 401.0),
                  ("ZOMATO", "2025-04-08", 200.0),
                  ("ETERNAL", "2025-04-09", 201.0)])
    out = symbol_changes.to_current(bars, changes)
    assert sorted(out["symbol"]) == ["ETERNAL", "ETERNAL", "TMPV", "TMPV"]


def test_chain_resolves(changes):
    out = symbol_changes.to_current(_bars([("TELCO", "2003-01-02", 50.0)]),
                                    changes)
    assert out["symbol"].tolist() == ["TMPV"]


def test_reused_old_symbol_left_alone(changes):
    # NSE later gives OLDCO to a different company: not renamed
    out = symbol_changes.to_current(_bars([("OLDCO", "2024-05-31", 10.0),
                                           ("OLDCO", "2025-01-02", 99.0)]),
                                    changes)
    assert out["symbol"].tolist() == ["NEWCO", "OLDCO"]


def test_collision_keeps_row_filed_under_new_symbol(changes):
    out = symbol_changes.to_current(_bars([("TATAMOTORS", "2025-10-20", 1.0),
                                           ("TMPV", "2025-10-20", 2.0)]),
                                    changes)
    assert out["close"].tolist() == [2.0]


def test_history(changes):
    assert symbol_changes.history("TMPV", changes)[0][0] == "TATAMOTORS"
    assert [o for o, _ in symbol_changes.history("TMPV", changes)] == [
        "TATAMOTORS", "TELCO"]


def test_bhavcopy_adjusted_follows_renames(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BHAVCOPY_STORE", tmp_path / "b.parquet")
    monkeypatch.setattr(config, "CORP_ACTIONS_STORE", tmp_path / "ca.parquet")
    config.SYMBOL_CHANGES_FILE.write_text(CSV)
    dates = pd.to_datetime(["2025-10-22", "2025-10-23", "2025-10-24"])
    pd.DataFrame({"symbol": ["TATAMOTORS", "TATAMOTORS", "TMPV"],
                  "series": "EQ", "date": dates, "open": 1.0, "high": 1.0,
                  "low": 1.0, "close": [1.0, 2.0, 3.0], "volume": 1.0,
                  "delivery_pct": 50.0}).to_parquet(config.BHAVCOPY_STORE)
    out = data_ingest.bhavcopy_adjusted({"TMPV"})
    assert out["close"].tolist() == [1.0, 2.0, 3.0]


def test_works_with_pandas_copy_on_write(changes):
    """pandas 3 turns copy-on-write on: Series.to_numpy() views are
    read-only (2026-12-14 crash in `update` on the user's Mac)."""
    legacy = int(pd.__version__.split(".")[0]) < 3   # pandas 3: always on
    if legacy:
        old = pd.options.mode.copy_on_write
        pd.options.mode.copy_on_write = True
    try:
        out = symbol_changes.to_current(
            _bars([("TATAMOTORS", "2025-10-20", 1.0),
                   ("TMPV", "2025-10-27", 2.0)]), changes)
    finally:
        if legacy:
            pd.options.mode.copy_on_write = old
    assert out["symbol"].tolist() == ["TMPV", "TMPV"]
