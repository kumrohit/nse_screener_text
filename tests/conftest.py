"""Shared pytest fixtures.

The web/evidence tests assert against the synthetic 8-stock demo
universe (PULLBK, STEADY, BRKDWN, ...), which `webapp._load_state()`
only builds when `config.PRICE_STORE` doesn't exist. That's true in CI,
but not on a dev machine that has already run `backfill` — there,
`_load_state()` would load the real 500-symbol store instead, and
every demo-mode assertion fails. Force demo mode for the whole session
so the suite is hermetic regardless of local disk state.
"""
from __future__ import annotations

from unittest import mock

import pytest

from screener import config, webapp


@pytest.fixture(autouse=True, scope="session")
def _force_demo_mode():
    with mock.patch.object(config, "PRICE_STORE",
                           config.DATA_DIR / "__no_such_price_store__.parquet"):
        webapp._state.clear()
        yield
    webapp._state.clear()


@pytest.fixture(autouse=True)
def _allow_testclient_host(monkeypatch):
    """TestClient sends Host: testserver; the local-only check would
    refuse it (tests/test_security.py checks the refusal itself)."""
    monkeypatch.setattr(config, "ALLOWED_HOSTS", [*config.ALLOWED_HOSTS, "testserver"])


@pytest.fixture(autouse=True)
def _isolate_webapp_log_files(tmp_path, monkeypatch):
    """webapp's log/store constants (LOG_FILE, BACKTEST_LOG_FILE, ...) are
    bound once at import time from the real config.DATA_DIR, so patching
    config.DATA_DIR in an individual test does NOT redirect them — every
    /api/screen, /api/backtest etc. call in a test run was silently
    appending demo-data entries to the real data/ store. Point every one
    at this test's own tmp_path by default; tests that need a specific
    path can still monkeypatch over this within the test as before."""
    for name in ("LOG_FILE", "ROTATED_LOG_FILE", "ALLOCATION_LOG_FILE",
                "BACKTEST_LOG_FILE", "WATCHLIST_FILE", "USER_PRESETS_FILE"):
        monkeypatch.setattr(webapp, name, tmp_path / name.lower(),
                            raising=False)
    # the bhavcopy backfill's skip-list of non-session days (written by
    # every backfill run) must never land in the real data/ folder
    monkeypatch.setattr(config, "BHAVCOPY_NO_SESSION",
                        tmp_path / "bhavcopy_no_session.json")
    monkeypatch.setattr(config, "IMPLIED_FACTORS_STORE",
                        tmp_path / "implied_factors.parquet")
    monkeypatch.setattr(config, "MANUAL_FACTORS_FILE",
                        tmp_path / "manual_factors.json")
    monkeypatch.setattr(config, "SYMBOL_CHANGES_FILE",
                        tmp_path / "symbolchange.csv")
    monkeypatch.setattr(config, "INDEX_CLOSES_STORE",
                        tmp_path / "index_closes.parquet")
    # never fetch index press releases from a test
    from screener import membership as _membership
    monkeypatch.setattr(_membership, "refresh", lambda *a, **k: None)
    from screener import events as _events
    monkeypatch.setattr(_events, "refresh", lambda *a, **k: {})
    # never download NSE's rename list from a test
    from screener import symbol_changes
    monkeypatch.setattr(symbol_changes, "fetch",
                        lambda force=False: symbol_changes.load())


# ---------------------------------------------------------------- dates
def last_bday(ts=None):
    """Roll a date back to the most recent business day.

    Third occurrence of the same trap (demo.py v0.3, test_cohorts.py
    v0.14, test_cohort_perf.py v0.15): pd.bdate_range(end=<weekend>,
    periods=n) yields n-1 dates, so any fixture anchored to
    Timestamp.today() turns the suite red on Saturdays and Sundays.
    Every today-anchored fixture must go through this helper.
    """
    import pandas as pd
    ts = pd.Timestamp.today().normalize() if ts is None else ts
    if ts.day_of_week >= 5:
        ts -= pd.offsets.BDay(1)
    return ts
