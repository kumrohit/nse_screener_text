"""Central configuration for the NSE text screener.

Every tunable below can be overridden without code edits via an
optional `data/config_local.toml` (loaded once, here, at import time)
— e.g. to loosen the liquidity gate or widen SR tolerance for a
smaller or more volatile universe than Nifty 500. Only names in
`_OVERRIDABLE` are honoured; anything else in the file is flagged and
ignored rather than silently creating a new, unused setting. The
effective values are hashed (`config_hash()`) and recorded with every
screen (screen_log.jsonl + the web UI's methodology footer) — a
screen's result is only ever reproducible together with the config
that produced it, not the spec alone.
"""
import hashlib
import sys
from pathlib import Path

from .universes import DEFAULT_UNIVERSE

# ---------------------------------------------------------------- paths
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
# Data layer v2 (ROADMAP Item 3) — runs side-by-side with the yfinance
# store above; nothing reads from these yet. See TECHNICAL_DESIGN.md §4a.
BHAVCOPY_STORE = DATA_DIR / "bhavcopy_prices.parquet"
# dates checked and found to have no session of their own (weekends,
# holidays) so the backfill does not re-download them on every run
BHAVCOPY_NO_SESSION = DATA_DIR / "bhavcopy_no_session.json"
CORP_ACTIONS_STORE = DATA_DIR / "corporate_actions.parquet"
# price factors for demergers/rights issues (NSE gives no ratio), implied
# from ex-day closes; kept apart so the raw NSE actions store stays pure
IMPLIED_FACTORS_STORE = DATA_DIR / "implied_factors.parquet"
# factors you set by hand (`corp-factor set`) — override every other source
MANUAL_FACTORS_FILE = DATA_DIR / "manual_factors.json"
# NSE symbol renames (screener/symbol_changes.py)
SYMBOL_CHANGES_FILE = DATA_DIR / "symbolchange.csv"
# NSE daily index closes, P/E, P/B, dividend yield (screener/index_history.py)
INDEX_CLOSES_STORE = DATA_DIR / "index_closes.parquet"
DIVERGENCE_LOG = DATA_DIR / "bhavcopy_divergence.jsonl"
LOCAL_CONFIG_FILE = DATA_DIR / "config_local.toml"


# ---------------------------------------------------------------- per-universe storage (ROADMAP Item 15 Phase A)
def universe_dir(universe_id: str = DEFAULT_UNIVERSE) -> Path:
    return DATA_DIR / universe_id


def price_store(universe_id: str = DEFAULT_UNIVERSE) -> Path:
    """Long-format parquet: symbol, date, ohlcv."""
    return (PRICE_STORE if universe_id == DEFAULT_UNIVERSE
           else universe_dir(universe_id) / "prices.parquet")


def universe_file(universe_id: str = DEFAULT_UNIVERSE) -> Path:
    return (UNIVERSE_FILE if universe_id == DEFAULT_UNIVERSE
           else universe_dir(universe_id) / "universe.csv")


def benchmark_store(universe_id: str = DEFAULT_UNIVERSE) -> Path:
    return (BENCHMARK_STORE if universe_id == DEFAULT_UNIVERSE
           else universe_dir(universe_id) / "benchmark.parquet")


def cohorts_file(universe_id: str = DEFAULT_UNIVERSE) -> Path:
    """ROADMAP Item 16 — one cohort-tracker store per universe, same
    per-universe-directory convention as the price/universe/benchmark
    stores above (no legacy flat-`data/` layout to migrate here, this
    file never existed before the registry did)."""
    return universe_dir(universe_id) / "cohorts.jsonl"


def indicator_store(universe_id: str = DEFAULT_UNIVERSE) -> Path:
    """ROADMAP Item 20 P1 — one indicator-panel cache per universe, same
    unconditional per-universe-directory convention as `cohorts_file`
    (this replaces a flat, wide-snapshot-shaped `INDICATOR_STORE`
    constant declared back in v0.1 and never implemented — nothing on
    disk in that old shape to migrate). See `screener/panel_store.py`."""
    return universe_dir(universe_id) / "indicators.parquet"


def pairs_store(universe_id: str = DEFAULT_UNIVERSE) -> Path:
    """ROADMAP Item 21 — one pairs-formation cache per universe, same
    convention as `indicator_store`. See `screener/pairs.py`."""
    return universe_dir(universe_id) / "pairs.parquet"


def fno_list_file() -> Path:
    """ROADMAP Item 21 — NSE's F&O-eligible underlying list (the
    short-leg constraint), exchange-wide, not per-universe — one file,
    same flat-`data/` convention as `BHAVCOPY_STORE` above."""
    return DATA_DIR / "fno_eligible.csv"


def cap_tier_cache_file(tier: str) -> Path:
    """Market-cap tier segmentation (large/mid/small — SEBI's rank-based
    classification via NSE's own Nifty 100/Midcap 150/Smallcap 250
    constituent lists). nifty500-specific, not a registered universe of
    its own (large+mid+small is a partition of the stocks nifty500
    already tracks) — cached alongside nifty500's own universe file,
    one raw CSV per tier, same offline-fallback convention as every
    other NSE fetch in this module."""
    return universe_dir(DEFAULT_UNIVERSE) / f"cap_tier_{tier}.csv"


# Kept as plain attributes (not just the functions above) so existing
# `monkeypatch.setattr(config, "PRICE_STORE", ...)`-style test fixtures
# keep working unchanged — the functions defer to these for the default
# universe rather than recomputing the path, so patching the attribute
# still redirects everything that reads it.
PRICE_STORE = universe_dir() / "prices.parquet"
UNIVERSE_FILE = universe_dir() / "universe.csv"
BENCHMARK_STORE = universe_dir() / "benchmark.parquet"


def _migrate_legacy_nifty500_layout() -> None:
    """One-time move: before Item 15 Phase A, the (only) Nifty 500
    universe's files sat flat in `data/` (prices.parquet, nifty500.csv,
    benchmark.parquet). Every universe now gets its own `data/{id}/`
    directory. Idempotent — a no-op once the new layout exists, and
    harmless if the old layout was never there (CI, a fresh clone)."""
    legacy = {
        DATA_DIR / "prices.parquet": PRICE_STORE,
        DATA_DIR / "nifty500.csv": UNIVERSE_FILE,
        DATA_DIR / "benchmark.parquet": BENCHMARK_STORE,
    }
    moved = [old.name for old, new in legacy.items()
            if old.exists() and not new.exists()]
    if not moved:
        return
    universe_dir().mkdir(parents=True, exist_ok=True)
    for old, new in legacy.items():
        if old.exists() and not new.exists():
            old.rename(new)
    print(f"[config] migrated legacy data/ layout -> "
         f"data/{DEFAULT_UNIVERSE}/: {', '.join(moved)}", file=sys.stderr)


_migrate_legacy_nifty500_layout()

# ---------------------------------------------------------------- data
HISTORY_YEARS = 5
YF_SUFFIX = ".NS"
NIFTY500_URL = (
    "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"
)
# Market-cap tier segmentation (large/mid/small) — SEBI circular
# SEBI/HO/IMD/DF3/CIR/P/2017/114 (6 Oct 2017): large cap = top 100
# companies by full market capitalization, mid cap = next 150 (rank
# 101-250), small cap = next 250 (rank 251-500), AMFI-ranked
# semi-annually. NSE's own Nifty 100 / Nifty Midcap 150 / Nifty
# Smallcap 250 indices directly implement this scheme — same archive
# URL family as NIFTY500_URL above.
CAP_TIER_URLS = {
    "large": "https://archives.nseindia.com/content/indices/ind_nifty100list.csv",
    "mid": "https://archives.nseindia.com/content/indices/ind_niftymidcap150list.csv",
    "small": "https://archives.nseindia.com/content/indices/ind_niftysmallcap250list.csv",
}
# Liquidity gate: 20-day median turnover (crores INR). Nifty 500 is already
# liquid, but this guards against data glitches producing near-zero volume.
MIN_MEDIAN_TURNOVER_CR = 0.5

# Staleness: refuse to screen if latest bar is older than this many
# calendar days (covers weekends + one holiday cluster).
MAX_STALENESS_DAYS = 5

# ---------------------------------------------------------------- support/resistance (sr.py)
PIVOT_K = 5
SR_LOOKBACK = 250
SR_MIN_TOUCHES = 2
SR_CLUSTER_TOL_PCT = 1.0

# ---------------------------------------------------------------- web UI
SPARK_BARS = 60
MAX_MATCHES = 100

# ---------------------------------------------------------------- indicators
EMA_PERIODS = [10, 20, 50, 100, 200]
SMA_PERIODS = [20, 50, 150, 200]  # 150 added for the Minervini "stage 2"
                                   # trend template (ROADMAP Item 9)
RSI_PERIOD = 14
ATR_PERIOD = 14
ADX_PERIOD = 14
VOL_AVG_PERIOD = 20
BB_PERIOD, BB_STD = 20, 2.0
# Slow stochastic (Link 2003 Ch. 6's 14-3-3 convention — ROADMAP Item 19)
STOCH_PERIOD, STOCH_SMOOTH_K, STOCH_SMOOTH_D = 14, 3, 3
# Keltner Channel for the `ttm_squeeze` condition (John Carter's TTM
# Squeeze — ROADMAP Item 32): EMA(20) basis (reuses the existing
# `ema_20` field) +/- KC_MULT * ATR(20). A dedicated ATR(20) is computed
# just for this — not the existing ATR_PERIOD=14 `atr`/`atr_pct` fields
# used everywhere else — to stay faithful to Carter's own construction
# rather than silently substitute a different period (LITERATURE.md
# documents this choice plainly).
KC_ATR_PERIOD, KC_MULT = 20, 1.5

# ---------------------------------------------------------------- price source (Phase 1)
# "yfinance": Yahoo's auto-adjusted store (+ price repairs), as before.
# "bhavcopy": NSE's own daily files, split/bonus-adjusted from NSE
# corporate actions (dividends never adjust prices), with Yahoo as a
# per-symbol fallback for any history NSE files don't cover. Flip via
# data/config_local.toml once `source-compare` comes back clean.
PRIMARY_SOURCE = "yfinance"
# Benchmark for rel_strength, cohorts and backtests: an NSE index from
# index_closes.parquet (`index-backfill`). With Yahoo prices (dividends
# folded in) it is the index WITH dividends reinvested; with NSE prices
# (no dividends) the price index — so stock and benchmark returns are
# always measured the same way. Falls back to Yahoo's Nifty 50 if the
# index store is missing.
BENCHMARK_INDEX = "NIFTY 500"

# ---------------------------------------------------------------- parser
ANTHROPIC_MODEL = "claude-sonnet-4-6"

# ---------------------------------------------------------------- intraday + events
# Intraday bars: "yfinance" (free; 1m for 7 days, 5m/15m for 60, 60m for
# 730) is the only provider implemented; see screener/intraday.py.
INTRADAY_PROVIDER = "yfinance"
# Stock events (screener/events.py): days of NSE filings/deals/insider
# trades `update` re-fetches each run (overlap covers missed days).
EVENTS_DAYS_BACK = 7

# ---------------------------------------------------------------- web server
# Host names the web server answers to. The server binds 127.0.0.1 only;
# checking the Host header as well stops DNS rebinding (a web page whose
# domain re-resolves to 127.0.0.1 reading your screener). Add a name here
# only if you deliberately reach the server by another name.
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "::1"]

# ---------------------------------------------------------------- user overrides
_OVERRIDABLE = (
    "MIN_MEDIAN_TURNOVER_CR", "MAX_STALENESS_DAYS",
    "PIVOT_K", "SR_LOOKBACK", "SR_MIN_TOUCHES", "SR_CLUSTER_TOL_PCT",
    "SPARK_BARS", "MAX_MATCHES", "PRIMARY_SOURCE", "BENCHMARK_INDEX",
    # e.g. "claude-sonnet-5-5"; run tests/golden_harness.py after a change
    "ANTHROPIC_MODEL", "INTRADAY_PROVIDER", "EVENTS_DAYS_BACK", "ALLOWED_HOSTS",
)
# settings that don't change screen results stay out of config_hash
_NOT_HASHED = ("ANTHROPIC_MODEL", "INTRADAY_PROVIDER", "EVENTS_DAYS_BACK", "ALLOWED_HOSTS")


def _load_local_overrides() -> dict:
    if not LOCAL_CONFIG_FILE.exists():
        return {}
    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib
    with open(LOCAL_CONFIG_FILE, "rb") as fh:
        data = tomllib.load(fh)
    applied = {}
    for key, value in data.items():
        if key not in _OVERRIDABLE:
            print(f"[config] ignoring unknown override {key!r} in "
                  f"{LOCAL_CONFIG_FILE} (not one of {_OVERRIDABLE})",
                  file=sys.stderr)
            continue
        globals()[key] = value
        applied[key] = value
    return applied


LOCAL_OVERRIDES = _load_local_overrides()


def liquidity_gate_cr(universe_id: str = DEFAULT_UNIVERSE) -> float:
    """Effective liquidity floor for a universe. nifty500 defers to
    `MIN_MEDIAN_TURNOVER_CR` (so `config_local.toml` can still tune it
    — same reasoning as the `price_store()`-style path helpers above:
    the default universe's behaviour must not change silently once a
    registry exists). Other universes use their own registry value —
    nse_full's much longer tail of thin names needs a stricter floor
    than nifty500's, and that value isn't meant to be end-user-tunable
    the way the single global constant was."""
    if universe_id == DEFAULT_UNIVERSE:
        return MIN_MEDIAN_TURNOVER_CR
    from . import universes
    return universes.get(universe_id).liquidity_gate_cr


def config_hash() -> str:
    """Short, stable hash of the effective value of every overridable
    tunable — logged with each screen so a result stays traceable to
    the config that produced it even after config_local.toml changes."""
    # the parser model changes how queries are read, not screen results
    payload = "|".join(f"{k}={globals()[k]}" for k in _OVERRIDABLE
                       if k not in _NOT_HASHED)
    return hashlib.sha256(payload.encode()).hexdigest()[:12]
