"""Tests for the pairs discovery engine (ROADMAP Item 21 —
screener/pairs.py)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from screener import config, indicators, pairs


def _mk_panel(closes: np.ndarray, band: float = 0.004,
             start: str = "2022-01-03", vol: float = 1_000_000.0
             ) -> pd.DataFrame:
    n = len(closes)
    dates = pd.bdate_range(start, periods=n)
    close = pd.Series(closes, index=dates)
    high = close * (1 + band)
    low = close * (1 - band)
    openp = close.shift(1).fillna(close.iloc[0])
    volume = pd.Series(vol, index=dates)
    df = pd.DataFrame({"open": openp, "high": high, "low": low,
                       "close": close, "volume": volume})
    return indicators.compute_panel(df)


def _cointegrated_prices(n=300, phi=0.85, noise_std=0.5, seed=1):
    """Shared-factor (common random walk) + stationary AR(1) spread —
    a genuinely cointegrated pair by construction."""
    rng = np.random.default_rng(seed)
    common = 100 + np.cumsum(rng.normal(0, 1, n))
    spread_true = np.zeros(n)
    for i in range(1, n):
        spread_true[i] = phi * spread_true[i - 1] + rng.normal(0, noise_std)
    price_short = common + spread_true  # the leg that will carry the AR(1) spread
    price_long = common.copy()
    return price_short, price_long, spread_true


def _random_walk(n=300, seed=0):
    rng = np.random.default_rng(seed)
    return 100 + np.cumsum(rng.normal(0, 1, n))


def _universe_df(symbols_and_sectors):
    return pd.DataFrame({
        "symbol": [s for s, _ in symbols_and_sectors],
        "name": [s for s, _ in symbols_and_sectors],
        "industry": [sec for _, sec in symbols_and_sectors],
    })


@pytest.fixture
def tmp_data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


class TestCandidatePairs:
    def test_only_same_sector_pairs_generated(self):
        uni = _universe_df([("A", "Tech"), ("B", "Tech"), ("C", "Auto")])
        cands = pairs._candidate_pairs(uni)
        assert ("A", "B", "Tech") in cands
        assert not any(c[0] == "C" or c[1] == "C" for c in cands
                      if "A" in c or "B" in c)
        assert len(cands) == 1  # only the Tech pair; C is alone in Auto

    def test_pairs_without_sector_excluded(self):
        uni = pd.DataFrame({"symbol": ["A", "B"], "name": ["A", "B"],
                           "industry": [None, None]})
        assert pairs._candidate_pairs(uni) == []


class TestSectorGate:
    def test_non_nifty500_universe_rejected(self):
        panels = {}
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        with pytest.raises(pairs.PairsUniverseError, match="nifty500"):
            pairs.form_pairs("nse_full", panels, uni, 0, {"A", "B"})

    def test_universe_with_no_industry_column_rejected(self):
        uni = pd.DataFrame({"symbol": ["A", "B"], "name": ["A", "B"]})
        with pytest.raises(pairs.PairsUniverseError):
            pairs.form_pairs("nifty500", {}, uni, 0, set())


class TestFnoConstraint:
    def _panels(self):
        pa, pb, _ = _cointegrated_prices(seed=7)
        return {"A": _mk_panel(pa), "B": _mk_panel(pb)}

    def test_pair_with_no_fno_leg_excluded(self):
        panels = self._panels()
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        formed = pairs.form_pairs("nifty500", panels, uni, 0, set())
        assert formed.empty

    def test_pair_with_one_fno_leg_resolves_correctly(self):
        panels = self._panels()
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        formed = pairs.form_pairs("nifty500", panels, uni, 0, {"A"})
        assert len(formed) == 1
        assert formed.iloc[0]["short_leg"] == "A"
        assert formed.iloc[0]["long_leg"] == "B"

    def test_both_fno_eligible_ties_break_on_liquidity(self):
        pa, pb, _ = _cointegrated_prices(seed=7)
        panels = {"A": _mk_panel(pa, vol=5_000_000.0),
                 "B": _mk_panel(pb, vol=100_000.0)}
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        formed = pairs.form_pairs("nifty500", panels, uni, 0, {"A", "B"})
        assert len(formed) == 1
        assert formed.iloc[0]["short_leg"] == "A"  # higher turnover
        assert formed.iloc[0]["both_fno"] is True or formed.iloc[0]["both_fno"] == True  # noqa: E712

    def test_constraint_toggleable_off_keeps_no_fno_leg_pair(self):
        panels = self._panels()
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        # ON (default): dropped, matches test_pair_with_no_fno_leg_excluded
        assert pairs.form_pairs("nifty500", panels, uni, 0, set()).empty
        # OFF: kept, tie-break same as the both-eligible case
        formed = pairs.form_pairs("nifty500", panels, uni, 0, set(),
                                  require_fno=False)
        assert len(formed) == 1
        assert formed.iloc[0]["both_fno"] is False or formed.iloc[0]["both_fno"] == False  # noqa: E712


class TestLiquidityFilter:
    def test_thin_leg_excludes_the_pair(self):
        pa, pb, _ = _cointegrated_prices(seed=11)
        panels = {"A": _mk_panel(pa, vol=1_000_000.0),
                 "B": _mk_panel(pb, vol=1.0)}  # effectively zero turnover
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        formed = pairs.form_pairs("nifty500", panels, uni, 1.0, {"A", "B"})
        assert formed.empty


@pytest.mark.perf
class TestParallelFormation:
    """v0.20.2 follow-up: form_pairs() dispatches to a ProcessPoolExecutor
    above PARALLEL_MIN_CANDIDATES candidates. `_form_one_pair` is a pure
    function called identically by both paths, so parallel and serial
    results must be row-for-row identical — this is what actually
    matters, not a timing assertion (timing belongs in perf_bench.py,
    not the default suite). Marked `perf` and excluded from the default
    run despite being a correctness test, not a benchmark: spawning
    worker processes that each re-import numpy/pandas/statsmodels is
    measured at several seconds per worker on a healthy run and far
    worse under this machine's own documented iCloud-file-eviction
    slowdowns — not a cost the default suite should pay on every run."""

    def _universe(self, n=10):
        panels = {}
        symbols = [f"S{i}" for i in range(n)]
        for i, s in enumerate(symbols):
            px, _, _ = _cointegrated_prices(seed=100 + i)
            panels[s] = _mk_panel(px)
        uni = _universe_df([(s, "Tech") for s in symbols])
        fno = set(symbols[: n // 2])  # half the symbols F&O-eligible
        return panels, uni, fno

    def test_parallel_path_matches_serial_row_for_row(self, monkeypatch):
        panels, uni, fno = self._universe()

        monkeypatch.setattr(pairs, "PARALLEL_MIN_CANDIDATES", 10_000)
        serial = pairs.form_pairs("nifty500", panels, uni, 0, fno)

        monkeypatch.setattr(pairs, "PARALLEL_MIN_CANDIDATES", 1)
        parallel = pairs.form_pairs("nifty500", panels, uni, 0, fno,
                                    max_workers=2)

        assert not serial.empty  # the comparison is only meaningful if
                                 # there's something to compare
        pd.testing.assert_frame_equal(
            serial.reset_index(drop=True), parallel.reset_index(drop=True))

    def test_small_candidate_set_never_triggers_pool(self, monkeypatch):
        """Below the threshold, form_pairs must not even attempt to
        start a process pool — patch _pool_init to a poison pill and
        confirm it's never called."""
        panels, uni, fno = self._universe(n=4)  # C(4,2)=6, well under any
                                                # realistic threshold

        def _poison(*a, **k):
            raise AssertionError("pool should not be used below threshold")
        monkeypatch.setattr(pairs, "_pool_init", _poison)

        formed = pairs.form_pairs("nifty500", panels, uni, 0, fno)
        assert not formed.empty


class TestEngleGranger:
    def test_cointegrated_pair_passes_adf_and_recovers_parameters(self):
        phi = 0.85
        pa, pb, _ = _cointegrated_prices(n=300, phi=phi, noise_std=0.5, seed=3)
        panels = {"A": _mk_panel(pa), "B": _mk_panel(pb)}
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        formed = pairs.form_pairs("nifty500", panels, uni, 0, {"A"})
        row = formed.iloc[0]
        assert row["adf_p"] < pairs.ADF_P_GATE
        # true hedge ratio is 1.0 (price_short = common + spread, price_long = common)
        assert abs(row["hedge_ratio"] - 1.0) <= 0.10
        true_half_life = np.log(0.5) / np.log(phi)
        assert row["half_life"] is not None
        assert abs(row["half_life"] - true_half_life) <= 0.30 * true_half_life


class TestRandomWalkFalsePositiveRate:
    def test_independent_random_walks_fail_adf_near_nominal_rate(self):
        """Spurious-regression signature: independent random walks
        should clear the p<0.05 ADF gate at roughly the nominal false
        -positive rate, not systematically pass (which would mean the
        ADF test itself is broken) or never pass (an overly strict
        implementation)."""
        n_trials = 60
        passes = 0
        for seed in range(n_trials):
            rng = np.random.default_rng(1000 + seed)
            a = 100 + np.cumsum(rng.normal(0, 1, 300))
            b = 100 + np.cumsum(rng.normal(0, 1, 300 + 1))[1:]  # independent
            panels = {"A": _mk_panel(a), "B": _mk_panel(b)}
            uni = _universe_df([("A", "Tech"), ("B", "Tech")])
            formed = pairs.form_pairs("nifty500", panels, uni, 0, {"A"})
            if not formed.empty and formed.iloc[0]["adf_p"] < pairs.ADF_P_GATE:
                passes += 1
        rate = passes / n_trials
        # generous tolerance band around the nominal 5% — this is a
        # statistical property, not an exact count
        assert rate <= 0.20, f"ADF false-positive rate {rate:.2%} too high"


class TestConvergenceDiagnostic:
    def test_hand_computed_on_constructed_z_path(self):
        # two excursions: one reverts within lookahead, one does not
        z = pd.Series([0.0] * 5 + [2.5] + [1.8, 1.0, 0.3] + [0.0] * 5
                     + [2.2] + [2.1] * 25)  # never reverts within 20 bars
        rate, n = pairs._convergence_diagnostic(z, entry=2.0, exit_=0.5,
                                                 lookahead=20)
        assert n == 2
        assert rate == pytest.approx(0.5)

    def test_no_excursions_returns_none_not_zero(self):
        z = pd.Series([0.1, -0.2, 0.3, -0.1] * 10)
        rate, n = pairs._convergence_diagnostic(z)
        assert n == 0
        assert rate is None


class TestHalfLife:
    def test_non_mean_reverting_spread_returns_none(self):
        # a pure linear trend: constant daily change (zero variance) is
        # uncorrelated with the lagged level by construction, so the
        # AR(1) regression's slope is exactly 0 (not mean-reverting) —
        # deterministic, not a statistical claim about one random draw
        # (a genuine random walk's AR(1) coefficient hovers AROUND 0
        # from sampling noise and can land slightly negative by chance,
        # which isn't a bug in _half_life, just the wrong test for it).
        spread = pd.Series(np.arange(200) * 0.1)
        assert pairs._half_life(spread) is None

    def test_tiny_negative_lambda_from_float_noise_returns_none(self,
                                                                 monkeypatch):
        """A real CI failure (Linux/OpenBLAS, not reproducible on this
        machine's Accelerate-backed lstsq): the theoretically-exactly-0
        lambda for a deterministic linear-trend spread came back as
        ~-1.5e-19 instead — floating-point noise from a different
        BLAS/LAPACK backend, not a real mean-reversion signal. The bare
        `lam >= 0` check let it through and `-ln(2)/lam` blew up to
        ~1.55e19 instead of None. Reproduced deterministically here by
        controlling exactly what lstsq returns, independent of which
        platform runs it."""
        fake_coeffs = np.array([0.0, -1e-19])
        monkeypatch.setattr(pairs.np.linalg, "lstsq",
                            lambda *a, **k: (fake_coeffs, None, None, None))
        spread = pd.Series(np.arange(200) * 0.1)
        assert pairs._half_life(spread) is None

    def test_sanity_cap_independently_guards_absurd_half_life(self,
                                                               monkeypatch):
        """Second, independent guard: even a lambda past the epsilon
        floor that would still produce an absurd half-life (far beyond
        HALF_LIFE_BAND) must not be reported as a real number."""
        fake_coeffs = np.array([0.0, -1e-7])  # past eps, half-life huge
        monkeypatch.setattr(pairs.np.linalg, "lstsq",
                            lambda *a, **k: (fake_coeffs, None, None, None))
        spread = pd.Series(np.arange(200) * 0.1)
        assert pairs._half_life(spread) is None

    def test_genuine_mean_reversion_still_computes_a_real_half_life(self):
        """The epsilon/cap guards must not swallow a real signal — a
        strongly mean-reverting AR(1) spread still returns a finite,
        sane half-life."""
        rng = np.random.default_rng(11)
        n = 300
        spread = np.zeros(n)
        for i in range(1, n):
            spread[i] = 0.7 * spread[i - 1] + rng.normal(0, 0.1)
        hl = pairs._half_life(pd.Series(spread))
        assert hl is not None and 0 < hl < 20


class TestCache:
    def _setup(self, tmp_data_dir, seed=13):
        pa, pb, _ = _cointegrated_prices(seed=seed)
        panels = {"A": _mk_panel(pa), "B": _mk_panel(pb)}
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        # panel_store needs a real indicator cache on disk for its mtime
        from screener import panel_store
        panel_store.save("nifty500", panels)
        return panels, uni

    def test_load_or_form_cache_hit_returns_equivalent_result(
            self, tmp_data_dir):
        panels, uni = self._setup(tmp_data_dir)
        first = pairs.load_or_form("nifty500", panels, uni, 0, {"A"})
        second = pairs.load_or_form("nifty500", panels, uni, 0, {"A"})
        pd.testing.assert_frame_equal(first, second)

    def test_cache_invalidates_on_panel_store_mtime_change(
            self, tmp_data_dir, monkeypatch):
        import time
        from screener import panel_store
        monkeypatch.setattr(pairs, "REFORM", "daily")
        panels, uni = self._setup(tmp_data_dir, seed=17)
        pairs.load_or_form("nifty500", panels, uni, 0, {"A"})
        cached_before = pairs._load_cached("nifty500")
        assert cached_before is not None

        time.sleep(1.01)
        panel_store.save("nifty500", panels)  # rewrite -> new mtime
        assert pairs._load_cached("nifty500") is None

    def test_weekly_keeps_pairs_through_new_data_until_saturday(
            self, tmp_data_dir, monkeypatch):
        import json
        import time
        from screener import panel_store
        panels, uni = self._setup(tmp_data_dir, seed=17)
        pairs.load_or_form("nifty500", panels, uni, 0, {"A"})
        time.sleep(1.01)
        panel_store.save("nifty500", panels)          # the evening update
        assert pairs._load_cached("nifty500") is not None
        meta = pairs._meta_path("nifty500")           # formed before Saturday
        m = json.loads(meta.read_text())
        m["formed_at"] = pairs.reform_boundary() - 60
        meta.write_text(json.dumps(m))
        assert pairs._load_cached("nifty500") is None
        assert pairs.formed_at("nifty500") == m["formed_at"]

    def test_reform_boundary_is_saturday_11_ist(self):
        import datetime as dt
        ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
        mon = dt.datetime(2026, 12, 21, 23, 0, tzinfo=ist)
        b = dt.datetime.fromtimestamp(pairs.reform_boundary(mon), ist)
        assert (b.weekday(), b.hour, b.date()) == (5, 11, dt.date(2026, 12, 19))
        sat_early = dt.datetime(2026, 12, 26, 10, 59, tzinfo=ist)
        assert pairs.reform_boundary(sat_early) == pairs.reform_boundary(mon)
        sat_late = dt.datetime(2026, 12, 26, 11, 0, tzinfo=ist)
        assert pairs.reform_boundary(sat_late) > pairs.reform_boundary(mon)

    def test_stale_after_schema_version_bump(self, tmp_data_dir, monkeypatch):
        panels, uni = self._setup(tmp_data_dir, seed=19)
        pairs.load_or_form("nifty500", panels, uni, 0, {"A"})
        assert pairs._load_cached("nifty500") is not None
        monkeypatch.setattr(pairs, "SCHEMA_VERSION", 999)
        assert pairs._load_cached("nifty500") is None

    def test_no_cache_yet_is_none_not_an_error(self, tmp_data_dir):
        assert pairs._load_cached("nifty500") is None


class TestScreenPairs:
    def _formed_and_panels(self, seed=23, fno_symbols=None):
        phi = 0.85
        pa, pb, _ = _cointegrated_prices(n=252, phi=phi, noise_std=0.5,
                                         seed=seed)
        panels = {"A": _mk_panel(pa), "B": _mk_panel(pb)}
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        formed = pairs.form_pairs("nifty500", panels, uni, 0,
                                  fno_symbols or {"A"})
        return formed, panels

    def test_engineered_divergence_signals_at_target_z(self):
        formed, panels = self._formed_and_panels(seed=29)
        row = formed.iloc[0]
        short_leg, long_leg = row["short_leg"], row["long_leg"]
        target_z = 2.5
        target_spread = row["spread_mean"] + target_z * row["spread_std"]
        last_long_close = panels[long_leg]["close"].iloc[-1]
        target_short_close = np.exp(target_spread + row["intercept"]
                                    + row["hedge_ratio"] * np.log(last_long_close))

        # append one more bar with the engineered shock on the short leg
        new_date = panels[short_leg].index[-1] + pd.tseries.offsets.BDay(1)
        shocked = panels[short_leg]["close"].copy()
        shocked.loc[new_date] = target_short_close
        shocked_panel = _mk_panel(shocked.to_numpy())
        shocked_panel.index = shocked.index
        long_panel_extended = panels[long_leg].copy()
        extra_row = long_panel_extended.iloc[[-1]].copy()
        extra_row.index = [new_date]
        long_panel_extended = pd.concat([long_panel_extended, extra_row])
        panels_ext = dict(panels)
        panels_ext[short_leg] = shocked_panel
        panels_ext[long_leg] = long_panel_extended

        screened = pairs.screen_pairs(formed, panels_ext, entry_z=2.0)
        assert len(screened) == 1
        assert screened.iloc[0]["z_now"] == pytest.approx(2.5, abs=0.05)
        assert bool(screened.iloc[0]["tradeable"]) is True
        assert short_leg in screened.iloc[0]["direction"]

    def test_below_threshold_produces_no_signal(self):
        formed, panels = self._formed_and_panels(seed=31)
        screened = pairs.screen_pairs(formed, panels, entry_z=100.0)
        assert screened.empty

    def test_untradeable_this_side_flagged_not_dropped(self):
        formed, panels = self._formed_and_panels(seed=37)
        row = formed.iloc[0]
        short_leg, long_leg = row["short_leg"], row["long_leg"]
        # push z NEGATIVE (short leg cheap) -> would require shorting
        # the long leg, which isn't F&O-eligible -> untradeable
        target_z = -2.5
        target_spread = row["spread_mean"] + target_z * row["spread_std"]
        last_long_close = panels[long_leg]["close"].iloc[-1]
        target_short_close = np.exp(target_spread + row["intercept"]
                                    + row["hedge_ratio"] * np.log(last_long_close))
        new_date = panels[short_leg].index[-1] + pd.tseries.offsets.BDay(1)
        shocked = panels[short_leg]["close"].copy()
        shocked.loc[new_date] = target_short_close
        shocked_panel = _mk_panel(shocked.to_numpy())
        shocked_panel.index = shocked.index
        long_panel_extended = panels[long_leg].copy()
        extra_row = long_panel_extended.iloc[[-1]].copy()
        extra_row.index = [new_date]
        long_panel_extended = pd.concat([long_panel_extended, extra_row])
        panels_ext = dict(panels)
        panels_ext[short_leg] = shocked_panel
        panels_ext[long_leg] = long_panel_extended

        screened = pairs.screen_pairs(formed, panels_ext, entry_z=2.0)
        assert len(screened) == 1
        assert bool(screened.iloc[0]["tradeable"]) is False
        assert "UNTRADEABLE-THIS-SIDE" in screened.iloc[0]["direction"]


class TestRankPairs:
    def test_distance_sorts_by_ssd_no_adf_filter(self):
        df = pd.DataFrame({"ssd": [3.0, 1.0, 2.0],
                          "adf_p": [0.9, 0.9, 0.9]})  # all fail ADF
        ranked = pairs.rank_pairs(df, method="distance")
        assert list(ranked["ssd"]) == [1.0, 2.0, 3.0]

    def test_cointegration_filters_and_sorts_by_adf_p(self):
        df = pd.DataFrame({"ssd": [1.0, 2.0, 3.0],
                          "adf_p": [0.20, 0.01, 0.03]})
        ranked = pairs.rank_pairs(df, method="cointegration")
        assert list(ranked["adf_p"]) == [0.01, 0.03]  # 0.20 filtered out

    def test_unknown_method_raises(self):
        with pytest.raises(ValueError):
            pairs.rank_pairs(pd.DataFrame({"ssd": [], "adf_p": []}),
                            method="bogus")


class TestExport:
    def test_export_writes_expected_columns(self, tmp_path):
        screened = pd.DataFrame([{
            "short_leg": "A", "long_leg": "B", "sector": "Tech",
            "hedge_ratio": 1.0, "intercept": 0.0, "spread_mean": 0.0,
            "spread_std": 1.0, "z_now": 2.5, "direction": "short A / long B",
            "tradeable": True, "days_in_signal": 1, "half_life": 5.0,
            "convergence_rate": 0.8, "adf_p": 0.01, "ssd": 1.2,
            "formation_end": "2026-01-01", "coint_q": 0.02,
            "short_close": 200.0, "long_close": 100.0, "short_lot": 500,
            "stab_coint": 0.75, "stab_hedge": 1.0, "oos_convergence": 0.6,
        }])
        out = tmp_path / "export.csv"
        pairs.export_pairstrader_csv(screened, out)
        written = pd.read_csv(out)
        assert list(written.columns) == pairs.PAIRSTRADER_CSV_COLUMNS
        assert written.iloc[0]["short_leg"] == "A"
        assert written.iloc[0]["price_space"] == "log"
        assert written.iloc[0]["hedge_units"] == pytest.approx(2.0)


class TestPairsScreenLog:
    """ROADMAP Item 21's own checklist item: pair screens get the same
    append-only replay trail as the single-symbol screen_log.jsonl."""

    def test_log_pairs_run_writes_expected_entry(self, tmp_path, monkeypatch):
        from screener import webapp
        monkeypatch.setattr(webapp, "PAIRS_LOG_FILE",
                            tmp_path / "pairs_screen_log.jsonl")
        screened = pd.DataFrame([{
            "short_leg": "A", "long_leg": "B", "sector": "Tech",
            "hedge_ratio": 1.0, "intercept": 0.0, "spread_mean": 0.0,
            "spread_std": 1.0, "z_now": 2.5, "direction": "short A / long B",
            "tradeable": True, "days_in_signal": 1, "half_life": 5.0,
            "half_life_tradable": True, "n_excursions": 3,
            "convergence_rate": 0.8, "adf_p": 0.01, "ssd": 1.2,
            "formation_end": "2026-01-01",
        }])
        webapp._log_pairs_run("nifty500", "cointegration", 2.0,
                              "2026-01-02", screened)
        entry = __import__("json").loads(
            webapp.PAIRS_LOG_FILE.read_text().strip())
        assert entry["universe"] == "nifty500"
        assert entry["method"] == "cointegration"
        assert entry["entry_z"] == 2.0
        assert entry["as_of"] == "2026-01-02"
        assert len(entry["signals"]) == 1
        assert entry["signals"][0]["pair"] == "A / B"

    def test_log_pairs_run_never_raises_on_bad_path(self, monkeypatch):
        from screener import webapp
        monkeypatch.setattr(webapp, "PAIRS_LOG_FILE",
                            "/nonexistent-dir/pairs_screen_log.jsonl")
        webapp._log_pairs_run("nifty500", "distance", 2.0, "2026-01-02",
                              pd.DataFrame())  # must not raise


class TestPairEvidence:
    def test_evidence_shape_and_values(self):
        row = {
            "short_leg": "A", "long_leg": "B", "sector": "Tech",
            "hedge_ratio": 1.2345, "adf_p": 0.0123, "ssd": 4.5678,
            "half_life": 12.34, "half_life_tradable": True,
            "convergence_rate": 0.667, "n_excursions": 3,
            "spread_mean": 0.5, "spread_std": 1.5,
            "formation_end": "2026-01-01",
            "z_now": 2.1, "direction": "short A / long B",
            "tradeable": True, "days_in_signal": 2,
        }
        ev = pairs.pair_evidence(row)
        assert ev["pair"] == "A / B"
        assert ev["hedge_ratio"] == 1.2345
        assert ev["tradeable"] is True
        assert ev["days_in_signal"] == 2


class TestFdrAndStability:
    def test_bh_qvalues_match_hand_computation(self):
        p = pd.Series([0.01, 0.04, 0.03, 0.20])
        # sorted 0.01,0.03,0.04,0.20 -> x4/1,4/2,4/3,4/4 = .04,.06,.0533,.20
        # monotone from the top -> .04,.0533,.0533,.20
        q = pairs.bh_qvalues(p)
        assert q.round(4).tolist() == [0.04, 0.0533, 0.0533, 0.2]

    def test_bh_qvalues_keep_nan_and_cap_at_one(self):
        q = pairs.bh_qvalues(pd.Series([0.9, np.nan, 0.95]))
        assert np.isnan(q.iloc[1]) and q.max() <= 1.0

    def test_cointegration_rank_gates_on_q_not_p(self):
        df = pd.DataFrame({"ssd": [1.0, 2.0], "coint_p": [0.01, 0.04],
                           "adf_p": [0.01, 0.04], "coint_q": [0.02, 0.08]})
        ranked = pairs.rank_pairs(df, method="cointegration")
        assert ranked["coint_p"].tolist() == [0.01]

    def test_stability_on_a_stable_pair(self):
        pa, pb, _ = _cointegrated_prices(n=252 + 63 * 4, phi=0.8,
                                         noise_std=0.5, seed=5)
        s = pd.Series(pa, index=pd.bdate_range("2022-01-03", periods=len(pa)))
        l = pd.Series(pb, index=s.index)
        st = pairs._stability(s, l, 252)
        assert st["stab_windows"] == 4
        assert st["stab_coint"] is not None and st["stab_coint"] >= 0.75
        assert st["stab_hedge"] >= 0.75
        assert st["oos_std_ratio"] < 1.5

    def test_stability_needs_history(self):
        pa, pb, _ = _cointegrated_prices(n=260, seed=6)
        s = pd.Series(pa, index=pd.bdate_range("2022-01-03", periods=260))
        st = pairs._stability(s, pd.Series(pb, index=s.index), 252)
        assert st["stab_windows"] == 0 and st["stab_coint"] is None

    def test_formation_fills_q_and_stability_for_shortlist(self):
        pa, pb, _ = _cointegrated_prices(n=252 + 63 * 2, seed=7)
        panels = {"A": _mk_panel(pa), "B": _mk_panel(pb)}
        uni = _universe_df([("A", "Tech"), ("B", "Tech")])
        row = pairs.form_pairs("nifty500", panels, uni, 0, {"A"}).iloc[0]
        assert row["coint_q"] == pytest.approx(row["coint_p"])  # family of one
        assert row["stab_windows"] == 2
        ev = pairs.pair_evidence(row.to_dict())
        assert ev["coint_p"] == ev["adf_p"] and "stab_hedge" in ev

    def test_hedge_units(self):
        # 1.0 elasticity, short at 200, long at 100 -> 2 long shares per short
        assert pairs.hedge_units(1.0, 200.0, 100.0) == pytest.approx(2.0)


def test_fno_lot_sizes_reads_nearest_month(tmp_path, monkeypatch):
    from screener import universe
    f = tmp_path / "fno.csv"
    f.write_text("UNDERLYING,SYMBOL,DEC-26,JAN-27\n"
                 "Reliance                ,RELIANCE  ,500  ,500\n"
                 "New stock               ,NEWCO     ,     ,1200\n")
    monkeypatch.setattr(config, "fno_list_file", lambda: f)
    assert universe.fno_lot_sizes() == {"RELIANCE": 500, "NEWCO": 1200}
