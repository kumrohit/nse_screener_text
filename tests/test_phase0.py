"""Phase 0 regressions (revamp plan, 2026-12-12 review).

Each test pins one defect the review found in the live store or code:
a stale store taking the web UI down, CLI historical screens reporting
today's numbers, split/bonus jumps the 40% check missed, refetch losing
a symbol on a failed download, volume ratios diluted by today's own
volume, specs with unknown keys or look-ahead windows passing
validation, and allocation silently under-filling positions.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from screener import (allocate, config, data_ingest, dsl, evaluator,
                      indicators, panel_store, verify, webapp)
from tests.conftest import last_bday


def _ohlcv(symbol, end, n=320, start_price=100.0, seed=0):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(end=end, periods=n)
    close = start_price * np.cumprod(1 + rng.normal(0.0008, 0.015, n))
    return pd.DataFrame({
        "symbol": symbol, "date": dates,
        "open": close * (1 - rng.uniform(0, 0.005, n)),
        "high": close * (1 + rng.uniform(0.002, 0.02, n)),
        "low": close * (1 - rng.uniform(0.002, 0.02, n)),
        "close": close,
        "volume": rng.integers(200_000, 400_000, n).astype(float),
    })


# ---------------------------------------------------------------- fix 2
class TestStaleStoreDoesNotBreakUI:
    """A store older than MAX_STALENESS_DAYS used to 500 every endpoint
    that loads state — /api/status, /api/health, /api/cohorts."""

    @pytest.fixture
    def stale_live_state(self, tmp_path, monkeypatch):
        end = last_bday() - pd.Timedelta(days=20)
        prices = pd.concat([_ohlcv("AAA", end, seed=1),
                            _ohlcv("BBB", end, seed=2)], ignore_index=True)
        store = tmp_path / "prices.parquet"
        prices.to_parquet(store, index=False)
        uni = pd.DataFrame({"symbol": ["AAA", "BBB"], "name": ["A", "B"],
                            "industry": ["Power", "Power"],
                            "yf_ticker": ["AAA.NS", "BBB.NS"]})
        from screener import universe as uni_mod
        monkeypatch.setattr(config, "PRICE_STORE", store)
        monkeypatch.setattr(uni_mod, "fetch_universe", lambda **kw: uni)
        monkeypatch.setattr(panel_store, "load_or_build",
                            lambda uid, prices=None:
                            indicators.build_panels(
                                prices if prices is not None
                                else pd.read_parquet(store)))
        monkeypatch.setattr(data_ingest, "load_benchmark", lambda uid=None: None)
        monkeypatch.setattr(config, "cohorts_file",
                            lambda uid=None: tmp_path / "cohorts.jsonl")
        webapp._state.clear()
        yield
        webapp._state.clear()

    def test_endpoints_report_stale_instead_of_500(self, stale_live_state):
        client = TestClient(webapp.app, raise_server_exceptions=False)
        status = client.get("/api/status")
        assert status.status_code == 200
        body = status.json()
        assert body["stale"] is True and body["age_days"] >= 20
        assert client.get("/api/health").json()["stale"] is True
        assert client.get("/api/cohorts").status_code == 200

    def test_cli_path_still_fails_loud(self):
        old = pd.Timestamp.today().normalize() - pd.Timedelta(days=30)
        with pytest.raises(RuntimeError, match="stale"):
            data_ingest._assert_fresh_date(old)


# ---------------------------------------------------------------- fix 3
class TestRunScreenIsPointInTime:
    def test_metrics_and_liquidity_use_the_as_of_row(self):
        end = last_bday()
        p = indicators.build_panels(_ohlcv("AAA", end, seed=3))["AAA"]
        as_of = p.index[-120]
        spec = {"logic": "AND", "as_of": str(as_of.date()),
                "conditions": [{"type": "range", "field": "close", "min": 0}]}
        out = evaluator.run_screen({"AAA": p}, spec)
        assert out.loc[0, "close"] == round(p.loc[as_of, "close"], 2)
        assert out.loc[0, "rsi"] == round(p.loc[as_of, "rsi"], 1)

    def test_liquidity_gate_judged_on_as_of_window(self):
        end = last_bday()
        df = _ohlcv("AAA", end, seed=4)
        df.loc[df.index[-30:], "volume"] = 1.0   # illiquid only recently
        p = indicators.build_panels(df)["AAA"]
        spec = {"logic": "AND", "as_of": str(p.index[-120].date()),
                "conditions": [{"type": "range", "field": "close", "min": 0}]}
        assert len(evaluator.run_screen({"AAA": p}, spec,
                                        min_turnover_cr=0.5)) == 1


# ---------------------------------------------------------------- fix 4
def _with_break(ratio, n=60, at=40, seed=5, symbol="AAA"):
    """Prices whose bars from `at` on are divided by `ratio`."""
    df = _ohlcv(symbol, last_bday(), n=n, seed=seed).reset_index(drop=True)
    for col in ("open", "high", "low", "close"):
        df.loc[at:, col] = df.loc[at:, col] / ratio
    df.loc[at, "close"] = df.loc[at - 1, "close"] / ratio
    return df


class TestSplitBonusDetection:
    @pytest.mark.parametrize("ratio,label", [(1.25, "5:4"), (1.5, "3:2"),
                                             (2.0, "2:1"), (5.0, "5:1")])
    def test_split_like_ratio_is_labelled(self, ratio, label):
        j = verify.list_jumps(_with_break(ratio), show_all=True)
        assert len(j) == 1 and j.iloc[0]["ratio_hint"] == label

    def test_circuit_sized_drop_without_record_is_ignored(self):
        """A 5:4 ratio is also a 20% lower circuit: no record, no action."""
        no_split = {"AAA": pd.Series(dtype=float)}
        j = verify.list_jumps(_with_break(1.25), splits=no_split, show_all=True)
        assert j.iloc[0]["action"] == verify.IGNORE
        assert verify.list_jumps(_with_break(1.25), splits=no_split).empty

    def test_split_on_record_at_ex_date_is_repaired(self):
        df = _with_break(2.0)
        on_record = {"AAA": pd.Series([2.0], index=[df.loc[40, "date"]])}
        j = verify.list_jumps(df, splits=on_record)
        assert j.iloc[0]["action"] == verify.REPAIR
        assert j.iloc[0]["repair"] == (
            f"repair rescale AAA --before {df.loc[40, 'date'].date()} --ratio 2")

    def test_split_on_record_months_later_is_a_seam(self):
        """GPIL: Yahoo's break is 1 Jan 2024, the split went ex 4 Oct 2024."""
        df = _with_break(5.0)
        later = df.loc[40, "date"] + pd.Timedelta(days=200)
        j = verify.list_jumps(df, splits={"AAA": pd.Series([5.0], index=[later])})
        assert j.iloc[0]["action"] == verify.REPAIR
        assert "later (seam)" in j.iloc[0]["evidence"]

    def test_nse_disagreeing_makes_it_yahoos_break(self):
        """TECHM: Yahoo halved on 26 Nov, NSE's own close barely moved."""
        df = _with_break(2.0)
        bhav = df[["symbol", "date", "close"]].copy()
        bhav.loc[40:, "close"] = bhav.loc[40:, "close"] * 2   # raw = unbroken
        j = verify.list_jumps(df, bhav=bhav)
        assert j.iloc[0]["action"] == verify.REPAIR
        assert j.iloc[0]["repair"].endswith("--ratio 2")

    def test_bad_bar_that_snaps_back_is_dropped(self):
        df = _ohlcv("AAA", last_bday(), n=60, seed=5).reset_index(drop=True)
        df.loc[30, "close"] = df.loc[29, "close"] * 2
        j = verify.list_jumps(df)
        assert set(j["action"]) == {verify.DROP}
        assert j.iloc[0]["repair"] == (
            f"repair drop AAA --dates {df.loc[30, 'date'].date()}")

    def test_ordinary_reversal_is_not_a_bad_bar(self):
        df = _ohlcv("AAA", last_bday(), n=60, seed=5).reset_index(drop=True)
        df.loc[30, "close"] = df.loc[29, "close"] * 1.17
        assert verify.list_jumps(df).empty

    def test_market_wide_day_is_ignored(self):
        frames = [_with_break(1.25, seed=i, symbol=f"S{i}") for i in range(6)]
        j = verify.list_jumps(pd.concat(frames), show_all=True)
        assert (j["action"] == verify.IGNORE).all()
        assert j["evidence"].str.startswith("market event").all()

    def test_ordinary_moves_are_not_flagged(self):
        df = _ohlcv("AAA", last_bday(), n=250, seed=6)
        assert verify.list_jumps(df).empty


class TestRepairs:
    def test_rescale_divides_only_bars_before(self):
        from screener import repairs
        df = _with_break(4.0)
        before = str(df.loc[40, "date"].date())
        fixed = repairs.apply(df, [{"id": "x", "kind": "rescale",
                                    "symbol": "AAA", "before": before,
                                    "ratio": 4.0}])
        assert fixed.loc[39, "close"] == pytest.approx(df.loc[39, "close"] / 4)
        assert fixed.loc[39, "volume"] == pytest.approx(df.loc[39, "volume"] * 4)
        assert fixed.loc[40, "close"] == df.loc[40, "close"]
        assert verify.list_jumps(fixed).empty
        assert df.loc[39, "close"] != fixed.loc[39, "close"]  # input untouched

    def test_drop_removes_the_dates(self):
        from screener import repairs
        df = _ohlcv("AAA", last_bday(), n=20)
        day = str(df["date"].iloc[5].date())
        out = repairs.apply(df, [{"id": "y", "kind": "drop", "symbol": "AAA",
                                  "dates": [day]}])
        assert len(out) == 19

    def test_add_list_remove_round_trip(self, tmp_path, monkeypatch):
        from screener import repairs
        monkeypatch.setattr(repairs, "repairs_file",
                            lambda uid=None: tmp_path / "price_repairs.json")
        rec = repairs.add_rescale("GPIL", "2024-01-01", 5, "seam")
        with pytest.raises(ValueError):
            repairs.add_rescale("GPIL", "2024-01-01", 5)
        assert [r["id"] for r in repairs.load()] == [rec["id"]]
        assert repairs.remove(rec["id"]) and repairs.load() == []


class TestSafeRefetch:
    def test_failed_download_keeps_existing_rows(self, tmp_path, monkeypatch):
        store = tmp_path / "prices.parquet"
        prices = pd.concat([_ohlcv("AAA", last_bday(), n=50),
                            _ohlcv("BBB", last_bday(), n=50)])
        prices.to_parquet(store, index=False)
        monkeypatch.setattr(config, "price_store", lambda uid=None: store)
        monkeypatch.setattr(data_ingest, "_download_chunk",
                            lambda tickers, start: pd.DataFrame())
        row = pd.DataFrame({"symbol": ["AAA"], "yf_ticker": ["AAA.NS"]})
        with pytest.raises(RuntimeError, match="no data returned"):
            data_ingest.refetch_symbols(row, universe_id="nifty500")
        assert (pd.read_parquet(store)["symbol"] == "AAA").sum() == 50

    def test_successful_refetch_replaces_only_that_symbol(self, tmp_path,
                                                          monkeypatch):
        store = tmp_path / "prices.parquet"
        prices = pd.concat([_ohlcv("AAA", last_bday(), n=50),
                            _ohlcv("BBB", last_bday(), n=50)])
        prices.to_parquet(store, index=False)
        monkeypatch.setattr(config, "price_store", lambda uid=None: store)
        monkeypatch.setattr(data_ingest, "_download_chunk",
                            lambda tickers, start: _ohlcv("AAA", last_bday(),
                                                          n=80, seed=9))
        row = pd.DataFrame({"symbol": ["AAA"], "yf_ticker": ["AAA.NS"]})
        data_ingest.refetch_symbols(row, universe_id="nifty500")
        out = pd.read_parquet(store)
        assert (out["symbol"] == "AAA").sum() == 80
        assert (out["symbol"] == "BBB").sum() == 50


# ---------------------------------------------------------------- small fixes
class TestVolumeRatioUsesPriorAverage:
    def test_one_and_a_half_times_prior_average_reads_1_5(self):
        df = _ohlcv("AAA", last_bday(), n=80, seed=7)
        df["volume"] = 100_000.0
        df.loc[df.index[-1], "volume"] = 150_000.0
        p = indicators.build_panels(df)["AAA"]
        assert p["vol_ratio"].iloc[-1] == pytest.approx(1.5)


class TestStrictDSL:
    @pytest.mark.parametrize("cond", [
        {"type": "support_at_ma", "ma": "ema_50", "tolerence_pct": 5},
        {"type": "change", "field": "close", "window": -5, "op": ">",
         "value_pct": 10},
        {"type": "cross", "fast": "ema_20", "slow": "ema_50",
         "direction": "above", "lookback": 0},
        {"type": "compare", "left": "close", "op": ">", "right": True},
        {"type": "volume_spike", "min_ratio": "2"},
        {"type": "rs_percentile", "op": ">=", "value": 140},
        "trend",
    ])
    def test_bad_conditions_rejected(self, cond):
        with pytest.raises(dsl.DSLValidationError):
            dsl.validate({"conditions": [cond]})

    def test_bad_as_of_rejected(self):
        with pytest.raises(dsl.DSLValidationError):
            dsl.validate({"conditions": [{"type": "trend", "direction": "up"}],
                          "as_of": "not-a-date"})

    def test_every_builtin_preset_still_validates(self):
        from screener import presets
        for preset in presets.PRESETS:
            dsl.validate(preset["spec"])


class TestAllocationFillsSlots:
    def _panels(self, n=6):
        return {f"S{i}": indicators.build_panels(
            _ohlcv(f"S{i}", last_bday(), seed=10 + i))[f"S{i}"]
            for i in range(n)}

    def test_excluded_name_does_not_consume_a_slot(self):
        panels = self._panels()
        bad = panels["S0"].copy()
        bad["atr"] = np.nan
        panels["S0"] = bad
        uni = pd.DataFrame({"symbol": list(panels),
                            "industry": ["Power", "IT", "Realty",
                                         "Healthcare", "Textiles", "Chemicals"]})
        r = allocate.allocate(list(panels), panels, uni, capital=1_000_000,
                              method="equal", max_positions=3)
        assert r["summary"]["n_positions"] == 3

    def test_blank_sectors_share_one_capped_bucket(self):
        panels = self._panels()
        uni = pd.DataFrame({"symbol": list(panels), "industry": np.nan})
        r = allocate.allocate(list(panels), panels, uni, capital=1_000_000,
                              method="equal", max_positions=6,
                              sector_cap_pct=30)
        assert r["summary"]["deployed"] <= 300_000 + 1
        assert {p["sector"] for p in r["positions"]} == {"Unclassified"}


# ---------------------------------------------------------------- found while verifying
class TestNaNPriceRowsAreDropped:
    """2026-12-08: yfinance returned volume with NaN OHLC for 191
    symbols; screens on the latest date silently skipped all of them."""

    def test_clean_drops_rows_with_missing_prices(self):
        df = _ohlcv("AAA", last_bday(), n=10)
        df.loc[df.index[-1], ["open", "high", "low", "close"]] = np.nan
        assert len(data_ingest._clean(df)) == 9

    def test_update_removes_bad_rows_already_in_store(self, tmp_path,
                                                      monkeypatch):
        store = tmp_path / "prices.parquet"
        start = data_ingest._history_start()
        df = _ohlcv("AAA", last_bday(), n=len(pd.bdate_range(start, last_bday())))
        df.loc[df.index[-1], ["open", "high", "low", "close"]] = np.nan
        df.to_parquet(store, index=False)
        monkeypatch.setattr(config, "price_store", lambda uid=None: store)
        monkeypatch.setattr(data_ingest, "_history_meta_path",
                            lambda uid: tmp_path / "meta.json")
        monkeypatch.setattr(data_ingest, "_download_chunk",
                            lambda tickers, s: _ohlcv("AAA", last_bday(), n=3,
                                                      seed=4).iloc[:2])
        uni = pd.DataFrame({"symbol": ["AAA"], "yf_ticker": ["AAA.NS"]})
        out = data_ingest.incremental_update(uni, universe_id="nifty500")
        assert not out[["open", "high", "low", "close"]].isna().any().any()


class TestServerPort:
    def test_default_flag_and_env(self, monkeypatch):
        monkeypatch.delenv("SCREENER_PORT", raising=False)
        assert webapp._resolve_port([]) == 8601
        assert webapp._resolve_port(["--port", "8701"]) == 8701
        monkeypatch.setenv("SCREENER_PORT", "9001")
        assert webapp._resolve_port([]) == 9001


class TestLatestDayGapFill:
    """11 Dec 2026: the index had a bar, every stock came back from Yahoo
    with no prices, so the store silently stayed at 10 Dec."""

    def _setup(self):
        end = last_bday()
        prev = end - pd.offsets.BDay(1)
        prices = pd.concat([_ohlcv("AAA", prev, n=30, seed=1),
                            _ohlcv("BBB", prev, n=30, seed=2)],
                           ignore_index=True)
        uni = pd.DataFrame({"symbol": ["AAA", "BBB"],
                            "yf_ticker": ["AAA.NS", "BBB.NS"]})
        return end, prices, uni

    def test_retry_recovers_missing_day(self, monkeypatch):
        end, prices, uni = self._setup()
        monkeypatch.setattr(data_ingest, "_download_chunk",
                            lambda tickers, start, threads=True: pd.concat(
                                [_ohlcv(t[:3], end, n=3, seed=9) for t in tickers]))
        out, rep = data_ingest.fill_latest_gaps(prices, uni, end, None)
        assert rep["missing"] == 2 and rep["retried"] == 2
        assert rep["still_missing"] == []
        assert out["date"].max() == end

    def test_nse_bhavcopy_fills_what_retry_cannot(self, monkeypatch):
        end, prices, uni = self._setup()
        monkeypatch.setattr(data_ingest, "_download_chunk",
                            lambda tickers, start, threads=True: pd.DataFrame())
        bhav = _ohlcv("AAA", end, n=1, seed=4)
        out, rep = data_ingest.fill_latest_gaps(prices, uni, end, bhav)
        assert rep["filled_from_nse"] == 1
        assert rep["still_missing"] == ["BBB"]
        assert ((out["symbol"] == "AAA") & (out["date"] == end)).any()
        msg = data_ingest.describe_update({**rep, "as_of": str(end.date())})
        assert "1 filled from NSE bhavcopy" in msg and "BBB" in msg

    def test_nothing_missing_is_a_no_op(self, monkeypatch):
        end, prices, uni = self._setup()
        def boom(*a, **k):
            raise AssertionError("should not download")
        monkeypatch.setattr(data_ingest, "_download_chunk", boom)
        out, rep = data_ingest.fill_latest_gaps(prices, uni,
                                                prices["date"].max(), None)
        assert rep["missing"] == 0 and out is prices
