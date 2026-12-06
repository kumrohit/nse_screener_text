# NSE Text Screener — Technical Design Document

Version 0.13.1 · July 2026 · Status: live data verified (500/500 coverage); patterns, presets, as-of replay, sparklines, screen log, sector filters & cross-sectional relative strength shipped; NSE bhavcopy data layer v2 running side-by-side, pre-cutover, unparked pending its own calendar-gated evidence window; UI/CLI/verify backlog cleared; test suite hermetic; v0.7 track complete — robustness hardening (Item 6) and UI depth (Item 5: screen diff, full chart modal, watchlist, saved screens, multi-screen dashboard, table ergonomics); v0.9 evidence-based strategy presets (Item 9) shipped — `LITERATURE.md`, 7 new literature-grounded presets, evidence annotations on all 26 presets; v0.10 portfolio allocation engine (Item 10) shipped — fixed-fractional risk sizing, inverse-volatility, and an always-shown 1/N baseline, with an aggregate-capital cap bug caught via live 500-symbol testing before it shipped; v0.11 UI professional redesign (Item 11) shipped in part — monolith split into app.css/app.js/index.html, a documented design-token system, an accessibility floor (keyboard-operable match cards/chips, focus management, verified WCAG AA contrast), toasts, print/report mode, and a committed Playwright visual-regression baseline; the persistent-sidebar layout restructure is explicitly deferred (§12e), not attempted this pass; v0.12 screen backtester (Item 14) shipped — `screener/backtest.py`, `/api/backtest`, a "🧪 backtest" UI panel, and a CLI `backtest` command turn any DSL spec into an event study vs. a same-date universe baseline, with a `stride=20` date grid for the expensive condition types after live measurement showed the originally-planned stride=5 was 6-15 minutes per condition; two bugs (a NaN-in-JSON 500, and a pre-existing `cross_section.py` cache bug this item's tests exposed) caught and fixed before shipping; the preset evidence loop-closure is explicitly deferred (§12f); v0.13 universe registry (Item 15 Phase A, §12g) complete — `screener/universes.py` holds `nifty500` and a real second universe, `nse_full` (2,047 symbols, live-backfilled), each with its own liquidity gate and survivorship note, selectable from a webapp header dropdown or `--universe` on the CLI; the hard memory gate was measured and passed (782 MB, no on-demand/LRU rearchitecture needed); a hardcoded-survivorship-note bug (nifty500's wording shown for nse_full backtests) was caught via live testing and fixed; v0.13.1 adds a third universe, `nse_etf` (36 curated broad equity-index ETFs — NSE's own ETF listing proved too inconsistently classified to auto-derive this reliably, checked live before scoping), a sector-data-gap warning so a sector-based screen on a universe with no industry data warns loudly instead of silently matching nothing, and preset `universes` tags computed from spec content with a live-verified filtering dropdown

---

## 1. Purpose and scope

A screener over the Nifty 500 universe that accepts filters written in plain English ("stocks taking support at 50 EMA and in an uptrend"), compiles them into a deterministic filter specification, and evaluates that specification against five years of daily price and volume history. Version scope is deliberately limited to price/volume technical analysis: no fundamentals, no intraday, no derivatives data. The parser is required to refuse anything outside this scope rather than approximate it.

## 2. Design principles

The system is built around one central rule: **natural language never touches computation.** The LLM's sole responsibility is translating text into a validated JSON specification (the DSL). Everything downstream — indicators, condition evaluation, result assembly — is deterministic, pure, and unit-testable. Consequences of this rule:

1. Every screen is reproducible: the compiled DSL plus the data snapshot date fully determine the output.
2. Ambiguity is resolved once, in a documented canonical vocabulary (§7), not per-query by model whim.
3. The user always sees the compiled interpretation in plain English before results, and can bypass the LLM entirely with `--json`.
4. The parser must return an explicit error for unmappable phrases. Guessing is a defect, and the golden-query suite (§10) treats it as one.

Secondary principles: fail loud (stale data, unknown fields, and missing benchmarks raise, never silently return empty results); no look-ahead anywhere (pivots need confirmation bars, historical as-of screens only use data up to the as-of row); prefer auditable pure-pandas formulas over indicator libraries.

## 3. Architecture

```
 user text ──► parser.py (LLM, canonical vocab) ──► DSL JSON
                                                       │
                                             dsl.py validate + describe
                                                       │ echoed to user
 yfinance/NSE ──► data_ingest.py ──► prices.parquet   │
                                          │            ▼
                                   indicators.py ──► evaluator.py ──► results table
                                   (daily panels,     (condition        (CLI print /
                                    weekly panels,     semantics)        CSV export)
                                    sr.py levels)
```

Module inventory: `config.py` (all tunables), `universe.py` (constituents), `data_ingest.py` (prices + benchmark), `indicators.py` (daily and weekly panels), `sr.py` (swing support/resistance), `dsl.py` (schema, validation, English echo), `evaluator.py` (condition semantics, screen runner), `parser.py` (LLM translation), `cli.py` (backfill/update/screen commands).

## 4. Data layer

**Universe.** Official Nifty 500 constituent CSV from NSE archives, fetched with browser-like headers (NSE blocks default user agents and most datacenter IPs), cached to `data/nifty500.csv`. On fetch failure the cached copy is used with a warning; with no cache the system refuses to run and tells the user how to obtain the file manually. The universe drifts with semi-annual index rebalances — re-fetch with `force_refresh=True` quarterly.

**Prices.** yfinance daily bars with `.NS` suffix, five years of history, `auto_adjust=True`. Auto-adjustment folds in splits and bonuses (essential — unadjusted data destroys every moving average at each corporate action) and also dividends (a minor distortion of raw levels, acceptable for technical work and strictly better than the alternative). Downloads run in chunks of 50 tickers with three retries and exponential-ish backoff, plus a two-second inter-chunk sleep, because yfinance throttling is the dominant operational risk of the free-data route. Storage is long-format Parquet (`symbol, date, open, high, low, close, volume`), roughly 600k rows for the full universe.

**Cleaning.** Rows are dropped when any OHLC value is non-positive or high < low. Timestamps are normalised to tz-naive dates.

**Incremental updates.** `update` re-fetches a ten-day tail for all symbols and merges with `keep="last"`, absorbing Yahoo's occasional late corrections. Schedule after ~18:30 IST when NSE close data settles on Yahoo.

**Benchmark.** Nifty 50 (`^NSEI`) close series stored separately in `benchmark.parquet`, refreshed on every backfill/update, consumed only by the `rel_strength` condition (which fails loud if the benchmark is absent).

**Integrity gates before any screen runs:** staleness check (latest bar within 5 calendar days, else refuse with instructions), minimum history (symbols with fewer than 60 bars are excluded from panels), and a liquidity gate (20-day median turnover ≥ ₹0.5 cr — mostly redundant for Nifty 500 but guards against data glitches surfacing dead tickers).

**Known data risks and mitigations.** (a) NSE symbol ≠ Yahoo ticker for a handful of names post merger/rename; the ingester skips failures silently, so compare the backfilled symbol count against 500 after the first run and maintain an alias map in `universe.py` if needed. (b) yfinance API changes break periodically; the ingest module is the designated swap point — replacing it with NSE bhavcopy ingestion touches nothing else. (c) Survivorship: the store only contains current constituents, so historical as-of screens are biased toward survivors. Acceptable for a discovery tool; documented so nobody mistakes Phase 3 screen-backtests for survivorship-clean research. (d) yfinance adjustment-splice bug: for at least three symbols (CGCL, GPIL, MOTILALOFS), `auto_adjust=True` applies the correct split/bonus ratio but splices it in at the wrong date — a large jump appears on 2024-01-01 for all three, months before their true record dates (Mar/Jun/Oct 2024). Confirmed via `verify --jumps`: `refetch` returns byte-identical data, so this is upstream in Yahoo's own adjusted series, not a local staleness issue. Harmless for live screens once the affected window ages out of the longest lookback (252 bars), but historical as-of replays dated within the corrupted window for those symbols will show wrong EMA/RSI/52-week values. No general fix; flagged here so it isn't mistaken for a fixable ingestion bug.

## 4a. Data layer v2 — NSE bhavcopy (ROADMAP Item 3, pre-cutover)

`screener/bhavcopy.py` runs **side-by-side** with the yfinance store above — its own store (`data/bhavcopy_prices.parquet`), read by nothing in the evaluator/webapp/CLI screen path yet. Cutover happens only after ~2 weeks of evidence from the cross-source check below.

**Source.** NSE's daily `sec_bhavdata_full_DDMMYYYY.csv` — confirmed by fetching a live file (2026-07-03) rather than assumed from training data: one file has OHLCV *and* delivery % together (`SYMBOL, SERIES, DATE1, ..., CLOSE_PRICE, ..., TTL_TRD_QNTY, ..., DELIV_QTY, DELIV_PER`), filtered to `SERIES == "EQ"`. A separate delivery-only file turned out to be unnecessary. `bhavcopy.update_bhavcopy_store()` fetches missing business days since the store's last date (or the last 10 calendar days on first run); a 404 is treated as a weekend/holiday, not a failure — NSE's own calendar is the source of truth. First real run (2026-07-05) pulled 2,431 symbols (all NSE EQ series, not just Nifty 500), 14,403 rows, 2026-06-25 → 2026-07-03.

**Acceptance check, run for real:** bhavcopy closes vs the yfinance store for the same date (2026-07-03), all 500 Nifty 500 symbols — median absolute difference ~2×10⁻⁶%, max ~5×10⁻⁶% (floating-point rounding only), zero symbols over 0.5%. Both sources are unadjusted for that single day (adjustment convention only affects *historical* bars), so this is a clean apples-to-apples check.

**Prices are raw/unadjusted** from both NSE files — same as yfinance without `auto_adjust`. Our own adjustment pipeline: `fetch_corporate_actions()` hits `/api/corporates-corporateActions` (needs a cookie warm-up `GET` to nseindia.com first; that warm-up itself may 403 yet still set the cookies the API call needs, so its status isn't checked). `parse_adjustment_factor(subject)` extracts a multiplicative factor from the free-text `subject` line using two regexes built from **real** NSE text (fetched 2026-07-05, Jan 2024–Jul 2026 window), not guessed formats:
- `"Bonus X:Y"` (X new shares per Y held) → `factor = Y / (X + Y)`
- `"Face Value Split (Sub-Division) - From RsA/- Per Share To RsB/- Per Share"` → `factor = B / A`

Splits/bonuses only — dividends and anything else return `None` and are excluded from adjustment (documented divergence from yfinance's `auto_adjust`, which folds dividends in too). CGCL is a good cross-check: NSE lists *two* separate 2024 actions for it (a 1:1 bonus **and** a 2→1 face-value split), and `0.5 × 0.5 = 0.25` matches the real jump ratio investigated in ROADMAP Item 0 almost exactly. `build_adjustment_factors()` compounds each symbol's factors going backward in time (a bar's cumulative factor is the product of its own action's factor and every *later* action's factor — the same convention `auto_adjust` uses); `apply_adjustments()` must apply actions **latest-ex-date-first**, since an earlier action's `date < ex_date` mask is always a subset of every later action's mask — applying oldest-first would let the later (broader, single-factor) write clobber the earlier (narrower, correctly-larger cumulative-factor) one. Caught and fixed during implementation; regression-tested (`TestAdjustmentCompounding.test_apply_adjustments_ordering`).

**Cross-source consistency check** (`verify.check_cross_source`, folded into `python -m screener.cli verify` automatically): compares overlapping `(symbol, date)` closes between the two stores and WARNs (not FAILs — bhavcopy isn't consumed by any screen yet) above a 0.5% threshold. The very first run (2026-07-05, one overlapping day) found 45/3,000 bars over threshold and described the gap as "constant across dates" — but with only one date per symbol that claim was untestable, not actually verified.

**Evidence-collection gap (2026-07-05 → 2026-07-20).** `bhavcopy-update` is a manual command and was run exactly once (2026-07-05) before this gap was caught — the store sat frozen at 2026-06-25→07-03 for over two weeks while the ROADMAP's "2-week clock" kept counting calendar time as if evidence were accumulating underneath it. Caught 2026-07-20 by checking the store's own file mtime and date range directly rather than trusting the SEQUENCING doc's "clock matured" framing; **the actual cutover verdict was deferred** rather than proceeding on stale, 3-week-old, 6-day evidence — see ROADMAP's SEQUENCING block and Item 3. `bhavcopy-update` was re-run the same day, catching the store up to 2026-07-17 (2,451 symbols, 38,196 rows) in one call (it fetches every missing business day since the store's last date automatically).

**The re-run revealed the true divergence shape, and it's a better story than "constant."** With 16 real trading days now overlapping (7,986 bars), 382 exceed the 0.5% threshold across 39 symbols — but per-symbol, every one of those gaps ranges from ~0% up to some maximum, never a fixed constant; and at the whole-store level the WARN count decays smoothly and monotonically from 39 symbols on the oldest date (06-25) to **zero** on the most recent (07-17). That's the diagnostic signature of yfinance's `auto_adjust` retroactively folding dividends into historical closes while bhavcopy (raw) and our own adjustment pipeline (splits/bonuses only, dividends excluded by design — see above) don't: the further back from a dividend's ex-date, the larger the accumulated gap; right at and after the ex-date, the gap collapses to zero. **Directly confirmed, not just inferred**: cross-referencing `fetch_corporate_actions()` against the 8 largest-divergence symbols found a real NSE dividend ex-date for every single one, each falling exactly where the decay pattern implied it should (UTIAMC ₹40/share, ex-date 07-14, biggest gap 4.05% on 06-25 — 20 days back; TECHM/UNIONBANK/REDINGTON all ex-date 07-03, the very first overlapping day). Not a data-quality problem in either source — the two sources correctly disagreeing on a known, by-design convention difference, now measured with enough real evidence to actually show the shape instead of a single day too thin to tell "constant" from "decaying."

**Implication for the check itself, not yet acted on:** `check_cross_source`'s current metric (raw count of bars over threshold) will keep growing as the window lengthens, purely because dividends keep accumulating — it doesn't distinguish "known dividend decay" from "something new is wrong." A more diagnostic version would cross-reference corporate actions directly, or weight toward the most-recent-date gap (which should sit near zero regardless of window length if nothing new is broken). Flagged for a future pass, not built today — the current WARN-only, non-blocking check is still safe to keep running as-is.

**Risk log.** NSE's bhavcopy CSV format and the corporate-actions API's response shape are both undocumented, third-party surfaces with no changelog — the single most likely way this pipeline breaks is a silent schema change (a renamed/reordered column, a new SERIES value, a subject-line phrasing `parse_adjustment_factor`'s regexes don't match). Mitigation already in place: `fetch_day()` retries with backoff and raises loud (not a silent skip) on anything but a 404; a 404 is deliberately treated as "no trading that day," not an error, so weekends/holidays never trip the alarm; `parse_adjustment_factor()` returns `None` (excluded, not guessed) for any subject line it doesn't recognize, so an unparseable action is dropped from adjustment rather than silently mis-adjusting a price — auditable via the full `fetch_corporate_actions()` record, which keeps every row including the unparsed ones. Not yet built: a dedicated alert on a *format* change specifically (today a format break would surface as a fetch exception or a wave of unadjusted-price jump-bar WARNs in `verify`'s existing smell test, not a purpose-built signal) — acceptable for now given the manual/low-frequency cadence, worth revisiting once `bhavcopy-update` is unattended in cron.

**Delivery % — done 2026-08-28 (ROADMAP Item 22), decoupled from the cutover.** The original plan gated `delivery` behind the primary-source cutover; that turned out to be unnecessary — `delivery_pct` only needs the bhavcopy store to exist (already true, side-by-side), not which store is *primary* for OHLCV. `indicators.compute_panel()`/`build_panels()` gained an optional `delivery` parameter, joined by `(symbol, date)` from `data/bhavcopy_prices.parquet`, always producing `delivery_pct`/`delivery_pct_avg_20` (20-day rolling average, `vol_avg_20`'s construction)/`delivery_ratio` (`vol_ratio`'s construction) — NaN, not absent, where bhavcopy has no coverage (pre-2026-07-20 history, or a universe `bhavcopy-update` hasn't run against), so `compare`/`range` fail closed on it exactly like every other optional field. **No new condition type was built**: `compare`/`range` already handle any registered field generically (validation, evaluation, evidence explainer, and vectorized backtest path all pre-existing), so "high delivery"/"delivery above N%" and "delivery spike" are parser vocabulary emitting ordinary `compare` conditions, not a dedicated `delivery` condition — avoids duplicating machinery that already exists. New preset `accumulation_delivery` (volume_spike 1.5× + delivery_pct ≥ 60%, practitioner-tagged, no fabricated citation). Panel cache `SCHEMA_VERSION` bumped 1→2 for the new columns; the cache's invalidation key also now tracks `data/bhavcopy_prices.parquet`'s own mtime (not just the price store's), so a `bhavcopy-update` run with no price change still invalidates stale delivery data. Live-verified against the real store (86 real matches on `delivery_pct >= 60` as of 2026-08-27 — bhavcopy lags yfinance by exactly one trading day, so `--as-of latest` legitimately shows 0 until the next `bhavcopy-update`, not a bug). The config-flag primary-source cutover itself remains separately gated — see the evidence-collection gap above and ROADMAP Item 2/22.

**`verify` date-continuity check — done 2026-08-31 (ROADMAP Item 24).** Every other `verify` check either looks at the store's edges (freshness, total depth) or per-row validity — none of them test whether the date *sequence* is unbroken in the middle, which is exactly how the v0.20.3 bug (a long `update` lapse silently leaving a mid-series hole) went undetected. `verify.check_date_continuity()` closes that gap: the benchmark series is the reference trading calendar — a single-ticker full 5-year re-fetch on every `update` (`fetch_benchmark`), so unlike the per-symbol price store it never carries `incremental_update`'s own gap risk. For each symbol, a calendar date only "should" have a bar if it falls within that symbol's own `[first bar, last bar]` window (never before a genuine recent listing, never after a delisted symbol's last trade) — computed vectorized via a boolean (date × symbol) matrix, not a per-symbol Python loop. A date missing for more than 5% of eligible symbols simultaneously is a **store-level gap** (FAIL, explicitly named as the v0.20.3 failure class in the message) — a smaller number of scattered single-symbol misses is **per-symbol staleness** (WARN). Live-verified against the real nifty500 store: correctly PASSes the store-wide check while WARNing on 49 isolated cells across 8 symbols, one of which (AEGISLOG, missing 2025-02-01) was hand-traced to a real single-day gap — 2025-02-01 was a special NSE Saturday session for the Union Budget — confirming the check finds genuine data gaps, not false positives from the calendar reference itself. 7 new tests, including a synthetic store-wide mid-series gap (must FAIL, names v0.20.3) and a recent-listing case (must not false-positive on pre-IPO history).

**Known accepted exception: `nse_etf` FAILs this check on 5 historical dates — investigated, not a bug, documented 2026-12-06 (ROADMAP Item 24).** Worst date 2025-10-24: 20 of 27 eligible ETFs missing, including NIFTYBEES and BANKBEES. Confirmed by querying yfinance **directly, live** (not just reading the local store) that Yahoo Finance's own historical record has no 2025-10-24 row for NIFTYBEES at all — while `^NSEI` (the Nifty 50 index itself) traded normally that day with real volume, ruling out an NSE-wide closure. A full from-scratch re-backfill (2026-08-31) did not close the gap, and a re-verify three months later (2026-12-06) shows the identical 5 dates, ruling out a transient fetch glitch on either occasion — this is Yahoo's own data genuinely missing, not recoverable by refetching. The same investigation also found 3 of the originally-curated 36 ETFs (`SETFNIF50`/`SETFNIFBK`/`SETFNN50`, all SBI products) no longer appear in NSE's live listing (`screener/universe.py`'s `NSE_ETF_SYMBOLS` cross-referenced against the live fetch) — a genuine delisting/consolidation, correctly dropped from the universe (36→33) rather than silently carried.

This also surfaces a structural property of the check, not a defect in it: with only 27-36 eligible symbols, `nse_etf`'s 5%-of-symbols store-level threshold is inherently far more sensitive than `nifty500`/`nse_full`'s (500-2,000+ symbols) — the same absolute handful of genuinely-affected names that would be noise-level on a large universe can cross 5% on a small one. The threshold is working as designed; this is what applying one percentage threshold across universes of very different size does. **Decision: document and leave as-is.** The check's threshold and behavior are unchanged — a `nse_etf verify` FAIL naming these same 5 dates (2025-10-24 worst) should be read as this already-confirmed case, not re-investigated from scratch on recurrence.

## 5. Indicator engine

Pure pandas/numpy; every formula lives in `indicators.py` and is auditable. Wilder-style indicators (RSI, ATR, ADX) use `ewm(alpha=1/n)` smoothing, matching standard charting-platform values. EMAs use `span=n, adjust=False` with `min_periods=n` so warm-up rows are NaN rather than misleading — and every condition treats NaN as False.

Daily panel columns: OHLCV; EMA 10/20/50/100/200 each with a 5-bar difference slope; SMA 20/50/150/200 each with a 5-bar difference slope (150 and its slope added in v0.9 for the Minervini "stage 2" template, §12c); RSI(14); ATR(14) and ATR%; ADX/+DI/−DI(14); MACD(12,26,9) line/signal/histogram; Bollinger(20, 2σ) upper/lower/width%; 20-day average volume and volume ratio; turnover in ₹ crore; 252-bar rolling 52-week high/low and percentage distances; rate of change over 5/21/63/126/252 bars (≈ 1 week / 1 month / 1 quarter / 6 months / 12 months); `mom_12_1` — the 12-1 skip-month momentum return from 252 bars ago to 21 bars ago (Jegadeesh & Titman 1993 convention, §12c) — deliberately distinct from `roc_252`, which includes the most recent month.

Weekly panel (computed lazily, only when a screen contains a weekly condition): W-FRI resample of OHLCV; EMA 10/20/40 with 3-week slopes; RSI(14); ROC over 4 and 13 weeks. The in-progress week appears as a partial bar — a deliberate choice so "weekly uptrend" reflects the current state rather than last Friday's, at the cost of the last weekly bar being mutable until Friday's close.

Trend is defined canonically, not left to interpretation. Daily uptrend: close > EMA50 > EMA200 and EMA50 5-bar slope > 0. Weekly uptrend: close > EMA20w > EMA40w and EMA20w 3-week slope > 0. Downtrends are exact mirrors.

## 6. Filter DSL

A screen is `{"logic": "AND"|"OR", "conditions": [...], "as_of": "latest"|ISO-date}`. Validation is strict: unknown condition types, unknown fields, bad operators, and weekly-timeframe use of daily-only fields all raise `DSLValidationError` before any data is touched. Twenty-one condition types:

| Type | Keys (defaults) | Semantics |
|---|---|---|
| `compare` | left, op, right | Field vs field-or-number at the as-of row. |
| `proximity` | target, ref, tolerance_pct, lookback (3) | \|target−ref\|/ref ≤ tol on any bar in the window. |
| `trend` | direction | Canonical trend definition (§5). |
| `support_at_ma` | ma, tolerance_pct (1.5), lookback (3) | See below. |
| `cross` | fast, slow, direction, lookback (3) | Sign change of fast−slow within the window. |
| `volume_spike` | min_ratio | volume / 20-day average ≥ ratio. |
| `range` | field, min and/or max | Inclusive band check. |
| `change` | field, window, op, value_pct | Percent change over window bars. |
| `near_support` | tolerance_pct | Close within tol above nearest swing support (§8). |
| `near_resistance` | tolerance_pct | Close within tol below nearest swing resistance. |
| `breakout_resistance` | lookback (5), buffer_pct (0) | See §8. |
| `rel_strength` | window, op, value_pct | Stock return − Nifty return over window, in pct points. |
| `candle` | pattern, lookback (1) | One of 6 exact candlestick formulas (§9a) within the window. |
| `tight_range` | max_range_pct, bars (10) | N-bar high-low span as % of the window low. |
| `bb_squeeze` | percentile (20), lookback (252) | Bollinger bandwidth vs its own trailing distribution. |
| `flat_base` | bars (20), max_range_pct (12), max_from_52w_high_pct (15) | Tight range near the 52-week high (§9a). |
| `sector` | in (list of exact industry strings) | Stock's Nifty 500 industry classification is one of the given sectors. |
| `rs_percentile` | window (63), basis ("return"), op, value | Stock ranked as a percentile (0–100) across the universe on the as-of date (§6a). `basis="return"`: own window-bar return. `basis="mom_12_1"`: the 12-1 skip-month construction (§12c); `window` is ignored. |
| `sector_rank` | window (63), top **xor** bottom | Stock's sector is among the top/bottom N sectors by equal-weight window-bar momentum (§6a). |
| `gap` | direction, min_gap_pct (2.0), lookback (3) | Open vs the prior bar's close, on any bar within the window. |
| `atr_pct_percentile` | op, value | Stock's ATR% (volatility) ranked as a percentile (0–100) across the universe; 0 = least volatile (§12c). |

`compare`, `range`, `trend`, `change`, and `cross` accept `"timeframe": "weekly"`, which routes evaluation to the weekly panel with its restricted field set.

### 6a. Cross-sectional pre-pass

`rs_percentile`, `sector_rank`, and (v0.9) `atr_pct_percentile` need context beyond a single symbol's panel, so `run_screen` (and webapp's `/api/screen`) compute a **cross-sectional pre-pass** once per screen — not once per symbol — before the per-symbol loop: `cross_section.build_cross_section(panels, universe, as_of, window)` returns a table indexed by symbol with that window's return, its RS percentile, the equal-weight mean return of its sector, the sector's momentum rank (1 = best), the panel's `mom_12_1` value and its percentile (v0.9, §12c), and the panel's `atr_pct` value and its percentile (v0.9, §12c — ranked ascending, so 0 = least volatile in the universe on that date). This is the one structural change Item 2 required: `evaluate_symbol`/`explain_symbol` gained `symbol`, `sector_by_symbol`, and `cross_section` parameters (all optional, default `None`, so every existing call site keeps working unchanged). `atr_pct_percentile` and `mom_12_1`-basis `rs_percentile` share the same window-keyed cache as `rs_percentile`/`sector_rank` even though their ranking doesn't depend on the window value — cheap to compute redundantly, and it lets a screen combining them at the same window reuse one cache entry.

Design points: pure function, in-process cache only keyed by `(id(panels), as_of, window)` — no disk state, cheap enough (single-digit milliseconds over 500 symbols × 5y; measured well under the 5s budget) that a persistent cache isn't worth the invalidation complexity in v1. Thin-history symbols (fewer than `window` bars up to `as_of`) get `ret_pct = NaN` and are excluded from `rank(pct=True)` rather than defaulted to the 0th/100th percentile — pandas keeps NaN as NaN through ranking, so this falls out of the implementation rather than needing a special case. Historical as-of correctness: every value is recomputed from the row at or before `as_of`, never sliced from "latest" — verified by a dedicated look-ahead test (same spirit as the pivot-confirmation test in §8): two symbols whose relative sector performance flips between an early date and today rank in opposite order at each date.

`sector_rank`'s `bottom` (the mirror of `top`, for "laggard" screens) is a controlled extension beyond the two DSL condition shapes literally spec'd for Item 2 — `top`/`bottom` are mutually exclusive, validated the same way `trend`'s up/down and `cross`'s above/below are.

**"Taking support at a moving average"** — the phrase that motivated the whole design — is defined as: within the lookback window, (a) the low touched the MA (came within tolerance, or pierced below it), (b) the close held at or above MA × (1 − tol) on *every* bar of the window, and (c) the latest close is strictly above the MA. Condition (b) is what separates a bounce from a breakdown: a stock that slices through the MA and closes 3% below it has touched the MA but not taken support. Condition (c) requires the bounce to have actually happened, excluding stocks still sitting on the level.

**Tolerance calibration (2026-07-05):** ran `support_50ema_uptrend` across four as-of dates (2026-04-01, 05-01, 06-01, 07-03), 3 matches each. Decision: keep the 1.5% / 3-bar default. Revisit if a larger sample or the near-miss lists suggest it's too tight or too loose in live use.

The `describe()` function renders any validated spec back to plain English; the CLI prints this before every run and `--dry-run` stops there. This is the primary trust mechanism.

## 7. NL parser

Single Anthropic API call (`claude-sonnet-4-6`, temperature default) with a system prompt containing the full schema, the exhaustive allowed-field list, and the canonical vocabulary. Key mappings: uptrend/downtrend → `trend`; "taking support at / bouncing off <MA>" → `support_at_ma` (the user naming an MA distinguishes this from horizontal `near_support`); "near X" → `proximity` tol 2.0; golden/death cross → EMA50/EMA200 cross, lookback 5; volume spike → ratio 1.5, "huge/massive" → 2.5; oversold/overbought → RSI ≤30 / ≥70; "near 52-week high" → distance ≥ −5%; "strong trend" → ADX ≥ 25; "outperforming the Nifty" → `rel_strength` 63-bar > 0; "weekly uptrend" → weekly trend condition; "<sector> stocks"/"in the <sector> sector" → `sector` (common short forms like "IT" or "pharma" map to the exact industry string — see §6a — but only when the prompt's fixed sector list has an unambiguous match); "RS above N" → `rs_percentile` window 63, op ≥; "market leaders"/"top sector" → `sector_rank` top 3; "lagging sector" → `sector_rank` bottom 3. Time words map as 1 week = 5 bars, 1 month = 21, 3 months = 63 (weekly: 4 and 13).

Two traps are encoded explicitly in the prompt. First, "breakout above 52-week high" must **not** compile to `close > high_52w` — the rolling high includes today, so that comparison is nearly unsatisfiable; it maps to `pct_from_52w_high ≥ −0.5` instead. Second, bare "moving average" defaults to EMA; "DMA" or "simple" selects SMA.

Hard parser rules: output raw JSON only; never invent thresholds beyond canonical defaults unless the user states them; AND unless the user says or/either; return `{"error": "..."}` for anything unmappable (fundamentals, news, intraday, or a sector adjective that doesn't clearly match one of the fixed industry strings). Parser output still passes through `dsl.validate()` — the LLM is never trusted to be well-formed.

## 8. Swing support/resistance methodology

Pivot detection uses the fractal method: bar j is a pivot high when its high is the maximum of bars [j−k, j+k], k = 5 (mirror for lows). The final k bars of any window can never confirm a pivot because the right side of the fractal hasn't printed — this is the standard confirmation lag and doubles as the look-ahead guard, verified by a dedicated test.

Levels are built per symbol, per as-of row, from pivots in the trailing 250 bars: pivot prices are sorted and greedily clustered (a price joins the running cluster if within 1.0% of the cluster's last member); each cluster's mean is a candidate level with a touch count; levels with fewer than 2 touches are discarded as noise. Nearest support is the highest surviving level at or below the close; nearest resistance is the lowest above it.

`breakout_resistance` computes levels **as of `lookback` bars ago** (so the breakout move itself cannot create or erase the level being broken), takes the nearest resistance from that vantage point, and requires the current close to exceed it by the optional buffer. This is intentionally conservative; the documented limitation is that very recent consolidations (younger than pivot confirmation + lookback) can't produce breakout signals yet.

Parameter choices (k=5, 250-bar lookback, 1% cluster tolerance, 2-touch minimum) are defensible defaults, not optimised values — they live in `sr.py` constants and are candidates for sensitivity analysis in Phase 3.

## 9a. Pattern definitions

Candlestick and consolidation conditions use these exact formulas (bar j; body = |close−open|, range = high−low, wicks measured from body edges). **Inside bar**: high < previous high AND low > previous low. **NR7**: range is the strict minimum of the last 7 bars. **Bullish engulfing**: previous bar red, current bar green, current open ≤ previous close and current close ≥ previous open (bodies only; wicks ignored). **Bearish engulfing**: exact mirror. **Hammer**: lower wick ≥ 2× body AND upper wick ≤ 30% of range. **Shooting star**: mirror. `candle` conditions accept a lookback (default 1 = latest bar only). **Tight range**: (max high − min low) / min low over N bars ≤ threshold. **BB squeeze**: current Bollinger bandwidth ≤ the given percentile of its own trailing 252-bar distribution (≥60 observations required, else fails closed). **Flat base**: tight range over 20 bars (≤12%) AND close within 15% of the 52-week high — the pre-breakout base structure. These definitions are deliberately strict and singular; trader phrases map to them via the canonical vocabulary or not at all.

A curated preset library (`presets.py`, 26 named screens grouped by intent — trend continuation, breakouts, reversals, relative strength, bearish) exposes ready-made specs via `GET /api/presets` (web dropdown), `screener presets`, and `screener screen --preset <id>`. Every preset is validated at import time, so DSL changes that break a preset fail the test suite immediately. Since v0.9 (§12c), every preset also carries an `evidence` object pointing back to `LITERATURE.md`.

## 9. Evaluator semantics

Conditions are pure functions `(panel, condition, row_index) → bool`. NaN anywhere in a condition's inputs yields False (a stock with insufficient history cannot match — it is never accidentally included). `as_of` resolves to the last row at or before the given date, independently for daily and weekly panels. `logic` applies flat AND/OR across conditions; nested boolean trees are explicitly out of scope for v1 (the parser refuses queries requiring them). The runner applies the liquidity gate, evaluates each symbol, and emits a result row of screening context: close, % vs EMA50, RSI, volume ratio, 1M/3M returns, distance from 52-week high, plus name and industry from the universe file, sorted by 3-month return.

## 10. Testing strategy

Three layers. **Synthetic-series unit tests** (252 passing, incl. 21 in `tests/test_allocate.py` for the allocation engine — risk/sector/capital cap invariants, degenerate cases, method divergence on engineered volatility dispersion, and a regression test for the aggregate-capital-cap bug caught via live testing; 22 in `tests/test_backtest.py` for the screen backtester — engineered-edge-vs-null universes, dedup/entry-convention/baseline/cost arithmetic, bootstrap determinism, the <30-event suppression floor, a JSON-serialization regression test, and vectorizer≡evaluator consistency checks across cheap, expensive-symbol, expensive-cross-sectional, and weekly-timeframe specs; 36 in `tests/test_universes.py` for the universe registry — lookup/error message, path-helper and liquidity-gate defaulting, migration idempotency, per-universe symbol fetch/caching for all three universes (including nse_etf's curated-symbol filtering), and screen-log `universe` field default-on-read; and 13 in `tests/test_evaluator.py` for the webapp selector's list/switch/422 contract, the survivorship-note regression, the sector-data-gap warning (helper-level and live-endpoint), and preset `universes`-tag computation): constructed price paths with known correct answers — an engineered pullback-to-EMA50 must match `support_at_ma` while a breakdown through the same EMA must not; a range-bound series must yield levels at both extremes and match `near_support` while rejecting `near_resistance`; a golden cross is verified at its exact bar; pivots must not exist in the final k bars; relative strength must reject a stock benchmarked against itself; a missing benchmark must raise; a synthetic multi-sector universe with engineered momentum dispersion drives the cross-sectional pre-pass tests, including a dedicated look-ahead test (two sectors whose relative performance flips between an early as-of date and today must rank in opposite order at each date); a v0.9 volatility-dispersion universe (four symbols with identical drift but different intraday range) cleanly separates `atr_pct_percentile` into quartiles, and a skip-month-vs-raw-return universe (a spike confined to the most recent month) proves `mom_12_1`-basis `rs_percentile` ranks differently from `return`-basis on the same data — the entire point of the skip-month construction; each of the 7 new v0.9 presets is checked against an engineered match case and an engineered rejection case, and every preset's `evidence` object is schema-checked (valid `basis`, non-empty `finding`/`caveat`, sources required when `basis="academic"`). **Golden-query suite** (23 fixtures): hand-verified query → expected-DSL pairs, including two mandatory refusals (a P/E query, an unmapped sector name) and 4 new v0.9 fixtures (12-1 momentum, low/high volatility, the full Minervini "stage 2" conjunction). The offline half runs in CI and asserts every fixture still validates as the DSL evolves; the live half (`python -m tests.golden_harness`, needs an API key) scores the actual parser with semantic comparison — defaults filled, conditions sorted — and must be N/N before any parser-prompt change ships. **Live-data sanity checks** (manual, first run): backfill symbol count vs 500; spot-check three symbols' EMA50/RSI against a charting platform; run the flagship query and eyeball charts of the matches. All 7 new v0.9 presets were additionally run against the live 500-symbol store to confirm sane, non-degenerate match counts before shipping.

## 11. Operations runbook

First run: create a Python 3.10+ venv (`python3.12 -m venv .venv && source .venv/bin/activate` — both entry points guard against older interpreters and print this fix), `pip install -r requirements.txt`, set `ANTHROPIC_API_KEY`, `python -m screener.cli backfill` (10–15 min), then `python -m screener.cli verify` — an automated 15-check health report (coverage vs index list, freshness, depth, bar integrity, duplicates, corporate-action smell test via >40% single-day move counts, benchmark presence, RSI/EMA spot checks on a 25-symbol sample, **date continuity against the real NSE trading calendar §4a** (ROADMAP Item 24 — makes a silent mid-series gap from a long `update` lapse permanently detectable, the exact class every other check missed in the 2026-08 incident), the data-layer-v2 cross-source check §4a, screen-log JSONL integrity, and evidence-backup existence/parseability §12k) that exits non-zero on FAIL for pipeline gating; `verify --jumps` lists the exact bars behind the adjustment smell test with split-ratio hints, and `refetch SYMBOL` drops and freshly re-downloads one symbol as the unadjusted-data remedy. Nightly: cron `python -m screener.cli update && python -m screener.cli bhavcopy-update && python -m screener.cli verify && python -m screener.cli backup` after 18:30 IST — `bhavcopy-update` is in the nightly line specifically because a manual-only cadence let the data-layer-v2 side-by-side evidence collection silently lapse for two weeks once already (§4a); periodically sync `data/backups/` off-machine (`rclone`/`rsync`/a cloud-synced folder) since the versioned backup itself is local-only (§12k). Quarterly: refresh the universe and re-backfill to pick up rebalances. Screens: `screen "<text>"`, `--dry-run` to inspect the compiled spec, `--json` to bypass the LLM, `--as-of YYYY-MM-DD` to replay a historical date (CLI parity with the web UI's date picker), `--out file.csv` to export. Backtests: `backtest "<text>"` (or `--preset id` / `--json`) runs the same spec as an event study — `--horizons`, `--cooldown`, `--cost-pct`, `--stride`, `--hypothesis`, `--no-sensitivity` — a readable text report with the survivorship caveat always printed last. `--universe` is accepted on `backfill`/`update`/`verify`/`screen`/`backtest` (§12g) — `nifty500` (default) or `nse_full`; the webapp has an equivalent header dropdown. Failure modes: stale-store error → run update; universe fetch fails → cached list used automatically, manual CSV drop-in as last resort; yfinance thin/missing data for a symbol → excluded by the 60-bar minimum, check the alias problem in §4; parser refusal → the query needs rephrasing within scope, or the concept belongs on the roadmap.


## 12. Web UI and evidence layer

`python -m screener.webapp` serves a single-page interface (FastAPI backend, dependency-free vanilla-JS frontend in `web/index.html`, port 8501) built around full auditability of every screen. The page always shows, together: the original query, the plain-English compiled interpretation, the raw JSON spec (collapsible), the data as-of date and mode, and funnel statistics (universe → liquidity-excluded → evaluated → matched).

**Screen definition** offers three routes: plain-English (LLM parse with mandatory interpretation echo), raw JSON spec, and a grouped **preset dropdown** backed by `presets.py` (§9a) via `GET /api/presets`, which shows each preset's rationale and compiled English before running. An **as-of date picker** replays any historical date; when set, condition evaluation, match metrics, and sparkline windows are all computed at that row (never the latest bar), preserving the reproducibility guarantee for historical screens. Note the survivorship caveat from §4 applies to any historical replay.

The core of the UI is the **evidence trail**, powered by `explain.py`. For every condition on every displayed stock it reports pass/fail plus the observed values behind the decision — e.g. for `support_at_ma`: the date the low touched the MA and the touch distance, the worst close-vs-MA excursion across the window, and the latest close's margin above the MA. Pass/fail is delegated to the same `evaluator.cond_*` functions used by the screen itself, so the explanation can never disagree with the result; `explain.py` only adds observability. Each match card also renders an **evidence sparkline**: an inline SVG of the last 60 bars (up to the as-of row) overlaying exactly the series the spec referenced (EMAs, bands, 52-week levels) and every horizontal level the evidence produced (swing support/resistance, breakout levels) — so verifying a touch or a level does not require leaving the page. A **near-miss** section lists stocks failing exactly one condition with the failing condition marked ✗ — the most useful feedback for tuning tolerances; a toggle button hides/shows it without losing the funnel-stat count. Match cards are capped at `MAX_MATCHES` (100) in the payload — `stats.matched` always reports the true total, so a loose filter's size is never hidden, just not rendered as hundreds of DOM cards; a note above the results explains the cap when it's active. A client-side **CSV export** button downloads the currently-displayed matches (symbol, name, industry, and every snapshot metric) without a dedicated export endpoint, since the data is already in the page.

Every run is appended to `data/screen_log.jsonl` — timestamp, as-of date, full spec, its plain-English description, funnel stats, matched symbols — turning the deterministic-replay guarantee into a browsable history (`GET /api/log`, or `python -m screener.cli log`). Log writes never raise; a failed write cannot break a screen. A **recent screens** panel in the UI fetches this log and lets you replay any past run with one click (restores the spec into the JSON tab and the as-of date), refetching whenever a new screen completes so it never shows stale entries.

Endpoints: `GET /api/status`, `GET /api/health` (§12a), `GET /api/presets`, `GET /api/log`, `POST /api/parse` (text → spec via the LLM; structured error without an API key), `POST /api/screen` (spec → matches + near-misses + sparklines + methodology block). When `data/prices.parquet` is absent the backend boots a labelled synthetic 11-stock demo universe (`demo.py`) with engineered behaviours — including three exemplars whose only purpose is exercising the data-quality flags in §12a — so the UI, API, and evidence layer are fully testable — in CI and by a fresh clone — without market data.

## 12a. Operational robustness (v0.7 Item 6)

**Stale-server fix (P0).** `webapp._load_state()` used to load panels once at process startup and cache them forever — a long-running server would silently keep screening yesterday's data after the nightly `python -m screener.cli update` wrote a fresh `prices.parquet`. It now compares the store's mtime on every call and rebuilds (clearing the cross-sectional pre-pass cache too, since it's keyed by `id(panels)` and a GC-reused id could otherwise serve stale ranks) whenever the file has changed underneath it. Verified with a test that swaps the underlying parquet file mid-session and confirms `as_of` updates without a restart — not just that the code compiles.

**Data-quality flags.** Every match/near-miss now carries a `flags` list computed from signals `verify`'s checks already look for, but scoped to one symbol and surfaced where a user is actually looking: `jump` (a >40% single-day move within the spark window — possible unadjusted split/demerger, "levels may straddle a gap"), `thin_history` (fewer than 250 bars as of the as-of row — long-lookback indicators unreliable), `stale` (the symbol's last bar predates the store's overall latest — possibly suspended/delisted). The UI renders a small `⚠ N data flag(s)` badge with the reasons in a tooltip. `demo.py`'s JUMPY/THINHIST/STALECO exist solely to exercise these; live-tested against the real store too — it correctly flagged a genuine recently-listed Nifty 500 name as `thin_history`.

**Config overrides.** `config.py` loads an optional `data/config_local.toml` at import time, overriding any of a fixed allowlist (`_OVERRIDABLE`): the liquidity gate, staleness window, the four SR pivot/clustering constants (moved from `sr.py` into `config.py` so overrides actually take effect — `sr.py` keeps them as module aliases for compatibility), and the web UI's spark-bar count / match cap. Unknown keys in the file are flagged and ignored, never silently creating an unused setting. `config.config_hash()` — a short hash of every overridable tunable's effective value — is logged with each screen-log entry and shown in the methodology footer, so a screen's result is reproducible together with the config that produced it, not the spec alone. Requires `tomli` on Python <3.11 (stdlib `tomllib` on 3.11+).

**Parser resilience.** `parser.parse_with_assumptions()` retries once, with a corrective instruction, if the LLM's response isn't valid JSON — a prompt-following failure, not a scope refusal. If both attempts fail, or the resulting spec fails `dsl.validate()`, the query and raw output are appended to `data/parse_failures.jsonl` as a vocabulary-improvement backlog; legitimate `{"error": ...}` scope refusals are deliberately *not* logged there, since that's the parser working as intended. The LLM may optionally return a top-level `"assumptions"` list naming any canonical default it filled in because the user gave no explicit number — stripped from the spec before validation, surfaced by `/api/parse` and rendered in the UI as "interpreted with defaults: …". `parser.parse()` remains a thin backward-compatible wrapper returning just the spec.

**`/api/health`.** Cheap JSON for cron/uptime monitoring, cheap enough to curl after every nightly `update`: mode, as-of, store mtime (confirms the P0 fix actually picked up the fresh file), panel count, benchmark presence, log writability, `git describe --always --dirty` as the deployed version, and the config hash.

**Screen-log rotation.** Once `data/screen_log.jsonl` exceeds 5,000 lines, the oldest entries move into `data/screen_log.rotated.jsonl` rather than growing the active file forever or discarding history. `verify.check_screen_log()` validates both files' JSONL integrity together.

**Golden harness in CI.** `.github/workflows/golden-harness.yml` — `workflow_dispatch` only (needs an `ANTHROPIC_API_KEY` repo secret to hit the real API), so a parser-prompt PR can be gated on 19/19 without requiring a local run. The existing `ci.yml` push/PR job remains offline-only.

## 12b. UI depth (v0.7 Item 5) — daily-driver features

**Screen diff ("what changed since last run").** `dsl.spec_hash()` — moved here from what used to be golden_harness-only canonicalisation logic (`dsl.canonicalize_conditions`, now shared by both) — hashes a screen's logic + conditions (defaults filled, sorted, **as_of excluded**: rerunning the same criteria on newer data is still "the same screen"). Every screen-log entry now carries its `spec_hash`; `/api/screen` looks up the most recent prior entry with a matching hash, diffs the matched-symbol sets, and re-explains each dropped symbol against *current* data so the UI shows exactly which condition now fails rather than just that a symbol vanished. Surfaced as a "+N new / −M dropped" badge with an expandable dropped list; new matches get a small NEW tag on their card.

**Full chart modal.** `_referenced_fields`/`_evidence_levels` were factored out of the existing inline-spark builder so a new `_chart_payload` (CHART_BARS=250, full OHLCV) could reuse them without duplicating the overlay logic. `POST /api/chart` fetches one symbol's full window lazily on click — embedding 250 bars per match in every `/api/screen` response would have bloated the main payload for no benefit, since most matches are never opened. The frontend renders hand-rolled SVG candlesticks (no external charting library — the offline-first constraint from §1 stands) with a volume subpane and drag-to-zoom (mouse down/up over the SVG re-renders a narrower `[start,end]` bar range client-side, no server round-trip).

**Watchlist with signal-decay tracking.** `POST /api/watchlist` tags a match: symbol, the as-of date and close *at the moment of tagging*, and the full spec (so what was being checked is part of the record, not just the symbol). `GET /api/watchlist` re-evaluates that same spec against **today's** data for every entry — current close, % move since tag, and `still_holds` (the original conditions, checked now, not just once) — turning a star into a decay tracker rather than a static bookmark. `DELETE /api/watchlist/{id}` rewrites the file without that line (small enough collection that read-modify-write is fine; no need for the log's append-only/rotation treatment).

**Saved custom screens.** `data/user_presets.json`, a mutable list (not JSONL — unlike the screen log, entries get renamed and deleted). Validated identically to the built-in library at save time (`dsl.validate()`, same as `presets.py`'s own import-time check) so a bad spec is rejected on save, never discovered later on run. The frontend merges these into the same `PRESETS` array the built-in dropdown already uses (`id` prefixed `user:` to avoid collisions), so the existing preset-selection code path needed no changes — just a "My screens" optgroup and a small manage-panel for rename/delete.

**Multi-screen dashboard.** `_run_screen(spec)` is the extraction that made this cheap: it's the entire body of what `/api/screen` used to inline, now callable per-preset. `POST /api/screen_batch` runs N built-in-or-saved presets through it and returns just (matched count, top-3 symbols by 3-month return, new-since-last-run) per screen — the existing diff/log machinery just works, since each batch entry is a real screen run in its own right. The UI's checkbox picker builds its list from the same merged `PRESETS` array as the main dropdown.

**Results table ergonomics.** The per-match card renderer (`renderCard`) moved to module scope so a dedicated `renderMatchesSection()` could re-render just the matches list — sorted by a `SORT_CMP` table (return/RSI/price/symbol, asc or desc) and filtered to one industry via sector chips built from the current result set — without a server round-trip. The "Matches (N)…" header is `position: sticky` so it stays visible while scrolling a 100-card list; near-misses are intentionally left unsorted/unfiltered, since they're a secondary, usually-shorter list.

All six were driven live against the real server with a temporary Playwright harness (screenshots + console-error checks), the same discipline as v0.6.2 and the Item 6 robustness work — not just unit-tested.

## 12c. Evidence-based strategy presets (v0.9 Item 9)

**`LITERATURE.md` came first.** Per the roadmap's explicit sequencing, the review document was written before any preset or indicator it justifies — a preset that can't point to a section there doesn't ship as evidence-based. It covers eight price/volume anomaly families (cross-sectional momentum, 52-week-high anchoring, time-series momentum, moving-average rules, volume-confirmed momentum, the low-volatility anomaly, the practitioner Minervini/O'Neil "stage 2" template, and consolidation breakouts), each with the canonical papers, the core finding, India-specific evidence where it exists, and an honest caveat — including, deliberately, the ones that undercut the family's own tradability (momentum crashes, the Sullivan-Timmermann-White data-snooping critique of moving-average rules, survivorship bias in practitioner track records).

**Preset schema extension.** Every preset in `presets.py` (26 total, up from 19) now carries an `evidence` object: `{"basis": "academic"|"practitioner"|"mixed", "sources": [...], "finding": str, "caveat": str}`. `"academic"` requires at least one source (schema-checked in tests); presets with no dedicated academic study say so plainly (`"sources": []`) rather than inventing a citation. `GET /api/presets` surfaces the object; the web UI's preset-description panel shows a small colored basis tag plus the finding and caveat *before* the user runs the screen — the same "confirm the interpretation before trusting it" principle the DSL echo already applies to compiled specs, extended to the evidence behind the screen itself.

**Indicator additions** the new presets' DSL mappings needed (§5): `roc_126`/`roc_252` (6/12-month return), `mom_12_1` (the Jegadeesh-Titman 1993 skip-month construction — return from 252 bars ago to 21 bars ago, so a spike confined to the most recent month cannot masquerade as 12-month momentum), `sma_150` and slope fields for every SMA period (needed for the Minervini template's stacked-moving-average check), and the cross-sectional `atr_pct_percentile` condition (§6a) for the low/high-volatility bucket presets.

**Seven new presets**, each pointing at a specific LITERATURE.md section: `momentum_12_1_leaders` (§1, academic), `near_52w_high_ghw` (§2, academic), `tsmom_regime` (§3, academic), `ma_timing_highvol` (§4, mixed — MA rules restricted to the high-volatility tercile where Han-Yang-Zhou found the effect concentrated), `volume_momentum` (§5, academic), `lowvol_defensive` (§6, academic), and `minervini_stage2` (§7, explicitly practitioner — labeled as such, not dressed up). All 19 pre-existing presets were annotated retroactively rather than left unlabeled; several map only loosely to the eight vetted families (candlestick patterns, sector-rank combinations) and are honestly marked `"practitioner"`/`"mixed"` with a finding stating no dedicated study was reviewed, rather than a fabricated citation.

## 12d. Portfolio allocation engine (v0.10 Item 10)

`screener/allocate.py` turns a ranked list of already-screened symbols + capital + a risk tolerance into integer-share position sizes. It is explicitly framed — in this module's docstring, the API response (`disclaimer` field), and the UI — as a **sizing calculator with documented methodology, not a recommendation engine**: it has no view on which stocks to buy, only on how much of each. Non-goals, deliberate: no mean-variance optimisation (estimation error dominates on small screened subsets — DeMiguel, Garlappi & Uppal 2009), no Kelly criterion (drawdown profile unsuitable for discretionary use), no return forecasts, no auto-execution.

**Three methods**, always computed against the same caller-ranked symbol list (this module never re-ranks — the caller, e.g. the UI's current results sort, decides priority when candidates exceed the caps):
- **`risk`** (default) — fixed-fractional risk sizing (Van Tharp/Turtle-style): per-position risk = capital × risk_pct%, stop distance = 2×ATR(14), shares = floor(risk ÷ stop distance).
- **`inverse_vol`** — naive risk parity: capital weight ∝ 1/ATR% (calmer names get more capital).
- **`equal`** — 1/N. Computed and returned as an always-present `baseline` key alongside whichever method the caller actually requested (unless they requested `equal` itself) — DeMiguel et al found 1/N is the benchmark no optimiser reliably beats out-of-sample on estimated inputs, so it's shown for comparison rather than buried as just another dropdown choice.

**Constraints applied to every method, in this order**: per-position cap (`max_position_pct`, default 15% of capital), sector cap (`sector_cap_pct`, default 30% of capital per industry, enforced by tracking running per-sector deployed value and trimming/excluding later same-sector candidates), and — the aggregate capital cap — a running `capital_deployed` total that trims or excludes later candidates once the sum would exceed the input capital. **This last cap was missing in the first implementation and caught only via live testing against the real 500-symbol store**: nine candidates each individually satisfying the 15% position cap and passing distinct sector caps summed to ₹104,193 against a ₹100,000 input, because `risk` sizes each position independently off the risk budget with no built-in awareness of the running total. Fixed by tracking `capital_deployed` the same way `sector_deployed` already was, with a dedicated regression test (`TestAggregateCapitalCap`, 9 same-drift/distinct-sector symbols) — synthetic tests with only 4 symbols hadn't summed past capital by chance, which is why this shipped past unit tests and was only caught live.

Positions below `min_ticket` (default ₹5,000) or with NaN/non-positive ATR (insufficient history — never sized blind, the same discipline as the rest of the codebase) are excluded with a stated reason, never silently dropped or zero-filled. Each position carries a plain-English `rationale` string in the same evidence-ledger style as screen conditions (e.g. `"risk ₹1,000 ÷ stop distance ₹59.65 = 13 shares = ₹14,424 (14.4%)"`).

**API**: `POST /api/allocate` — `{symbols, capital, method, risk_pct, max_positions, max_position_pct, sector_cap_pct, min_ticket, as_of, spec}` → `{method, capital, positions, excluded, summary, baseline?, disclaimer}`. Logged to `data/allocation_log.jsonl` — a sibling to `screen_log.jsonl` kept as its own file rather than interleaved, since the schemas genuinely differ (a position table, not a matched-symbol list) and `verify.check_screen_log`'s required-keys check would otherwise need to special-case allocation entries; if the caller passes the originating screen's `spec`, its `spec_hash` is logged too, tracing an allocation back to the screen that produced its symbol list.

**UI**: an "💰 allocate" button on the results panel opens a form (capital, a conservative/moderate/aggressive/custom risk-preset selector, method toggle, constraint fields) that sizes the current match list in its existing sort order; results render as a position table plus (for `risk`/`inverse_vol`) the equal-weight baseline table underneath for comparison, an excluded-with-reasons list, the disclaimer, and a CSV export. Resets when a new screen runs, the same discipline as the recent-screens panel.

## 12e. UI professional redesign (v0.11 Item 11) — complete, sidebar shipped 2026-08-28

The monolith split and tokens pass landed first; the persistent-sidebar layout restructure was deferred at the time as the highest-risk, highest-effort remaining piece (touches every panel). It shipped 2026-08-28 (ROADMAP Item 22 §D), deliberately scoped down from that original risk: a **minimal nav strip**, not a touches-every-panel redesign. The 7 buttons that used to sit inline in the query row (recent screens, watchlist, save as my screen, manage my screens, dashboard, cohorts, pairs) now live in a persistent `<nav class="sidebar">` (`web/index.html`), driving the exact same `toggle*()` show/hide panels as before — no new responsive/breakpoint system (the app had none before and still doesn't; that stays a separate, larger effort), no URL routing. `.appshell{display:flex}` wraps `.sidebar` + `.wrap`; `--sidebar-w` is the one new design token, following the file's own "add a token only when none already fit" rule. Active-state highlighting (amber text/border on whichever panel is open) required a real correctness fix along the way, not just new CSS: five `toggle*()` functions previously set `.textContent` directly on the trigger button — under the new markup (an icon `<span>` + label `<span>` inside each nav item) that would have silently destroyed the icon on every toggle, since `.textContent =` replaces all children. Replaced with `classList.toggle("active", opening)`; `resetAll()`'s panel-reset loop updated to match. Nav items are native `<button>` elements, so keyboard Tab/Enter activation needed no `onCardKey` wiring at all — confirmed via a live Playwright script (focus the button, press Enter, assert the panel opened and the active class was set), not assumed from the pattern used elsewhere. All 6 visual-regression baselines regenerated (the page width changed under all of them) and re-verified clean; also manually checked in a real demo-mode browser session, including the widest real view (a 6-match results table with a near-misses section) to rule out overflow at the narrower main-canvas width the sidebar leaves.

Everything else in the roadmap item shipped earlier, in v0.11 itself:

**Monolith split.** `web/index.html` (~960 lines) → `web/index.html` (markup only, ~85 lines), `web/app.css`, `web/app.js` — no build step, no framework, three static files served by three new `@app.get` routes (`/`, `/app.css`, `/app.js`). Pure mechanical extraction verified byte-for-byte non-regressive: screenshots before and after the split are pixel-identical.

**Design tokens.** Every color (already tokens pre-Item-11), spacing, font-size, radius, and state value in `app.css` is now a named custom property, documented in a block at the top of the file. Spacing kept its existing non-4px-multiple values (6px, 9px, etc.) as named tokens rather than force-rounding them — they were deliberate choices (e.g. tight icon-row gaps), not drift, and rounding them would have been an unreviewed visual change disguised as a refactor. Same reasoning for the sans type scale: the roadmap called for "2 sizes," but the existing ~9 distinct sizes carry real, load-bearing hierarchy (eyebrow labels vs. body copy vs. dense table micro-text) across ten-plus UI surfaces — collapsing them would have flattened a working hierarchy for the sake of a round number, so this pass named and centralized the existing scale instead of lossily reducing it. The mono scale did gain one size (12.5/14/16/17px) to give the match symbol its own step between body text and the header. This is a value-preserving refactor: rendered output is byte-for-byte identical to before the tokens pass (verified via screenshot comparison), a deliberate choice over a riskier "consolidate everything to fewer sizes" pass this late in the cycle.

**Accessibility floor.** Contrast: every text/background pair in the palette was computed against WCAG's relative-luminance formula and already clears 4.5:1 (muted-on-bg 5.25, muted-on-panel 4.88, text-on-bg 14.08, amber-on-bg 8.85, pass/fail-on-bg 8.33/5.46) — no color changes were needed. Keyboard path: the two mouse-only clickable `<div>`s (match cards, recent-run rows) and the sector filter chips gained `tabindex="0"`, the correct ARIA role, and a shared `onCardKey()` handler so Enter/Space activate them exactly like a real button; match cards additionally get `aria-expanded`, kept in sync with the open/closed state. The chart modal gained `role="dialog"`/`aria-modal`, moves focus to its close button on open, restores focus to whatever triggered it on close, and closes on Escape via a single document-level keydown listener — none of which existed before. `define → run → expand a match → allocate` is now fully keyboard-operable end to end, verified via a Playwright script driving Tab/Enter/Escape instead of clicks.

**Component polish.** A single reused `#toast` element (`role="status"`, `aria-live="polite"`) gives brief confirmation for actions that previously had no feedback beyond the side effect itself: watchlist add/remove, saving/renaming/deleting a custom screen, CSV export. Deliberately one toast, not a stacking notification center — these are quick confirmations, not a log.

**Print/report mode.** An `@media print` block redefines the token palette's color variables to a light, ink-on-paper scheme rather than overriding component selectors individually — every component that already draws from `var(--text)`/`var(--panel)`/etc. adapts for free, which is the direct payoff of having done the tokens pass first. Interactive-only chrome (buttons, tabs, dropdowns, toasts, side panels) is hidden; match cards force their evidence body open so a printed/PDF'd page shows the full audit trail, not just headlines. Triggered by a "🖨 print report" button (`window.print()`) or the browser's native print command.

**Visual regression baseline.** `web/visual/` — a self-contained `@playwright/test` project (its own `package.json`, gitignored `node_modules`), separate from the Python test suite the same way `tests.golden_harness` is separate: it needs a live server, so it's not wired into automatic CI. Six committed baseline screenshots (`define`, `results`, `modal`, `dashboard`, `allocate`, `watchlist`) compare future UI changes via `npx playwright test` (`npm run update` regenerates them after an intentional change). Baselines must be generated against **deterministic demo data**, not a real store that changes every trading day — a new `SCREENER_FORCE_DEMO=1` environment variable (checked in `webapp._demo_forced()`) boots demo mode regardless of a local `prices.parquet`, exactly for this purpose. Verified idempotent: two consecutive `npm test` runs against the same running server both pass with zero diff.

## 12f. Screen backtester (v0.12 Item 14) — event-study engine

`screener/backtest.py` answers: for any DSL spec, what happened after this signal fired historically, versus just holding the universe on the same dates? It is explicitly an **edge detector for filters, not a portfolio simulator** — no position sizing, no compounding, no stops, no execution modelling (that's `allocate.py`'s job, applied once a screen has earned some trust here).

**Locked methodology.** Event = signal True at bar t AND no event for that symbol in the prior `cooldown` bars (default 20) — de-dupes "signal stays true for a week" into one event, not near-duplicate samples. Entry at **open[t+1]** (bar-t close is where the signal fires; a close-t entry would be look-ahead); forward return at horizon h = close[t+h] / open[t+1] − 1. An event within h bars of its panel's end is excluded from *that horizon only*, never NaN-polluted into the stats for the others. Baseline is the same-date equal-weight mean forward return across all liquidity-passing universe symbols — the part most home-built backtests get wrong, since it controls for the market regime on the signal date rather than comparing to an unconditional long-run average. Costs: gross and net (net = gross − a configurable round-trip %, default 0.30) always shown side by side. Statistics: per-horizon count/mean/median/hit-rate/p5/p95/worst-5%-mean on the excess distribution, a date-level block bootstrap (seeded, reproducible) on the event-date portfolio series — never pooled-event t-stats, since same-date events across symbols are cross-correlated — and an outright "insufficient events" suppression below 30 valid events at a horizon. An optional free-text `hypothesis` is logged with every run (multiple-testing is the real killer; writing the expectation down before seeing the answer is the cheapest available discipline). A survivorship caveat string is attached to every result, unconditionally — the current-constituent universe flatters dip-buying/mean-reversion setups, since names that didn't survive to today aren't in it to drag the average down.

**Vectorized signal path.** Per-condition vectorizers (`_vec_*` functions in backtest.py) reproduce every cheap evaluator condition (compare/range/change/trend/cross/proximity/support_at_ma/volume_spike/gap/tight_range/flat_base/candle/rel_strength/sector, plus weekly-timeframe variants via an as-of expansion) as whole-panel pandas boolean Series, built to match `evaluator.py`'s per-bar semantics exactly (including edge cases like `support_at_ma`'s NaN-in-window override). The expensive set — `near_support`, `near_resistance`, `breakout_resistance`, `bb_squeeze` (all O(lookback) pivot/percentile work per call) and the cross-sectional `rs_percentile`/`sector_rank`/`atr_pct_percentile` (each needing a universe-wide rank rebuild) — instead sample the *existing* per-bar evaluator functions on a `stride`-bar date grid and forward-fill between samples, an explicit, documented approximation rather than a silent one.

**Acceptance test, not a runtime guarantee.** `verify_vectorizer_consistency()` samples random (symbol, date) pairs and asserts the vectorized signal matches `evaluate_symbol()` exactly. For cheap-only specs this holds at every date, so the test samples freely. For specs touching an expensive type, exactness is only guaranteed *at the stride-grid dates themselves* (the cross-sectional path literally reuses `cross_section.build_cross_section()`'s own cache at those dates, so it's the same computation twice by construction) — so the test restricts its sample to grid-aligned dates for those specs, testing the guarantee actually made rather than a stronger one nobody promised.

**Perf reality vs. the original plan.** The spec's example stride (5 bars) was measured against the real 500-symbol/5-year store before shipping: `near_support`/`breakout_resistance`/`bb_squeeze` at stride=5 took roughly 6-15 minutes for a *single* condition — well past any reasonable "<3min" budget. `stride=20` (~1 trading month between samples) measured at ~25-90s per expensive condition type and ~30-40s for a cross-sectional one, comfortably inside budget, and became the shipped default rather than the originally-planned 5 — documented here rather than silently kept at a number that didn't hold up. A cheap-conditions-only spec runs in ~13-19s regardless of stride. The auto-detected one-at-a-time **sensitivity grid** (perturbs each numeric threshold ±2 steps, verdict "robust across range" vs. "edge concentrated at one value — treat as curve-fit") fully reruns the signal path per variant, so it costs roughly (1 + 4×n_params)× the core runtime — for a spec with one sensitivity-eligible parameter and an expensive condition type, that can mean several minutes; it's exposed as an independent UI/API/CLI toggle (`sensitivity: bool`) for exactly that reason, not forced on.

**Cross-sectional history, simplified from the original plan.** Rather than a new vectorized date-indexed rank rebuild in `cross_section.py`, the shipped implementation calls the *existing* single-date `build_cross_section()` once per stride-grid date (not once per bar, and not a new code path) and forward-fills between samples the same way the per-symbol expensive types do. Measured fast enough in practice that the heavier rewrite wasn't needed; worth revisiting only if a future spec combines multiple distinct cross-sectional windows and this becomes the bottleneck.

**Two bugs found via live testing, fixed before shipping.** (1) The very first real `/api/backtest` call 500'd: `json.dumps()` rejects a raw Python `nan`, which a horizon-truncated event's row legitimately contains — fixed with an explicit NaN→`None` pass over the events table (`_events_to_records`) before it leaves `backtest_spec`. (2) This item's own test suite — which builds and discards many short-lived synthetic `panels` dicts — started intermittently corrupting *unrelated* preset tests elsewhere in the same pytest run. Root cause: `cross_section.py`'s in-process cache keyed on `id(panels)` alone, a risk its own docstring already named ("a GC-reused id could otherwise serve stale ranks indefinitely") but that no prior test suite had exercised heavily enough to trigger. Fixed by adding `frozenset(panels)` (the symbol set) to the cache key, with a regression test that plants a stale entry under a real id() with a different symbol set and confirms the genuine computation wins rather than the stale hit.

**API + UI + CLI.** `POST /api/backtest` — `{spec, horizons, cooldown, cost_pct, min_turnover_cr, stride, min_events, hypothesis, sensitivity}` → per-horizon stats, the per-event table, an event timeline, the sensitivity grid, and the survivorship note; logged to a new `data/backtest_log.jsonl` (spec hash + params + hypothesis + per-horizon summary — not the full per-event table, which alone can run to thousands of rows). The UI's "🧪 backtest" panel (opened from the results view, same pattern as "💰 allocate") replays the current spec: a form for all the run parameters, per-horizon tables (gross/net excess, hit rate, p5/p95, worst-5%, the bootstrap CI), an excess-return histogram vs. baseline, an events-per-month bar chart ("a signal that stopped firing is a finding"), the sensitivity table with its verdict line, the survivorship banner, and a CSV export of the per-event table. `python -m screener.cli backtest "<query>" [--preset id] [--json] [--horizons ...] [--cooldown N] [--cost-pct X] [--stride N] [--hypothesis "..."] [--no-sensitivity]` gives the same engine a readable text report. All three verified live against the real 500-symbol store; the UI additionally verified via Playwright (zero console errors, correct rendering with the sensitivity grid on and off, print-mode visibility).

**Deferred, not struck**: closing the loop by adding each of the 26 existing presets' own backtest summary to its `evidence` object. This is a distinct, sizeable follow-up (running and curating 26 backtests, settling on consistent robust/fragile wording) rather than a natural extension of shipping the engine — revisit as its own scoped effort.

## 12g. Universe registry (v0.13 Item 15 Phase A)

`screener/universes.py` turns "which symbols, which price store, which benchmark" into a config entry instead of hardcoded paths scattered through `config.py`, `data_ingest.py`, `universe.py`, `cli.py`, and `webapp.py`. ROADMAP Item 15 (equity depth track, v0.13) landed in three slices, all 2026-07-10 except the first: a foundation refactor (2026-07-09, zero behaviour change, `nifty500` only, full details of that slice below), onboarding a real second universe (`nse_full`), and a same-day follow-ups batch (`nse_etf`, the sector-data-gap warning, preset `universes` tags) once the post-v0.13.0 sequencing note flagged it as unblocked. Multi-asset phases (FX, crypto) were separately descoped 2026-07-07 in the same ROADMAP item: equity only, other asset classes get their own engines later rather than a shared field-mask/calendar abstraction.

**Registry.** `Universe` is a frozen dataclass: `{id, name, benchmark_ticker, liquidity_gate_cr, survivorship_note}`. `nifty500` (₹0.5cr gate), `nse_full` (all 2,047 NSE EQ-series symbols per NSE's own equity listing — vs. nifty500's index-membership list — ₹2cr gate: a much longer tail of thin names needs a stricter floor), and `nse_etf` (36 curated broad domestic equity-index ETFs — ₹0.1cr gate: ETF unit turnover runs lower than growth-stock turnover even for large, legitimate funds). `liquidity_gate_cr` is the first field that earned its place once a second universe genuinely needed to differ on it — during the foundation slice, with only one universe registered, `Universe` deliberately had no such field (`config.MIN_MEDIAN_TURNOVER_CR` stayed global). `sector_enabled` is still not a field: NSE's raw equity/ETF listings carry no sector/industry classification at all (that's an index-methodology concept the Nifty 500 CSV has and the others don't), so `industry` is left empty for nse_full/nse_etf and `sector`/`sector_rank` conditions simply find nothing to match — the existing NaN-industry handling already degrades gracefully, now paired with a loud warning (below) so that's not a silent zero.

**Symbol-list fetch, dispatched per universe.** `universe.py`'s `fetch_universe()` dispatches to a per-`universe_id` fetcher (`_FETCHERS` dict) rather than one hardcoded format: `_fetch_nifty500` (unchanged) parses the Nifty 500 index CSV (symbol/company_name/industry); `_fetch_nse_full` parses NSE's `EQUITY_L.csv` full listing (symbol/name only, filtered to `SERIES == "EQ"`, same convention `bhavcopy.py` already used); `_fetch_nse_etf` fetches NSE's `eq_etfseclist.csv` live for current metadata but filters to `NSE_ETF_SYMBOLS`, a **curated, hand-verified** frozenset of 36 tickers — not auto-classified from the live file's `Underlying` column, which mixes fund names into what should be index names for a large share of its ~330 rows (checked live before deciding this; too inconsistent to keyword-classify reliably). Each curated symbol was cross-checked against a live fetch and confirmed to track a well-known broad domestic index (Nifty 50/100/Next 50/Bank/PSU Bank/IT/Infra/Midcap150/Healthcare, or Sensex); gold/silver/commodity/debt/international-index/money-market ETFs are excluded by construction, not by a filter that could leak. All three fetchers share the same fetch-live-else-fall-back-to-cache resilience.

**Per-universe storage.** Every universe gets `data/{universe_id}/{prices.parquet, universe.csv, benchmark.parquet}`. `config.py` gained `price_store()`/`universe_file()`/`benchmark_store()`/`liquidity_gate_cr()` functions, each taking an optional `universe_id` (default `universes.DEFAULT_UNIVERSE`). For the default universe specifically, each function returns the corresponding module-level attribute/constant (`config.PRICE_STORE`, `config.MIN_MEDIAN_TURNOVER_CR`, etc.) rather than recomputing — this is why those attributes still exist as plain values rather than being replaced outright: several existing tests do `monkeypatch.setattr(config, "PRICE_STORE", ...)`, and `config_local.toml`'s `MIN_MEDIAN_TURNOVER_CR` override must keep working for nifty500 specifically; this indirection keeps both working unchanged while nse_full gets its own fixed registry value.

**Migration.** Before this item, the one (implicit) universe's files sat flat in `data/` — `prices.parquet`, `nifty500.csv`, `benchmark.parquet`. `config._migrate_legacy_nifty500_layout()` runs once at import time: if the legacy flat files exist and the new per-universe location doesn't, it moves them (`Path.rename`, atomic on POSIX) and prints a one-line notice to stderr; otherwise it's a no-op. Verified on the real dev-machine store — confirmed the actual 500-symbol files moved into `data/nifty500/` correctly, and that CLI screens and the webapp produced identical results (same match counts, same `as_of`, `panel_count: 500`) before and after.

**The real nse_full backfill.** `python -m screener.cli backfill --universe nse_full` ran the actual ~2,047-symbol yfinance backfill live: 2,065,698 rows, 2021-07-12 → 2026-07-10, in ~15 minutes — comfortably under the 30-60 minute estimate made before checking (the bhavcopy store, the original plan's intended nse_full source, turned out to have only 7 days of history since side-by-side collection had just started, nowhere near the 5 years indicators need; reusing the existing yfinance pipeline with a bigger symbol list sidestepped needing a new bulk-historical-backfill mechanism entirely, and inherits yfinance's `auto_adjust` correctness rather than needing bhavcopy's separate corporate-action adjustment pipeline exercised at 4x scale).

**Memory gate — measured, passes, no rearchitecture needed.** With nifty500 and nse_full's panels resident simultaneously in one process (500 + 1,956 — 91 of nse_full's 2,047 symbols dropped by the existing 60-bar-minimum-history filter, same as any thin-history name), peak RSS was 782 MB, comfortably under the 4 GB target; nse_etf's 36 symbols add a negligible amount on top. The on-demand/LRU panel-build fallback the ROADMAP spec allowed for turned out to be unnecessary — the simple "keep everything resident" architecture nifty500 already used just works at this scale.

**Sector-data-gap warning.** `evaluator.sector_data_gap_warning(screen, universe)` returns `None` if the spec doesn't use a `sector`/`sector_rank` condition, or the universe's `industry` column has any non-null value; otherwise a warning string explaining that the condition can never match on this universe, not because nothing currently qualifies. Wired into `/api/screen` and `/api/backtest` responses as a `warnings: list[str]` field (rendered as a caveat banner in the UI, reusing the `.evcaveat` style survivorship notes already use) and into both `cmd_screen`/`cmd_backtest` CLI commands (printed before the run). Live-verified: a `sector_rank` screen against the real `nse_full` store now prints the warning and an honest "0 matches" instead of a silent, confusing zero.

**Preset `universes` tags.** Computed in `presets.py` at import time from each preset's own spec — `any(c["type"] in evaluator.SECTOR_DEPENDENT_TYPES for c in spec["conditions"])` — rather than hand-maintained per preset, so a newly-added preset is tagged correctly automatically without anyone remembering to set a field. Today: `sector_leader_pullback` and `lagging_sector_bounce` (the only two presets using `sector_rank`) are tagged `["nifty500"]`; the other 24 are tagged for every registered universe. `GET /api/presets` exposes the field; the UI's `rebuildPresetDropdown()` filters visible options against a global `ACTIVE_UNIVERSE_ID` (set from `/api/status`, updated on every universe switch) — live-verified via Playwright: the two sector presets disappear from the dropdown on `nse_full`/`nse_etf` and reappear on switching back to `nifty500`.

**Webapp universe selector.** `GET /api/universes` (registered universes + which is active) and `POST /api/universe` (switches a single process-wide active universe, stored in a module-level `_ACTIVE_UNIVERSE`). Deliberately process-wide rather than a per-request field on every endpoint: this is a local, single-user tool, not a multi-tenant service, so "which universe is the UI currently showing" is one selection, not something that needs threading through every request body. Every endpoint already read through `_load_state(universe_id)` from the foundation slice, so switching the 8 call sites from `_load_state()` to `_load_state(_ACTIVE_UNIVERSE)` was the entire plumbing change. UI: a header `<select>`, populated from `/api/universes`, hidden via `loadUniverses()` when fewer than 2 universes are registered (dead UI otherwise). Switching resets any in-progress screen/allocation/backtest (a prior universe's results don't apply to the new one) and shows an honest busy message — the first load of a not-yet-cached universe in a server session has a real cost (nse_full: ~165s cold, confirmed live), cached instantly after that (also confirmed live: repeat switches between already-loaded universes complete in well under 100ms).

**Bug found via live testing, fixed before shipping.** The very first nse_full backtest printed `backtest.py`'s hardcoded, nifty500-worded survivorship caveat ("Nifty 500 constituent list…") regardless of which universe was actually active — simply wrong for a 2,047-symbol universe with even heavier churn than the index. Fixed by adding a `survivorship_note: str | None = None` parameter to `backtest_spec()` (defaults to the existing module constant for backward compatibility; CLI and the webapp backtest endpoint both now pass `universes.get(universe_id).survivorship_note` explicitly). A regression test asserts the webapp's backtest response carries nse_full's own wording, not nifty500's, when nse_full is the active universe.

**Explicitly not done**: the fuller original registry schema (`symbol_source` as a stored callable rather than `universe.py`'s internal `_FETCHERS` dispatch dict) — no concrete need for it yet with three fetchers living happily as plain functions.

**Verification.** 40 new tests total across the three slices (`tests/test_universes.py`: registry lookup/errors, path-helper and liquidity-gate defaulting (including that nifty500's `config_local.toml` override still works), migration idempotency, per-universe symbol fetch for all three universes — nse_full's EQ-series filtering and nse_etf's curated-symbol filtering both mocked, both universes' cache-fallback-on-network-failure paths tested directly — and CLI `--universe` acceptance/rejection for all three ids; `tests/test_evaluator.py`: `TestUniverseEndpoints` (the webapp selector's list/switch/422 contract and the survivorship-note regression, pointed at a `tmp_path` so it doesn't depend on nse_full's now-real data on this dev machine), `TestSectorDataGapWarning`/`TestSectorDataGapWarningEndpoints` (the warning helper plus live `/api/screen`/`/api/backtest` integration against a monkeypatched no-industry demo universe), and two preset-tagging tests). Full suite (252 tests) green throughout. Live-verified end to end via Playwright and the CLI at every stage: nse_full screen/backtest/switch, nse_etf screen/backtest (36 symbols, 11 matched on a trend spec, backfilled in under a minute), the sector-data-gap warning against the real nse_full store, and the preset dropdown filtering itself correctly across all three universes — zero console errors throughout.

## 12h. Cohort tracker (v0.14 Item 16) — walk-forward out-of-sample filter validation

`screener/cohorts.py` answers the question the backtester structurally cannot: does this filter's edge hold up on names nobody hand-picked, followed forward in real time, with the ones that go bad NOT quietly excluded? It is the out-of-sample complement to §12f's in-sample event study — a cohort freezes a set of matches (or a sized allocation) at signal time and tracks them forward at the *exact same* horizons/baseline/entry convention as the backtester, so IS and OOS numbers for the same spec are directly comparable. Like the backtester, this is a **filter validator, not a trade tracker**: no fills, no partial exits, no P&L accounting.

**Dates frozen, never prices.** A cohort record stores `entry_date` (a string) and nothing price-derived until a milestone freezes; returns are recomputed from the live store on every read until frozen. This makes cohort returns automatically invariant to a retroactive split/bonus adjustment rewriting the store's history — percentage returns are scale-invariant by construction, verified by a dedicated test that halves an entire synthetic price series and asserts the recomputed return is unchanged, not just asserted by inspection.

**Entry convention, reverse-engineered to match the backtester exactly.** `entry_date` is the first trading day after the cohort was created (`_next_trading_day`, using the union of dates across the cohort's own symbols). The day *before* `entry_date` plays the backtester's signal-bar `t`; `_signal_row()` finds that row by searching a symbol's own panel for `entry_date` and stepping back one, so `backtest.py`'s h-bar-counting convention (`close[t+h] / open[t+1] - 1`) applies unchanged. Day-0 is `pending`: no returns, ever, until the entry bar actually exists in the store — a cohort created "today" stays pending until `refresh_cohort()` runs again after tomorrow's bar lands, exactly mirroring how a real signal can't be acted on until the next session opens.

**Milestone freezing vs. the live "current" view.** At 5/20/60 bars post-entry (`HORIZONS`, counted the same way the backtester counts h), per-symbol and cohort-aggregate returns compute once and freeze permanently into the record (`_aggregate_milestone`) — gross, net (at the universe's default cost), the baseline value looked up for that exact signal date, and excess (gross and net). A live, never-frozen "current" mark-to-market view (`current_snapshot`) is separately available for the active-cohorts list, using each symbol's latest close as an undated exit; it is recomputed on every read and never persisted, so it keeps drifting for as long as a cohort has an entry date. At 60 bars, status moves to `completed` — still fully present in scorecards, never archived out.

**Baseline parity — a shared function, not a second implementation.** `backtest.compute_baseline(panels, symbols, horizons, min_turnover_cr)` was factored out of `backtest_spec()`'s own inline baseline computation specifically for this item: same-date equal-weight mean forward return across all liquidity-passing universe symbols, indexed by date, per horizon. Both the backtester and the cohort tracker call this one function — a dedicated "baseline parity" test asserts the cohort's baseline lookup for an engineered date matches `backtest_spec()`'s own baseline for the same synthetic universe exactly, closing off the risk of the two engines silently drifting apart on their most important shared number. (`backtest.py` also gained two other renames as part of this refactor, `_fwd_return_series`→`fwd_return_series` and `_liquidity_series`→`liquidity_series` and `_common_dates`→`common_dates`, all made public because the cohort tracker needed them directly — no behavior change, all call sites updated.)

**Symbol lifecycle — the whole point of the tool.** `_milestone_reached()` checks "has horizon h elapsed" against the *full universe's shared date calendar* (`backtest.common_dates(panels)`), not any one symbol's own panel — this is what lets `_symbol_return()` correctly distinguish "this symbol delisted/got suspended early" (its own panel doesn't reach that far even though the cohort as a whole has aged enough — flagged `stale`, last available close carries forward as the exit price) from "the cohort just hasn't aged that far yet" (returns `None`, not a stale flag). A stale symbol is never dropped from the aggregate; the backtester's survivorship bias comes from exactly this kind of quiet exclusion, and avoiding it is this tool's entire reason for existing over just re-running the backtester more often.

**Weight normalization.** `weights_from_symbols()` gives equal weight ("track these matches"); `weights_from_positions()` derives weight from each position's share of the *tracked* capital — the sum of the positions themselves, not the original allocation's input capital, so undeployed cash doesn't dilute the measured return. Both paths always sum to 1.0, so equal- and allocation-weighted cohorts aggregate through the identical weighted-mean code path.

**Scorecard — small-N honesty.** `scorecard(universe_id, spec_hash, ...)` aggregates every cohort sharing a spec_hash into per-horizon OOS stats (mean/median/hit-rate on excess net), and looks up the most recent logged backtest for the same spec_hash as its IS comparison — filtered on **both** `spec_hash` *and* `universe`, not spec_hash alone, since the same DSL spec can legitimately run against more than one registered universe and pairing an nse_full cohort with a nifty500 backtest would silently compare apples to oranges. (This surfaced a real gap: the backtest log had no `universe` field before this item — added to `_log_backtest()`'s logged entry and to the CLI's own `backtest` command, with a regression test confirming the field is populated for the default universe.) Below 20 total tracked names at a horizon, the mean is suppressed as "insufficient sample" rather than printed with false confidence — the same evidence-accumulation-not-hypothesis-testing posture the backtester's own <30-event floor takes (§12f).

**Storage — full-rewrite JSONL, not append-only.** `data/{universe}/cohorts.jsonl` is read-all/mutate/write-all on every change (`_load_all`/`_save_all`), unlike the codebase's other append-only logs (screen/allocation/backtest), because a cohort record has a genuine mutable lifecycle (pending → active → completed, with milestones filling in over calendar time) rather than being a one-shot event.

**Lazy refresh — "viewing is refreshing," no cron state.** There is no scheduled job for cohort milestones. `list_cohorts()`/`get_cohort()` call `refresh_cohort()` on every read, which resolves a pending cohort's entry date, freezes any newly-reached milestone, and persists the change if anything moved — exactly the ROADMAP spec's explicit "no cron state" requirement. `create_cohort()` accepts an optional `created_ts` override purely for tests, letting a synthetic cohort be backdated 60+ trading days without waiting two real months for milestones to become reachable.

**Two real bugs found while building this, fixed before shipping.** (1) `tests/test_evaluator.py` posts to `/api/screen` in roughly 17 places across many test classes; `_run_screen()` unconditionally logs every screen to `webapp.LOG_FILE`, and most of those call sites had no isolation fixture — every test-suite run was silently appending demo-symbol entries to the real `data/screen_log.jsonl` (over a thousand contaminating lines had accumulated there before this was caught). Fixed with a new `_isolate_webapp_log_files` autouse fixture in `tests/conftest.py` that monkeypatches all six of `webapp.py`'s module-level log/store path constants (`LOG_FILE`, `ROTATED_LOG_FILE`, `ALLOCATION_LOG_FILE`, `BACKTEST_LOG_FILE`, `WATCHLIST_FILE`, `USER_PRESETS_FILE` — all bound once at import time from `config.DATA_DIR`, which is *why* a test-local `monkeypatch.setattr(config, "DATA_DIR", tmp_path)` alone was never enough to redirect them) to a per-test `tmp_path`, closing every exposure point at once rather than patching call sites one at a time; verified byte-identical `data/screen_log.jsonl` before and after a full suite run. (2) `cli.py`'s own `screen` command never wrote to `LOG_FILE` at all (only the webapp route did) — meaning `cohort create --from-last-screen`, built as part of this same item, was silently broken for CLI-only workflows despite its own error message promising it would work after `screen`. Fixed by having `cmd_screen` call the same `webapp._log_run()` webapp screens already use, so CLI and web-UI screens share one history and either surface can seed a cohort from the other's run.

**API + UI + CLI.** `POST /api/cohorts` (`{spec, symbols|positions, method, notes}` — exactly one of `symbols`/`positions`), `GET /api/cohorts[?spec_hash]`, `GET /api/cohorts/{id}` (each response gets a fresh `current` field attached, never stored), `GET /api/scorecard/{spec_hash}`. The UI's results view gained a "📈 track these matches" button (tracks the full match set — the ROADMAP spec's own named fallback to a per-row checkbox subset, chosen since the results view has no existing multi-select affordance to hang a subset picker off) and the allocate panel gained "📈 track this portfolio" (weights derived from each position's sized value); a new "📈 cohorts" panel (same collapsible-panel pattern as dashboard/watchlist) shows an active-cohorts list (age, current net, next milestone due), a cohort detail view (per-symbol weight/milestone/current table; clicking a symbol opens the existing full-chart modal with a dashed entry-date marker line rather than a second small-sparkline renderer, added as an `entryDate` parameter to `openChart()`/`renderChart()`), and a scorecard view (IS vs. OOS per horizon, the survivorship-free note). `python -m screener.cli cohort create --from-last-screen|--symbols ... [--preset]|[--json] [--notes]`, `cohort list`, `cohort show <id>`, and a top-level `scorecard <spec_hash|preset>` command give the same engine a readable text report.

**Deletion — two-tier, with a survivorship guard**, added post-ship (not in the original locked spec, which covered creation/tracking but never addressed removing one). The first cut was a plain hard delete for every cohort; revised almost immediately once it was obvious that hard-deleting a *forward* cohort past its entry bar is exactly the bias this whole tracker exists to prevent — a losing cohort could be quietly erased to flatter a filter's live record, the same "dropping losers" move that makes the backtester's own current-constituents universe survivorship-flattered (§12h). So `cohorts.delete_cohort(universe_id, cohort_id, reason=None)` now branches on evidence value: **replay cohorts and pending forward cohorts hard-delete** (no OOS value at stake — a replay date was chosen with hindsight, a pending cohort has no entry bar yet); **forward cohorts at or past entry are tombstoned instead** — `status` flips to `STATUS_DELETED`, the record is kept (never removed from the file), hidden from every list/detail view (`list_cohorts()` filters it out; `refresh_cohort()` returns early for it, so a tombstone never advances), but counted on the spec's scorecard via `deleted_forward_summary()` (`{"count": int, "reasons": [str]}`, attached to `scorecard()`'s response) — a non-empty `reason` is required to tombstone, returned as a 400 (`{"removed": false, "tombstoned": false, "error": str}`) if missing. `DELETE /api/cohorts/{id}?reason=...`, `cohort delete <id> --reason "..."` on the CLI, and the UI's delete button now branches the same way: a plain `confirm()` for the hard tier, a `prompt()` collecting the required reason for the tombstone tier (rejected client-side if left blank). Live-verified all four paths (CLI reason-required refusal, CLI tombstone + scorecard census, API 400 without a reason, API tombstone + 404-on-read, UI confirm-vs-prompt branching by `mode`/`status`) against temporarily-created real cohorts, cleaned up after.

**Verification.** 22 new tests in `tests/test_cohorts.py` (exceeds the ROADMAP's ≥14 target) covering creation/validation, both weight schemes, the pending→active→completed lifecycle, milestone freezing and its immutability once frozen, the adjustment-invariance (halved-series) test, baseline parity against `backtest_spec()`, stale-symbol handling, weighted aggregation, and scorecard small-N suppression plus its universe-qualified IS join; 8 more in `tests/test_evaluator.py`'s `TestCohortEndpoints` cover the API surface end to end; 4 more (`TestDeleteCohort`) plus 2 API tests cover deletion, including universe-scoping. Full suite (319 tests) green. Live-verified against the real 500/2,047-symbol stores: CLI `screen`→`cohort create --from-last-screen`→`cohort list`→`cohort show` round-tripped with real matched symbols (not synthetic data); the webapp API exercised directly against a running server (create from symbols, list, get, scorecard); the UI driven end to end via Playwright with zero console errors — track-matches button state, the cohorts list/detail/scorecard views, and the entry-marker chart (confirmed against a temporarily-backdated real cohort, deleted after) all rendered correctly. Cohorts seeded from all four named presets (`support_50ema_uptrend`, `momentum_12_1_leaders`, `minervini_stage2`, `flat_base_52w`) on both `nifty500` and `nse_full` per the ROADMAP sequencing plan, so early milestones mature ahead of the bhavcopy cutover.

## 12i. Cohort replay & performance engine (v0.15 Item 17) — in-sample cohort testing

`screener/cohort_perf.py` extends §12h's cohort tracker along two axes: a cohort can now be created as of any historical date instead of only "starting now" (**replay** mode), and every cohort — replay or forward — gets a full performance panel over an arbitrary window, not just the fixed 5/20/60-bar milestones. Both are additions to the Item-16 record and its baseline/entry-convention machinery, not a fork: `cohorts.py` gained a `mode`/`as_of` field pair and a scorecard wall; `cohort_perf.py` is new, pure, and reuses `cohorts._signal_row`, `backtest.common_dates`, and a new sibling of `compute_baseline`.

**The integrity wall.** A cohort's `mode` (`"forward"` or `"replay"`) is derived once, at creation, from whether an `as_of` was given — never a caller-settable field (`create_cohort()` has no `mode` parameter at all, so there is nothing to override even maliciously; a dedicated test asserts this by inspecting the function's own signature). A replay cohort is in-sample by construction: the date was chosen with everything that happened after it already visible, exactly the bias the backtester carries and the forward tracker exists to avoid — so replay cohorts are walled out of `cohorts.scorecard()`'s OOS aggregate (`_aggregate_scorecard_horizons()`, factored out of the old inline loop specifically so the same aggregation code serves both the OOS `horizons` block and a separate, clearly-labelled `replay` block, rather than a second reimplementation that could silently drift). `REPLAY_SURVIVORSHIP_NOTE` is attached to a replay cohort's API response the same way `current` is (`webapp._attach_current`, a response-shaping addition, not a stored field) — this was itself a gap caught on a post-implementation re-read of the locked spec: the note existed as a constant but was never actually wired into any surface until a dedicated test (`test_replay_cohort_carries_survivorship_note_on_read`) was written to prove it reached the API.

**Replay entry resolution — one function, two anchors.** `refresh_cohort()`'s pending→active step picks its anchor date based on `mode`: a forward cohort anchors to `created_ts` (unchanged from Item 16 — "now," so it waits for a real future bar); a replay cohort anchors to its own `as_of` instead. Since `as_of` is already historical and already validated to have a later bar, a replay cohort resolves to `active` (often straight through to `completed`) on the very next `refresh_cohort()` call — no waiting on real calendar time, which is the entire value of replay. `as_of` itself is canonicalized by `_resolve_as_of()`: resolved leniently to the trading day at-or-before the given date (the same semantics `evaluator._row_at` already uses for every other as-of picker in the app — a weekend/holiday date rolls back rather than erroring) and validated to leave at least one later bar in the shared universe calendar, raising `ValueError` rather than silently creating an unevaluable cohort.

**The performance engine (`screener/cohort_perf.py`).** `evaluate_performance(cohort, panels, universe_symbols, min_turnover_cr, end_date=None, benchmark=None, cost_pct=...)` is a pure function serving both modes identically — a forward cohort defaults its window to entry_date→latest bar; a replay cohort gets the same computation with an already-long window available instantly. `_resolve_window()` clamps `end_date` to the latest bar and resolves non-trading days to the prior one, against the *full* universe calendar (`backtest.common_dates(panels)`, not just the cohort's own symbols) — the same reasoning Item 16's `_milestone_reached` already established: the shared calendar is what lets one stale symbol be distinguished from "the window just hasn't reached that far yet." `end < entry+1` (no bar strictly after entry) returns `None` — pending semantics, not a zero.

**Equity curves, indexed to 100 at entry, with one documented asymmetry.** The cohort's own curve uses `open[entry_date]` as its 100-point (matching the entry convention exactly — the same price milestone returns already use); the baseline and Nifty curves are indexed to 100 at entry_date's *close* instead, since neither has a single "entry price" the way a traded position does. This means entry_date's own bar reads as a small immediate move for the cohort curve but exactly 100 for baseline/Nifty — a minor, intentional, documented day-0 asymmetry, not a bug (verified directly: `daily_baseline_returns()`'s entry-date contribution is explicitly zeroed before cumulating, so `baseline_curve[entry_date] == 100` always). `backtest.daily_baseline_returns()` is a new sibling of `compute_baseline()`, not a fork of it — `compute_baseline` answers "what did the universe do over the next h bars from a signal date" (Item 14/16's question); an equity curve needs "what did the universe do on this one calendar day," at every date in an arbitrary-length window, which is a genuinely different question the h-bar-forward function structurally cannot answer. Both share the same `liquidity_series()` filtering, so "the universe" means the same thing in both.

**The locked metric set**, all computed once, from the same set of resolved per-symbol windows: cumulative return gross/net (round-trip haircut), excess vs. baseline and vs. Nifty (gross/net), annualised volatility (`daily_rets.std() * sqrt(252)`), max drawdown with peak/trough *dates* (`_max_drawdown()`, cummax/drawdown/idxmin — computed once for the cohort curve and once per symbol, both using the identical helper), hit rates (% positive, % beating baseline over the window), and weighted contributors sorted best-to-worst. Contribution figures use the *renormalized* weight (`weight / weight_total`, not the raw stored weight) specifically so per-symbol contributions sum exactly to the cohort's own gross return even when some symbols didn't resolve — a correctness detail caught by writing a test that checks the sum, not just individual values. **Sharpe is reported only when the window is ≥60 bars** (`MIN_BARS_FOR_SHARPE`); shorter windows return `None` with an explicit `sharpe_note` ("window too short (<60 bars)") rather than an annualised number nobody should trust on a fortnight of data — same posture as the backtester's own <30-event suppression floor and the cohort scorecard's <20-name floor.

**Stale symbols** use the identical carry-last-close-forward rule Item 16 established: a symbol whose own panel ends before the window's end is flagged `stale` in its per-symbol row, never dropped from the weighted aggregate — verified directly (not just re-asserted) via a test that truncates one symbol's panel mid-window and confirms it still contributes.

**A real bug, caught by live UI testing, not unit tests.** The cohort-detail view's initial performance fetch (default window) and a later "evaluate to a different end date" fetch can run concurrently — click "apply" quickly enough after the panel opens, and both requests are in flight at once. The unit tests, which call `evaluate_performance()` directly and synchronously, had no way to expose this; it only surfaced when a Playwright script drove the actual browser end-to-end and the displayed window silently reverted to the default 93-bar result after applying a 9-bar one. Root cause: `loadCohortDetailPerf()` unconditionally wrote its result to the shared `COHORTS_PERF_DATA` global regardless of whether a *newer* request had already landed — whichever fetch happened to finish last won, even if it was answering a now-stale question. Fixed by capturing the requested end-date at the start of each fetch and only applying the response if `COHORTS_VIEW`/`COHORTS_DETAIL_ID`/`COHORTS_PERF_END` all still match what was requested when the fetch began — a stale in-flight response is silently discarded rather than applied.

**API + UI + CLI.** `POST /api/cohorts` gained an optional `as_of` field (deliberately the *only* new field — there is no `mode` field on the request model, which is itself the enforcement mechanism for "not user-overridable," not a separate validation check). `GET /api/cohorts/{id}/performance?end=...` returns the full metric set; 404 for an unknown cohort, 422 if the window isn't evaluable yet. The UI's "track these matches"/"track this portfolio" buttons now read `LAST_SPEC.as_of` and thread it through automatically — running a screen with an explicit as-of date and then tracking it produces a replay cohort with no separate UI control needed, exactly the "natural flow" the locked spec called for. The Cohorts detail view gained a REPLAY badge (list and detail), the survivorship note, an equity-curve chart (hand-rolled SVG, the same coordinate-mapping pattern the existing chart modal and evidence sparklines use), the metrics grid, a contributors table (now including each symbol's own max drawdown), and an "evaluate to" date control with its own apply/reset-to-latest affordance. `python -m screener.cli cohort create --as-of YYYY-MM-DD [...]` freezes a replay cohort from the CLI; `cohort perf <id> [--end DATE]` prints the same panel as readable text.

**Verification.** 21 new tests in `tests/test_cohort_perf.py` (exceeds the ROADMAP's ≥12 target) covering mode auto-set and its non-overridability, the OOS-scorecard wall, back-compat defaulting for pre-Item-17 records (old cohort files have no `mode`/`as_of` fields at all — `_load_all()` backfills both on read), window resolution (pending semantics, clamping, non-trading-day rollback), hand-computed metrics against an engineered deterministic price path (expected values computed independently in-test, not hardcoded literals — max drawdown, equity-curve indexing, baseline excess), the 60-bar Sharpe gate on both sides, weighted-vs-equal contribution arithmetic, stale-symbol handling within a window, and adjustment invariance for a replay window (the halving test, reused at a historical as_of). 8 more in `tests/test_evaluator.py`'s `TestCohortReplayAndPerformanceEndpoints` cover the API surface, plus a `survivorship_note` wiring test added after the gap above was caught. Full suite (313 tests) green throughout. Live-verified against the real 500-symbol nifty500 store: CLI `cohort create --as-of`→`cohort show`→`cohort perf`→`scorecard` round-tripped with real symbols (ANGELONE/SBIN/MOTHERSON, +11.73% gross over a real 93-bar window, +16.73% excess vs. Nifty); the webapp API exercised directly; the UI driven end-to-end via Playwright (badge, equity curve, metrics, contributors, the end-date control, and the race-condition fix all confirmed against a temporarily-created real cohort, deleted after) — zero console errors throughout.

## 12j. Market breadth regime fields (v0.16, ROADMAP §C) — cross-sectional regime context

Answers a different question than every other condition in this codebase: not "does *this stock* look like X," but "does the *market as a whole* look like X right now." Two universe-level scalars — `pct_above_200dma` (the classic "stocks above their 200-day moving average" breadth gauge) and `pct_at_20d_high` (the standard new-high/new-low breadth convention: today's high at or above the highest high of the prior 20 bars, deliberately *excluding* today from that comparison window — including it would make "at a new high" trivially true every day for any symbol, since a window's own max always includes itself) — computed from the universe's own already-backfilled price data, no external index/VIX feed needed. Shipped as ROADMAP §C's "Market breadth regime fields" bullet, deliberately decoupled from the nse_full-vs-nifty500 preset backtest comparison it was originally paired with in the same sequencing block: that comparison is gated on Rohit's pre-registered hypotheses (writing the prediction down before running the analysis is the whole point of pre-registering), so the tool itself wasn't held hostage to a human prerequisite — see LITERATURE.md §9 for the honest evidence framing (practitioner basis, explicitly *not* validated here as a standalone predictive signal).

**A screen-wide scalar, not a per-symbol rank.** Every other cross-sectional condition (`rs_percentile`, `sector_rank`, `atr_pct_percentile`) answers a *per-symbol* question — "where does this stock rank" — and so needs `build_cross_section()`'s full per-symbol DataFrame, keyed by `window`. `breadth` needs none of that: the same pct_above_200dma value gates every symbol identically on a given date, so `cross_section.compute_breadth(panels, as_of)` returns one small dict (`{pct_above_200dma, pct_at_20d_high, n_symbols}`), not a per-symbol table — and `evaluator.cond_breadth()` ignores its own `panel`/`i` arguments entirely, unlike every other `cond_*` function. `evaluator._cross_sectional_context()` — the "compute once per screen, not per symbol" helper that already built `sector_by_symbol`/`cross_section` — grew a third return value, `breadth` (`None` unless a `breadth` condition is actually present in the screen), threaded through to `evaluate_symbol()`/`explain_symbol()` at all five call sites that unpack it (`evaluator.run_screen`, three in `webapp.py`, one in `backtest.py`'s `verify_vectorizer_consistency`).

**Thin-history exclusion, not defaulting.** A symbol needs 200 bars for a valid SMA200 and 20 *prior* bars (not counting today) for the new-high check to mean anything — `compute_breadth()` requires both `sma_200` and the trailing-20-bar high to be non-NaN before a symbol counts in *either* the numerator or the denominator, same NaN-exclusion discipline `build_cross_section()` already uses for thin-history `ret_pct`. A newly-listed stock genuinely has no opinion on "is it above its 200dma" — it isn't silently counted as "below."

**Backtester: exact, not approximated — because it's cheap to be exact.** Every other expensive cross-sectional condition (`rs_percentile`, `sector_rank`, `atr_pct_percentile`) gets sampled on a `stride`-bar date grid and forward-filled (§12f), because rebuilding a full per-symbol rank table at every bar would be too slow. Breadth doesn't have that problem: `backtest.compute_breadth_series(panels, symbols)` computes each symbol's own "above SMA200" / "new 20-day high" boolean *once*, vectorized across its whole history (no per-date loop), then takes the equal-weight mean across the universe per date — one pass, not one pass per stride-grid date. So `breadth` is deliberately **not** added to `EXPENSIVE_SYMBOL_TYPES`/`EXPENSIVE_CROSS_TYPES` — it gets the same "exact at every date" treatment as the cheap per-symbol conditions, verified directly: `verify_vectorizer_consistency()` samples breadth specs at *every* bar (not grid-restricted), and a dedicated test additionally cross-checks `compute_breadth_series()` (the vectorized whole-calendar version) against `compute_breadth()` (the single as-of scalar) at the same date — two independently-written computations of the same definition, not one calling the other, closing off the risk of them silently drifting apart.

**API + UI + CLI: no new surface, one new condition type.** `breadth` flows through the *existing* `/api/screen`, `/api/backtest`, CLI `screen`/`backtest` commands, and evidence ledger unchanged — there's no new endpoint, button, or panel, since a condition type is consumed by machinery all three surfaces already share. Live-verified against the real 500-symbol nifty500 store: `{"type":"breadth","direction":"positive"}` alone matched all 500 symbols (56.58% of the universe above its 200dma on the live store's latest date — positive, correctly gating everyone identically); `"negative"` matched zero (mirror); combined with `trend` in a real backtest, 10,277 events computed in 9.58 seconds (confirming the "exact, not stride-approximated" path is in fact fast); the evidence ledger rendered correctly in the browser via Playwright with zero console errors.

**Verification.** 11 new tests in `tests/test_evaluator.py`'s `TestMarketBreadth`: hand-computed breadth on an engineered 6-symbol universe (4 monotonically rising, 2 monotonically falling — 66.67% on both metrics by construction, not asserted against a black-box output), thin-history exclusion, DSL validation, the condition function directly (including "missing context fails closed, not open" — a screen combining `breadth` with something else must never silently pass everyone if the breadth context wasn't computed), `run_screen()` gating every symbol identically, combining with `trend` to narrow to exactly the rising symbols, the evidence explainer, the backtester/evaluator consistency acceptance test, a full `backtest_spec()` smoke test, and the vectorized-vs-scalar cross-check described above. One new golden fixture (24 total). Full suite (334 tests) green throughout.

## 12k. Evidence backup + schema versioning (v0.16.1, ROADMAP Item 18 — v1.0 hardening)

Two small, deliberately-scoped pieces of operational hardening, done before the v1.0 tag: the cohort/log stores had become genuinely irreplaceable evidence (prices re-download via `backfill`; a cohort's tracked out-of-sample history does not) with no backup story, and their on-disk schema had already evolved twice (Item 17's `mode`/`as_of`) with the defaulting logic scattered ad hoc at whichever call site happened to read the field.

**`screener/backup.py` — versioned local snapshots, not a general-purpose backup tool.** `create_backup()` copies exactly the files `_evidence_files()` names — every universe's `cohorts.jsonl` (prefixed with the universe id, since the filename is identical across `data/{universe}/` and a flat snapshot destination needs to disambiguate them), `screen_log.jsonl`, `allocation_log.jsonl`, `backtest_log.jsonl`, `watchlist.jsonl`, `user_presets.json` — into `data/backups/<timestamp>/`, skipping any that don't exist yet rather than erroring. Deliberately **excludes** `prices.parquet`, `universe.csv`, and the bhavcopy store: those are `backfill`-regenerable, not evidence, and backing them up would burn disk for no reason (a dedicated test, `test_does_not_back_up_prices_or_universe_files`, asserts this). `rotate_backups(keep=30)` deletes all but the N most recent snapshot directories (timestamp-named, so lexicographic sort is chronological sort). `verify_latest_backup()` reports `{exists, path, bad_files}` — `bad_files` lists any `.jsonl` in the latest snapshot that fails to parse line-by-line, so a backup that silently copied a half-written file is caught, not just a backup that's merely present.

**Wired into `verify`, not computed inside it.** `verify.verify_store()` is documented as pure functions over dataframes, testable on synthetic data with no disk I/O — backup verification needs disk I/O, so it stays outside that boundary: `cli.py`'s `cmd_verify` calls `backup.verify_latest_backup()` itself and passes the result in as an optional `backup_info` parameter, appended as one more row (`check_backup()`) only when supplied. Missing entirely reports WARN (no backup taken yet isn't a failure, just unactioned); a corrupted file in the latest snapshot reports FAIL.

**CLI + cron.** `python -m screener.cli backup` runs a snapshot-then-rotate. The documented nightly cron (§11, README) becomes `update && verify && backup`; the off-machine copy is explicitly a **manual, documented step** (`rclone`/`rsync`/a cloud-synced folder syncing `data/backups/`), not automated — a local rotated backup on the same disk as the data it protects doesn't survive a disk failure, only human/software corruption or an accidental delete.

**Schema versioning — `SCHEMA_VERSION` + one `migrate_record()` per evolved store, scoped to stores that have actually changed shape.** `cohorts.py` (`SCHEMA_VERSION = 2`, covering the Item 17 `mode`/`as_of` addition), and `webapp.py`'s screen log and backtest log (`SCREEN_LOG_SCHEMA_VERSION`/`BACKTEST_LOG_SCHEMA_VERSION = 2`, covering the `universe` field, which was already defaulted inconsistently — one read site handled it, others used raw `.get()` and silently mis-scoped old entries) each gained a `migrate_record()`/`migrate_*_entry()` function replacing the scattered inline `.setdefault()`/`.get(default=...)` calls at every site that actually consumes the field. New records are stamped with the current version at write time. `allocation_log.jsonl` and `watchlist.jsonl` were deliberately left unversioned — neither has ever changed shape, and adding a version field to a store with no migration to perform is speculative infrastructure for a change that hasn't happened.

**Migrate-*and-persist*, not migrate-on-every-read forever.** The first draft of `cohorts._load_all()` migrated in memory only (`[migrate_record(c) for c in cohorts]`) — functionally correct but pointless: every future read would re-migrate the same old record from scratch, and the file would never actually catch up, undermining the stated goal ("the next format change is a function, not archaeology" implies old records eventually *become* new-format on disk). Fixed to match the before/after diff pattern `list_cohorts()` already used for `refresh_cohort()`'s lifecycle writes: migrate, compare a `json.dumps(sort_keys=True)` snapshot before and after, and only re-persist the file if something actually changed. Live-verified against the real `data/nifty500/cohorts.jsonl`: a record with no `schema_version` key at all had `schema_version: 2` correctly persisted to disk after a single `cohort list` call, not just held in memory for that call.

**Verification.** 14 new tests in `tests/test_backup.py` (creation scoping, universe disambiguation, byte-identical copies, prices/universe exclusion, rotation keep-N, verify-latest's three states); 3 new tests in `tests/test_cohort_perf.py` covering the stamp-on-create and migrate-and-persist paths, plus `migrate_record()`'s idempotence; 4 new tests in `tests/test_evaluator.py`'s `TestLogSchemaVersioning`. Full suite (354 tests) green. Live-verified against real production data: `backup`/`verify` run against the actual `data/nifty500/` store (the new evidence-backup row PASSed alongside the pre-existing 13 checks); the schema-versioning persist fix confirmed end to end by inspecting `data/nifty500/cohorts.jsonl`'s raw first line before and after a `cohort list` call.

## 12l. Link (2003) practitioner screens (v0.17, ROADMAP Item 19)

Marcel Link's *High Probability Trading* (2003) reviewed in full (see
LITERATURE.md §10) and translated into engine additions, three new
condition types, and five practitioner-tagged presets — the largest single
vocabulary/condition-type expansion since the item-9 evidence-based preset
batch, and, like that batch, gated on the same honest evidence labeling: `basis: practitioner`, nothing promoted until it survives this codebase's own backtest/cohort gauntlet.

**Engine additions.** `stoch_k`/`stoch_d` (`indicators.stochastic()`, fixed
14-3-3 — not a `config.py` tunable, matching the `breadth` condition's
fixed-threshold precedent from §12j) and `adx_slope` (5-bar diff, the same
convention every EMA/SMA slope field already uses). Raw %K divides by
`HHn - LLn`; a zero-range window (`.where(rng != 0)`) resolves to NaN
rather than ±inf, the same fails-closed posture as every other
divide-by-zero guard in `indicators.py`. Daily panel only (v1) — neither
field was added to `WEEKLY_FIELDS`.

**Three new condition types, all in `dsl.py`/`evaluator.py`/`explain.py`
following the existing `cond_*`/`_ex_*`/`DISPATCH` pattern exactly — no
special-casing needed in `evaluate_symbol`/`explain_symbol`, since none of
the three need cross-symbol context.**
- `threshold_cross` — field crosses a constant level within a lookback
  window (`field[j-1] <= level < field[j]`, mirrored for "below"). Catches
  the turn, not just "currently past the threshold" (Link ch. 7's timing
  rule). A NaN on either side of a candidate pair skips that pair rather
  than crashing or falsely matching.
- `persistence` — every bar in a window satisfies a comparison (Link ch.
  7: an oscillator pinned at an extreme for a stretch reads as trend
  confirmation, not an imminent reversal). Any NaN in the window fails
  closed via the existing `_cmp` NaN-handling, no separate check needed.
- `divergence` — the fuzziest of the three, locked to one strict formula
  with no options: the two most recent CONFIRMED fractal pivots (reusing
  `sr.find_pivots(k=5)` — no separate pivot machinery) within a lookback
  window, `>=5` bars apart (`sr.PIVOT_K`), with a strict price/oscillator
  inequality on both legs. Confirmation is structural, not asserted:
  `find_pivots`' centered rolling window can never mark a pivot in the
  last `k` bars of the window passed to it, so this can never use a pivot
  the market hadn't confirmed yet as of the as-of row — the same
  no-look-ahead property `sr.py`'s docstring already guarantees for
  `near_support`/`near_resistance`.

**Backtester.** `threshold_cross`/`persistence` vectorize exactly like
every other cheap condition (`_vec_threshold_cross`/`_vec_persistence` —
`rolling(...).max()`/`.min()` over a 0/1 series, the same idiom
`_vec_cross`/`_vec_support_at_ma` already use). `divergence` joins the
expensive set (`EXPENSIVE_SYMBOL_TYPES`) alongside `near_support` — it
re-runs a pivot search over its own lookback on every bar, the identical
cost profile — so it gets the same stride-grid approximation and the same
`verify_vectorizer_consistency` acceptance-test coverage, restricted to
the stride grid for exactness, per the module's documented approximation
boundary (§12f). Live-verified against the real 500-symbol store: 100/100
samples matched for `threshold_cross`, 100/100 for `persistence`, 60/60
for `divergence` — zero mismatches on all three, including divergence,
the item's own named risk (its formula is genuinely different in kind
from every prior condition type: pivot-pair comparison rather than a
per-bar rolling computation).

**Five presets** (`link_high_probability_pullback` — the Ch. 10 flagship
composite, weekly trend + daily support-at-EMA50 + RSI 35-55 + ADX>=30
using Link's own stricter ADX convention, not this codebase's canonical
25; `link_oscillator_timed_entry` — trend + RSI threshold-cross above 40 +
ADX>=30; `link_trend_breakout` — tight-range breakout on volume, gated by
a weekly uptrend; `link_persistent_strength` — RSI persistence>=60 for 15
bars + trend, deliberately the contrarian read of "overbought"; `link_bullish_divergence` — bullish RSI divergence + near_support, explicitly
flagged as the weakest-evidence preset of the five). All `basis:
practitioner`, `sources: ["Link, M. (2003). High Probability Trading."]`.

**Explicitly not implemented, with reasons recorded in LITERATURE.md §10**
(not silently dropped): diagonal trendlines/channels (this codebase's S/R
machinery is deliberately horizontal-only — §8 — and an approximated
diagonal would be a worse, silently-wrong version of a real technique);
Fibonacci retracement levels (no evidence basis, a fixed-ratio convention
with nothing to validate); congestion-measured price targets (target
estimation is a different problem from screening — `allocate.py` handles
sizing, not targets); multi-timeframe confirmation (already shipped via
the existing `timeframe: "weekly"` mechanism — Link's treatment of this
is validation of an existing capability, not new work).

**Vocabulary.** `parser.py`'s system prompt gained the three condition
shapes, the three new field names, and canonical mappings for RSI/
stochastic crossing phrasing, persistence phrasing ("RSI holding above
60", "staying overbought"), and bullish/bearish divergence phrasing — with
one hard rule, not a default-filling case: bare "divergence" with no
kind stated must refuse (`{"error": ...}`), never guess, since the kind
changes what the screen means (unlike an unstated `tolerance_pct`, which
is a legitimate default to fill). 5 new golden fixtures (29 total,
including the bare-divergence refusal case).

**Verification.** 29 new tests in `tests/test_evaluator.py`: a
hand-computed stochastic worked example (raw %K/slow %K/%D independently
derived, not re-derived from the implementation), the zero-range-NaN
guard, a monotonic-uptrend saturates-at-100 invariant, `adx_slope` wiring;
`threshold_cross` DSL validation, an engineered cross, the
outside-lookback non-match, and the NaN-adjacent-bar case (both a NaN
that doesn't block an adjacent real cross and a NaN that correctly blocks
detection when it sits on the crossing pair itself); `persistence` DSL
validation, all-satisfy, one-bar-fails, insufficient-history, and
NaN-in-window; `divergence` DSL validation, bullish and bearish detection
against engineered two-pivot price paths, a control case where the
oscillator *confirms* rather than diverges (must NOT match), the
fewer-than-two-pivots case, and an explainer test asserting both pivot
dates/prices/oscillator values are surfaced (the item's own explicit
requirement); vectorizer-consistency for all three new types; and preset
registration/evidence-object checks plus two engineered preset-level
match/reject tests. Full suite (383 tests) green. Live-verified against
the real 500-symbol nifty500 store: all five presets ran cleanly (0
matches on the current date — not a bug, confirmed by a real-data
backtest of `link_persistent_strength` finding 2,902 historical events in
12.6s engine time, so the spec does fire over time, just not today);
vectorizer-consistency checks against real data as described above.

## 12m. Indicator-panel cache (v0.18, ROADMAP Item 20 P1) — the recomputation fix

Measured (ROADMAP Item 20, 2026-07-13): `indicators.build_panels()` costs
**17.7s on 500 symbols** (~35ms/symbol; ~71s on nse_full's 2,047) —
recomputed from raw prices on **every single interactive invocation**: 7
CLI call sites (`screen`, `backtest`, `verify`, `cohort create/list/show/
perf`, `scorecard`) plus every webapp cold start. Screening itself is
fast (0.1–1.5s) — the diagnosis is recomputation, not computation (a
profile of `compute_panel` shows no dominant hot spot, just ~40 fixed-
overhead pandas ops per symbol). `config.py` had declared an
`INDICATOR_STORE` cache constant since v0.1; nothing ever implemented it.

**`screener/panel_store.py` — the cache.** One per-universe long-format
parquet snapshot (`config.indicator_store(universe_id)` =
`data/{universe}/indicators.parquet`, unconditional per-universe-directory
convention, same as `cohorts_file` — the old flat, wide-snapshot-shaped
`INDICATOR_STORE` constant was dead code with the wrong shape, removed
outright, nothing on disk in that shape to migrate) plus a tiny JSON
sidecar (`indicators.meta.json`) recording `SCHEMA_VERSION` and the price
store's own mtime at save time — the invalidation key. Checking cache
validity is therefore **one `os.stat()` call**, never a parquet read of
either file. `load_or_build(universe_id, prices=None)` is the one entry
point: a HIT returns cached panels without ever touching `prices` (the
caller's `prices` argument, if given, is simply ignored); a MISS builds
from `prices` (reading the price store first if the caller didn't already
have it loaded) and writes the cache before returning, so the cost is
paid once, not on every command.

**A real disk-space trade-off, measured, not assumed.** The cache is
*bigger* than the raw price store it's derived from — `compute_panel`
adds ~48 derived columns (EMAs/SMAs+slopes, RSI, ADX+slope, stochastics,
MACD, Bollinger, ROC family, 52-week levels, turnover) on top of the 5
OHLCV ones, so the on-disk footprint scales with column count, not just
row count: nifty500's real 500-symbol/5-year store measured **20.7MB
raw → 210.9MB cached** (~10×; nse_full's larger universe would be
proportionally larger again). Tried `zstd` compression against the
default `snappy`: only ~6% smaller (197.6MB) for comparable write time
— not worth the added complexity, since the size driver is genuinely
column count, not compression inefficiency. This is the deliberate
time-for-space trade this whole item exists to make; worth knowing
before enabling it on a disk-constrained machine, not a defect.

**Write-through, not lazy-only.** `cmd_backfill`/`cmd_update` (`cli.py`)
call a shared `_write_through_panel_cache()` right after writing fresh
prices — the nightly cron pays the `build_panels` cost once, so every
interactive command after it only ever loads. A cold miss (first run
after a manual price-file edit, or a machine that skipped a nightly
update) still works correctly via `load_or_build`'s build-then-save
fallback — just slower that one time.

**Every call site routes through one helper.** `cli.py`'s `_panels(universe_id,
prices=None)` wraps `panel_store.load_or_build`, translating a missing-
price-store `FileNotFoundError` into the same clean `sys.exit` message
`_load_prices` always gave — all 7 CLI call sites use it instead of
`_load_prices()` + `indicators.build_panels()` directly (`cmd_verify` still
loads `prices` itself, for its own raw OHLCV integrity checks, and passes
it through so a cache miss there doesn't read the store twice; the
other 6 don't need `prices` for anything beyond panels, so on a cache hit
they never read it at all). `webapp._load_state()` composes cleanly with
its own existing in-process cache (the P0 stale-server fix from §12a):
that layer's `_mtime`-keyed check already gates whether the heavy branch
runs at all; inside it, `panel_store.load_or_build(universe_id,
prices=prices)` replaces the direct `indicators.build_panels(prices)` call.

**Staleness checking without reading prices.** `data_ingest.assert_fresh()`
only ever needed `prices["date"].max()` — refactored into a shared
`_assert_fresh_date()` plus a new sibling, `assert_fresh_panels(panels)`,
which takes the max index date across already-built panels instead. The
cache-hit path (`cmd_screen`/`cmd_backtest`) uses the panels sibling, so
staleness checking never forces a prices read either.

**Self-healing, not fragile.** The invalidation key is purely the price
store's mtime — `cmd_refetch` (the one-symbol unadjusted-data remedy)
rewrites `prices.parquet` in place without knowing the cache exists at
all, and needs no special-casing: the mtime changes, the next `_panels()`
call sees a stale cache, and rebuilds automatically.

**Verification.** 12 new tests in `tests/test_panel_store.py`: the
cache-equivalence guarantee (cached-loaded panels equal freshly built
ones exactly, `pd.testing.assert_frame_equal` per symbol — the "a schema
change without a version bump fails CI" requirement); a cache hit
genuinely never calls `pd.read_parquet` on the price store (guarded by
path, not a blanket patch, since the indicator cache's own parquet still
needs a real read); invalidation on price-store mtime change, on a
`SCHEMA_VERSION` bump, and on a missing/corrupted meta sidecar (a clean
miss, not a crash); per-universe cache isolation; a clear
`FileNotFoundError` on a total miss (no price store, no cache). The
first of two real bugs caught before shipping, both in the tests
themselves, not the implementation: `config.price_store()`/
`universe_file()`/`benchmark_store()`
defer to plain `PRICE_STORE`/`UNIVERSE_FILE`/`BENCHMARK_STORE` attributes
for the DEFAULT universe specifically (kept so existing
`monkeypatch.setattr(config, "PRICE_STORE", ...)`-style fixtures keep
working) — bound once at real-`DATA_DIR` import time, the exact same
gotcha `tests/conftest.py`'s `_force_demo_mode` fixture already exists to
work around. A first-draft test fixture patched only `config.DATA_DIR`,
which does **not** redirect a `"nifty500"`-universe price-store path — a
test seeding synthetic prices under that id would have written into the
real local `data/nifty500/prices.parquet` on any dev machine with one
(caught before merging by inspecting the real store's row/symbol count
immediately after a full suite run, not by the test itself — the test
would have passed either way, self-consistently reading back whatever it
had just written). Fixed by patching all three attributes, matching
`_force_demo_mode`'s established pattern exactly.

**A second real bug, in an existing test, not the implementation.**
`tests/test_evaluator.py`'s pre-existing `TestStaleServerFix` class
(§12a, ROADMAP Item 6/P0) monkeypatches `config.PRICE_STORE` alone to
simulate a live store — a pattern that was always safe before, since
`build_panels()` was purely in-memory with no disk footprint. P1 gave
`_load_state()` a genuine write side effect (the indicator cache) for
the first time, and `config.indicator_store()` has no `PRICE_STORE`-
style attribute indirection (it derives from live `DATA_DIR` always,
`cohorts_file()`-style) — so this test, unpatched, would have written a
tiny/empty indicator cache (its synthetic fixture uses a single
under-60-bar symbol, so `build_panels` legitimately returns `{}` for
it) into the REAL `data/nifty500/indicators.parquet`, corrupting the
real cache for every subsequent command until the next `update`. Caught
by running the full suite twice and diffing the real store's row/symbol
count before and after — not by either test itself, both of which pass
either way, self-consistently reading back whatever they'd just
written. Fixed by adding `monkeypatch.setattr(config, "DATA_DIR",
tmp_path)` alongside the existing `PRICE_STORE` patch in both affected
tests.

**Live-verified against the real 500-symbol nifty500 store.** Absolute
times below were measured under this session's exceptional, unrelated
I/O contention (a laptop-wide iCloud "Optimize Storage" episode that
inflated every disk read that night — noted for transparency, not
representative of normal hardware) — the *relative* speedup and the
*correctness* check are the numbers that matter and aren't affected by
that noise: raw `prices.parquet` read 28.1s, `indicators.build_panels()`
41.1s (cold, direct — no cache involved) → **cache hit 4.0s first call,
1.7s second call, a 10–24× speedup** — while never reading
`prices.parquet` at all. A `pd.testing.assert_frame_equal` sweep over
all 500 real symbols' cached-vs-freshly-built panels found **zero
mismatches** — the cache-equivalence guarantee holding on real data, not
just the synthetic fixture. `cmd_verify`'s own report is unaffected
(same 14 checks, same PASS/WARN counts) since it still reads `prices`
for its own integrity checks regardless of the panel cache. See ROADMAP
Item 20 for the P2 (parallel rebuild)/P3 (webapp evaluate-first)
follow-ons this session didn't scope in — P1 alone removes the
dominant cost.

## 12n. Evidence protocol — retirement rule (v0.19, ROADMAP T1) — SIGNED 2026-07-25

`EVIDENCE_PROTOCOL.md` (new top-level doc) codifies the lifecycle of a
preset now that forward cohorts produce real OOS numbers: pre-
registration, a retirement rule *decided before results exist*, a
promotion rule, and a review cadence. Shipped **DRAFT** in v0.19 —
sections split into **[LOCKED]** (restating a decision ROADMAP's T1
entry already made) and **[PROPOSAL]** (this session's own suggestion,
needing Rohit's sign-off before it governs anything). Only the
retirement rule got code support in v0.19, matching T1's own scoped
"small code support: archived preset group + protocol fields" —
promotion (§3 of the doc) is deliberately left unimplemented even now,
since shipping code for a policy that might still change is more churn
than value; signing §3 locked its criteria, not an implementation date.

**Signed 2026-07-25** (ROADMAP SEQUENCING's own "sign-then-read"
instruction — the protocol had to be locked *before* the first
scorecard review of its lifetime, or every [LOCKED] label would be
fiction). Four decisions, each put to Rohit explicitly rather than
resolved unilaterally: §1 pre-registration stays a personal discipline
(no enforced `cohort create` gate); §2's retirement rule gained an
**asymmetric skew amendment**; §3's promotion rule signed as
originally proposed, plus a new open-limitations addition; §4's weekly
review cadence signed as proposed. See EVIDENCE_PROTOCOL.md's own
Sign-off section for the full record.

**§2 skew amendment — the one with code impact.** The original text
("mean excess < 0 OR hit rate < 45% → retire") would tombstone a
preset that's net profitable purely because its winners are few and
large — exactly the payoff shape a trend/breakout-style filter is
*supposed* to have; retiring on hit rate alone with money still being
made would selection-bias the surviving preset library toward
high-hit-rate/small-edge filters for reasons unrelated to whether
either kind actually works. Amended, asymmetric verdict: mean excess
net < 0 retires outright (the real failure signal); mean excess net ≥ 0
but hit rate < 45% moves to a new **"watch"** state, not retirement —
flagged every week, no archival action required, free to move back to
"retain" as the OOS sample grows.

**Retirement rule, folded into `cohorts.scorecard()`, not a separate
call.** `_retirement_verdict(forward_cohorts, per_horizon)` computes
automatically on every `scorecard()` call — a `retirement` key nobody
has to remember to check separately: `{"eligible", "verdict":
"retain"|"watch"|"retire"|"insufficient_evidence", "n_cohorts",
"days_elapsed", "min_cohorts": 6, "min_days": 90, "horizon": 20,
"mean_excess_net", "hit_rate", "hit_rate_floor": 0.45}`. The two
eligibility gates (≥6 forward cohorts, ≥90 days since the earliest
one's `entry_date`) are locked, from ROADMAP's own T1 text; the
asymmetric verdict logic above is the signed §2 amendment. **The 20-bar
reference horizon is this implementation's own judgment call** — not
specified in the locked text, chosen to match `backtest.py`'s existing
`SENSITIVITY_HORIZON` convention as "the" reference horizon elsewhere in
this codebase, put to Rohit alongside the other three decisions and
signed as-is (no alternative horizon requested). Surfaced in the CLI
(`scorecard` command, the "T1 retirement check" line) and the webapp
(cohorts → scorecard view, same line) — both already print
`verdict.upper()`/`verdict.toUpperCase()` generically, so "watch"
needed zero display code changes, confirmed rather than assumed.

**Diagnostic only, by design — nothing in this codebase can archive a
preset automatically.** `screener/presets.py` is a Python source list,
not a runtime store (unlike `cohorts.py`'s JSONL files); there is
structurally no code path that could silently retire something. A human
reads a "retire" verdict during the weekly review and hand-edits the
preset's dict literal: `status: presets.STATUS_ARCHIVED` plus a
`retirement_record` (required keys `date`/`verdict`/`n_cohorts`/
`days_elapsed`/`horizon`/`mean_excess_net`/`hit_rate`, validated at
import time — `_validate_status()` runs in the same fail-fast loop as
`dsl.validate()` on every preset's spec, so a malformed archival record
breaks the test suite immediately rather than surfacing as a confusing
`None` in the UI later). `presets.active_presets()` — the new default
view for the CLI `presets` list and the webapp dropdown/`/api/presets`
— excludes archived presets from discovery; `presets.get(id)` is
unchanged and still resolves any preset regardless of status, so an old
saved dashboard selection or direct link to an archived preset doesn't
404, it just stops appearing in the list. Retiring a preset never
touches its cohorts — a tombstoned/retired filter's own losing OOS
record stays exactly where it is, still counted by `scorecard()`, for
the identical survivorship-guard reason the two-tier cohort deletion
(v0.15.1/.2) already protects: quietly erasing a filter's evidence the
moment it stops looking good would be precisely the bias this whole
tracking system exists to escape.

**Terminology collision, caught and documented, not left implicit.**
"Archived" already had one informal meaning in this codebase — a cohort
reaching its 60-bar milestone is described in prose as "archived"
(formal status `STATUS_COMPLETED`, fully visible everywhere, nothing
hidden). `presets.STATUS_ARCHIVED` is a different, formal status
(excluded from discovery). `EVIDENCE_PROTOCOL.md` calls this out
explicitly rather than let the two meanings silently collide in a
future reader's head.

**Verification.** 13 new tests at v0.19 ship, +1 for the signed §2
amendment: 6 in `tests/test_cohorts.py` (`TestRetirementVerdict` —
insufficient-evidence on both gates independently, a
systematic-underperformance case engineered against a mixed
rising/declining universe to force a real negative-excess "retire"
verdict deterministically rather than by chance, the "retain" case, a
purpose-built skewed-payoff fixture (2 strongly-rising symbols as a
small minority of a 12-symbol universe, 4 cohorts tracking each group)
engineered to force mean excess ≥ 0 with hit rate < 45% simultaneously
— not obtainable from the original mixed-universe fixture, since there
the majority group's pull on the baseline made the minority group's
excess magnitude *smaller*, not larger, the opposite of what a
"watch"-triggering scenario needs — and a test asserting the verdict
computation never mutates the underlying cohort records); 8 in
`tests/test_evaluator.py`'s `TestPresets` (status defaults to active
without touching all 27 existing preset dict literals,
`active_presets()` filtering, `/api/presets` excludes archived but
carries the new `status` field, `_validate_status()`'s three failure
modes plus the accepting case, and `get()` still resolving an archived
preset by id). Full suite green. Live-verified against the real
500-symbol nifty500 store: `scorecard()`'s `retirement` block computed
correctly for every active preset with real forward cohorts, both
before and after the amendment.

## 12o. Pairs discovery engine (v0.20, ROADMAP Item 21) — sector-restricted statistical arbitrage screening

**Division of labour (the architecture decision, restated from ROADMAP):**
this screener DISCOVERS and MONITORS pairs — formation stats, live
z-scores, entry signals, an evidence trail. **pairstrader** (a separate
repo, no access from this session) owns strategy: execution, sizing,
stops, P&L. Integration is a CSV export (`pairs export --format
pairstrader`) pairstrader is meant to ingest — the exact column set
(`pairs.PAIRSTRADER_CSV_COLUMNS`) is **this implementation's own
proposal**, not yet agreed with that repo, flagged as a draft contract
in both the function docstring and here. `screener/pairs.py` is a
deliberately separate module (own formation/screen/cache functions, own
CLI subcommand group, own webapp endpoints) rather than a contortion of
the single-symbol DSL — pair conditions (two legs, a hedge ratio, a
spread) don't fit per-symbol evaluation and forcing them in would have
damaged both engines.

**Formation.** Candidate pairs: same-sector only (needs `industry` data
— nifty500 only until a second universe gets sector mapping;
`SUPPORTED_UNIVERSES` gates this, both the CLI and webapp refuse
cleanly rather than 500ing), both legs pass the existing liquidity gate,
and the **short-leg-in-F&O constraint**: `universe.fetch_fno_eligible()`
(new fetcher, cached like the universe file — NSE's F&O-eligible-
underlyings list, `nsearchives.nseindia.com/content/fo/fo_mktlots.csv`,
216 rows live-verified) determines which leg, if either, can be shorted
(Indian equity markets have no uncovered short selling). A pair with
neither leg F&O-eligible is excluded outright; with exactly one
eligible leg, that leg is the designated short; **when both legs are
F&O-eligible, this implementation's own tie-break** (not specified in
the locked ROADMAP text) makes the higher-turnover leg the short —
documented in `_resolve_short_long()`'s docstring as a judgment call,
not silently assumed.

Formation window: 252 bars, matching the locked spec. **Both** ranking
methods are computed for every surviving pair, not chosen at formation
time — `form_pairs()` returns one shared stats table (SSD, hedge ratio,
ADF p, half-life, convergence diagnostic all present on every row);
`rank_pairs(method=...)` is a sort/filter VIEW over that table, not a
second formation run. This is this implementation's own interpretation
of the spec's "TWO ranking methods, both computed, user picks" line —
computing one shared table rather than two independent pipelines avoids
recomputing the (expensive) OLS+ADF step twice per pair for no benefit,
since cointegration's inputs don't depend on which method the caller
ultimately ranks by.

- **Distance** (Gatev, Goetzmann & Rouwenhorst 2006): SSD between
  normalised cumulative-return series over the formation window. No ADF
  filter — GGR's own method never required cointegration.
- **Cointegration** (Engle-Granger, practitioner standard): OLS hedge
  ratio regression, `statsmodels.tsa.stattools.adfuller` on the
  residual, p < 0.05 gate. `rank_pairs(method="cointegration")` filters
  to the ADF-passing subset and sorts by p-value — ranking by a p-value
  that failed the gate isn't a meaningful ordering.

Per surviving pair: hedge ratio, intercept, ADF p, SSD, an OU half-life
of mean reversion (AR(1) regression of Δspread on lagged spread level;
5-40 bar tradability band, outside it flagged `half_life_tradable=False`
but not dropped), spread mean/σ over the formation window, and the
**convergence diagnostic** — of historical |z| ≥ 2 excursions in the
formation window, the fraction that reverted to |z| ≤ 0.5 within 20
bars. Explicitly a screening-quality statistic, not a strategy backtest
— no fills, no costs, no P&L (see LITERATURE.md §11's caveat for why
that boundary matters given Do & Faff's cost-sensitivity finding).
Formation output cached to `data/{universe}/pairs.parquet`, keyed on
the indicator-panel cache's own mtime — the identical sidecar pattern
v0.18 established (`_meta_path`/`_panel_mtime`/`save`/`_load_cached`/
`load_or_form`), reused rather than reinvented.

**Live screen.** `screen_pairs()` computes today's z-score for every
formed pair against the **frozen** formation mean/std/hedge_ratio —
never recomputed live, the same "frozen at signal/formation time"
discipline `cohorts.py` established for single-symbol milestones. Only
pairs at `|z| ≥ entry_z` (default 2.0) are returned. Direction: `z_now
> 0` means the F&O-eligible short leg is priced rich relative to the
model (short it, long the other leg — tradeable); `z_now < 0` means the
mean-reversion trade would require shorting the non-F&O leg instead —
shown but flagged **UNTRADEABLE-THIS-SIDE**, never silently dropped, so
a trader doesn't have to independently notice the setup is
unexecutable. Both the CLI (`pairs form` / `pairs screen --method
{distance,cointegration} --entry-z` / `pairs export --format
pairstrader --out`) and the webapp (`GET /api/pairs`, `GET
/api/pairs/screen`, `GET /api/pairs/spread` for a spread+±2σ-band
sparkline reusing the existing generic `spark()` renderer — no new
chart code) expose the same three operations.

**Screen-log entries** (the locked spec's own checklist line, "same
replay discipline" as `screen_log.jsonl`): a separate
`data/pairs_screen_log.jsonl` rather than interleaved into
`screen_log.jsonl`, because pair screens have no DSL spec/spec_hash to
key on — universe + method + entry_z + as_of fully determine the result
instead, since formation and `screen_pairs()` are both deterministic
given those inputs and the cached panel data. `_log_pairs_run()` mirrors
`_log_run()`'s append-only, logging-must-never-break-a-screen contract
(`try`/`except OSError: pass`); called from both `cmd_pairs_screen` and
`GET /api/pairs/screen`. `data/*.jsonl` is already gitignored, so this
needed no new ignore rule. No CLI reader command was added — consistent
with `allocation_log.jsonl`'s own precedent of having no dedicated CLI
reader, only a webapp read endpoint (`GET /api/pairs/log`).

**Perf gate MISSED — measured, not silently claimed.** The locked
spec's own numeric targets: nightly formation < 60s for nifty500 sector
pairs, live z refresh < 2s. Measured live against the real 500-symbol
store (7,303 candidate pairs): cold formation **110s**, live z refresh
(cointegration method) **2.3-2.6s** — both re-measured on a quiet
system (after an initial 129s/2.6s reading under heavier load) to rule
out contention noise, both consistently over target. `cProfile` pins
the cause: `statsmodels.tsa.stattools.adfuller(..., autolag="AIC")`'s
automatic lag-length search runs ~16-18 OLS fits per pair (~88s of the
~110s total) — inherent to that lag-selection methodology on a 252-bar
window, not an accidental inefficiency (no redundant recomputation
found in the profile; every hot function is doing real, necessary
work). Two possible fixes were identified and neither was taken this
session: reducing ADF's `maxlag` would cut the cost but weakens the
test's statistical power in a way that needs sign-off, not a silent
trade against a perf number; parallelizing the (embarrassingly
parallel) per-pair loop via `ProcessPoolExecutor` — the same tool
Item 20's own still-unstarted P2 already earmarked — is statistically
neutral but sized as its own follow-up rather than rushed into this
pass. Formation is a nightly/on-demand operation with a human in the
loop, not a request-path SLA, so this ships uncapped rather than
blocking the feature on a performance pass that Item 20's own P1/P2
split already established as separately scoped work.

**Parallelization follow-up (v0.20.2) — real, measured improvement;
target still not conclusively met.** The deferred `ProcessPoolExecutor`
fix above shipped: `form_pairs()` extracts the per-pair computation
into `_form_one_pair()`, a pure function taking only its own arguments
(no shared mutable state) — called in a plain loop below
`PARALLEL_MIN_CANDIDATES` (200) candidates, or dispatched across a
process pool above it (default `min(os.cpu_count(), 8)` workers,
`--workers` overridable on the CLI). Because `executor.map` preserves
input order, parallel and serial output are row-for-row identical —
this is the property actually verified (`TestParallelFormation`,
marked `@pytest.mark.perf` and excluded from the default suite: pool
startup — spawning worker processes that each re-import numpy/pandas/
statsmodels — measured in the multi-minute range on this machine's own
documented iCloud-eviction slowdowns, not a cost the default suite
should pay). A free, zero-risk fix rode along: liquidity is now checked
once per symbol before the candidate loop, not once per pair — the
original code re-checked a symbol's liquidity for every sector-mate it
was paired against, an O(pairs) instead of O(symbols) redundancy (not
the dominant cost per the v0.20.0 profile, but real waste regardless).

**The honest part.** Live-verified against the real 500-symbol store
on this session's own 4-core machine: **176.87s serial → 116.28s
parallel**, measured back-to-back under identical conditions (a
consistent ~1.5× speedup, not a fluke) — but a first, separately-timed
parallel run read 91.83s against an *earlier* 110s serial baseline,
and the discrepancy traces to real, external contention: `uptime`
showed load averages of 14–24 on this 4-core machine while measuring,
from other processes already running (at least two other `claude`
processes visible in `ps aux`, most likely a separate concurrent
session on the same machine) — not anything this task started. The
speedup is real and reproducible in direction and rough magnitude, but
**60s was not conclusively achieved under contended conditions**, and
this session did not wait out or fight someone else's workload to
chase a clean number, the same judgment call Item 20 P1 made in an
identical situation ("this session hit an unrelated, severe local I/O
contention episode... the relative speedup... are the trustworthy
signals"). Profiling-derived expectation on an uncontended 4-core
machine (≈80% of serial cost is the parallelized portion, Amdahl's
law): up to ≈2.5×, i.e. plausibly under 60s — untested, not claimed.

**Verification.** 28 new tests (`tests/test_pairs.py`): candidate
generation (same-sector only, sector-data-gap refusal), the F&O
constraint (no-eligible-leg exclusion, single-eligible-leg resolution,
both-eligible tie-break, and the `require_fno=False` toggle), the
liquidity filter, Engle-Granger on a hand-engineered cointegrated pair
(hedge ratio recovered ±10%, half-life ±30% of construction, ADF
passes), independent random walks failing the ADF gate at ≈ the
nominal rate (seeded, tolerance band), the convergence diagnostic
hand-computed on a constructed z path, half-life on a deterministic
pure-trend series (guaranteed λ=0, not a statistical claim about a
single random draw — the first-draft version of this test used a
random walk and was flaky by construction, caught and fixed before it
could produce an intermittent CI failure), cache hit/invalidation on
panel-store mtime change and schema-version bump, engineered-divergence
signalling at a target z, the untradeable-this-side flag, both
`rank_pairs()` methods, CSV export columns, evidence shape, and the new
screen-log write path. Plus 2 more for the v0.20.2 parallelization
follow-up (`TestParallelFormation` — parallel/serial row-for-row
equivalence, and confirmation the pool is never touched below the
candidate threshold), marked `perf` and excluded from the default run.
439 tests total; 437 in the default run. Live-verified against the
real 500-symbol nifty500 store: 7,303 same-sector candidate pairs,
1,354 passing the cointegration ADF gate, 5,932 with a tradable
half-life; a live `pairs screen --method cointegration` run found 74
pairs at `|z| ≥ 2.0`, correctly flagging the non-F&O-leg cases
UNTRADEABLE-THIS-SIDE; `pairs export` and the new screen-log entry both
verified to write real, well-formed output against
that same live run.

**One real bug caught by live verification, not the unit suite.**
`cmd_pairs_export` originally called `screen_pairs()` directly on the
raw, unranked `formed` table — skipping `rank_pairs()` entirely. Since
`tests/test_pairs.py`'s `TestExport` only exercises
`export_pairstrader_csv()` at the pairs.py level (matching this
codebase's existing convention that CLI `cmd_*` wiring has no dedicated
unit tests, verified live instead), this was invisible to the test
suite: it exported signals for pairs that never passed either ranking
method's selection criteria, undermining the entire point of the engine
for anyone consuming the export. Caught by comparing `pairs export`'s
output count (1,100 rows) against `pairs screen --method cointegration`
run moments earlier (20 pairs, later 74 after real market data moved
between checks) on the same data — the discrepancy was too large to be
explained by data drift alone. Fixed by adding a `--method` argument to
the `export` subcommand (mirroring `screen`'s) and calling `rank_pairs()`
before `screen_pairs()`, exactly as `cmd_pairs_screen` already did.
Re-verified live afterward: both commands now agree exactly on the same
inputs.

## 12p. Information discreteness — continuous momentum (v0.21, ROADMAP Item 23)

Reviewed the Composite Momentum Measure paper (Beckmeyer & Wiedemann 2025, *Journal of Banking & Finance*) and declined it — full reasoning and citations in LITERATURE.md §12, not repeated here. Adopted information discreteness (Da, Gurun & Warachka 2014) instead: momentum delivered as many small same-signed daily returns persists, momentum delivered in a few large jumps fades.

**Construction** (`indicators.py`): `id_pos_frac`/`id_neg_frac` are the fraction of positive/negative close-to-close returns over the exact same 231-day window `mom_12_1` uses (t-252 to t-22, `.shift(21)` applied identically) — zero-return days count in neither fraction, so they need not sum to 1, no special-casing required since `.rolling(...).mean()` on a boolean comparison already computes "count / window size" natively. `info_discreteness = sign(mom_12_1) * (id_neg_frac - id_pos_frac)`.

**No new condition type**, following the same reasoning as delivery screening (§4a): `compare` already handles any registered field, so `continuous_momentum`'s spec is `rs_percentile(mom_12_1) >= 80` (reusing `momentum_12_1_leaders`'s own gate) `AND compare(info_discreteness <= -0.05)` — zero changes to `evaluator.py`/`explain.py`/`backtest.py`. One deliberate scope-down from the original spec: it called for an explainer surfacing the %positive/%negative day breakdown alongside the raw ID value, which would need field-specific special-casing inside the generic `_ex_compare()` — a pattern with no existing precedent in `explain.py` (every other explainer special-cases by *condition type*, never by *which field* a generic condition happens to reference). `id_pos_frac`/`id_neg_frac` are still computed and registered as screenable fields in their own right, so the richer evidence text is a small, isolated follow-up if wanted later, not lost.

**A real bug caught by live verification, not the unit suite**: `panel_store.SCHEMA_VERSION` needed a second bump (2→3, on top of delivery screening's 1→2) for these three new columns — missed on the first pass, caught immediately when `screen --preset continuous_momentum` raised `KeyError: 'info_discreteness'` against the real store (a stale cache built before this change still validated as fresh, since nothing else in the invalidation key changed). Fixed before shipping; the exact failure mode this project's "live-verify, don't just trust the unit suite" discipline exists to catch.

4 new tests: an all-positive-days case (hand-computed exact `info_discreteness == -1.0`), an engineered steady-vs-jump-path contrast (same-signed momentum, dramatically different ID — the mechanism's whole point), an insufficient-history NaN case, and a preset-level test confirming the AND-logic rejects a jump-driven mover that would pass the bare momentum gate alone. Live-verified against the real nifty500 store: 36 matches, a proper subset of the raw 98-match momentum-only gate. 460 tests total, green.

## 13. Roadmap

Completed from the Phase 3 plan: pattern/consolidation conditions with the preset library (item 1), the workflow layer — as-of replay, evidence sparklines, screen log (item 4) — **sector and relative-strength extensions (item 2)**: industry as a filter (`sector`), per-stock RS percentile vs the universe (`rs_percentile`), and equal-weight sector momentum ranking (`sector_rank`, top or bottom N), all built on the cross-sectional pre-pass (§6a) — the full **v0.7 track**: **robustness hardening (item 6, §12a)** and **UI depth (item 5, §12b)** — **evidence-based strategy presets (item 9, §12c)**: `LITERATURE.md`, the `evidence` schema on all 26 presets, and 7 new literature-grounded presets built on new indicators (`mom_12_1`, `roc_126`/`roc_252`, `sma_150`+slopes, `atr_pct_percentile`) — and **portfolio allocation (item 10, §12d)**: fixed-fractional risk sizing, inverse-volatility weights, and an always-shown 1/N baseline (`allocate.py`, `/api/allocate`, an "Allocate" UI panel), turning a result set into integer-share position sizes with documented, explicitly non-optimising methodology; an aggregate-capital-cap bug was caught via live testing before shipping — and **UI professional redesign (item 11, §12e), shipped in part**: monolith split, a documented design-token system, an accessibility floor, toasts, print/report mode, and a committed Playwright visual-regression baseline. **Deferred by explicit decision**: the persistent-sidebar layout restructure (§12e) — judged the highest-risk remaining piece with unclear payoff relative to what already shipped this cycle; revisit as its own scoped effort. **Screen backtester (item 14, §12f) shipped**: `screener/backtest.py`, `POST /api/backtest`, a "🧪 backtest" UI panel, and a `backtest` CLI command turn any DSL spec into an event study (cooldown-deduped events, entry at open[t+1], same-date universe baseline, gross/net costs, date-level block bootstrap, a <30-event suppression floor, an auto-detected sensitivity grid, a survivorship caveat everywhere) — vectorized for cheap conditions, a measured-and-adjusted `stride=20` date grid for the expensive ones. **Deferred, not struck**: the preset evidence loop-closure (item 14's own follow-on — adding each of the 26 presets' own backtest summary to its evidence object). **Universe registry (item 15 Phase A, §12g) complete**: `screener/universes.py` now holds `nifty500`, `nse_full` (2,047 symbols, real yfinance backfill run, ₹2cr liquidity gate), and `nse_etf` (36 curated broad equity-index ETFs, ₹0.1cr gate); per-universe storage, `--universe` on the CLI, a webapp header selector (`GET /api/universes`, `POST /api/universe`), a measured and passing hard memory gate (782 MB, no on-demand/LRU rearchitecture needed), a sector-data-gap warning (a sector-based screen on a universe with no industry data now warns loudly instead of silently returning zero matches), and preset `universes` tags computed from spec content with live-verified dropdown filtering. **Unparked, calendar-gated: (3) NSE bhavcopy migration** (§4a) — the ingestion, delivery %, and corporate-action adjustment pipeline are built and validated against live data; a `verify` cross-source consistency check is live and side-by-side data collection has started (2026-07-05). What's left is calendar-gated, not code-gated: ~2 weeks of side-by-side evidence before cutover can even be considered, then the `delivery` DSL condition/vocabulary/preset (deliberately deferred until after cutover), the config-flag cutover itself, and adding `bhavcopy-update` to the nightly cron. **Deferred indefinitely**: nested boolean logic (until a real query demands it), monthly timeframe (weekly machinery generalises trivially), intraday (out of scope by design). **Cohort tracker (item 16, §12h) complete**: `screener/cohorts.py` — the out-of-sample complement to the item-14 backtester, freezing matches (or a sized allocation) at signal time and tracking them forward at the identical horizons/baseline/entry convention, survivorship-free by construction (stale/delisted symbols carried forward, never dropped); a per-spec scorecard joins OOS cohorts against IS backtests on spec_hash *and* universe; three surfaces (UI, API, CLI); two real logging bugs caught and fixed along the way. Cohorts seeded from all four named presets on both `nifty500` and `nse_full` per the sequencing plan. **Cohort replay & performance engine (item 17, §12i) complete**: `screener/cohort_perf.py` — a cohort can now be created as of any historical date (`as_of`) instead of only "starting now," and every cohort (replay or forward) gets a full performance panel over an arbitrary window (cumulative return, excess vs. baseline/Nifty, vol, max drawdown with dates, hit rates, weighted contributors, an equity curve indexed to 100 at entry) rather than just the fixed 5/20/60-bar milestones; the integrity wall keeps replay cohorts (in-sample by construction) out of the OOS scorecard entirely. A real race condition was caught via live Playwright testing (a slower, now-stale in-flight fetch could silently overwrite a newer one) and fixed. **Market breadth regime fields (item, §12j, ROADMAP §C) complete**: `pct_above_200dma`/`pct_at_20d_high` computed from the universe itself, a new `breadth` condition wired through screening, evidence, and an exact (not stride-approximated) vectorized backtester path — shipped standalone, decoupled from the nse_full-vs-nifty500 preset comparison it was paired with, since that comparison stays blocked on pre-registered hypotheses. **Cohort deletion, two-tier (v0.15.2)**: revises the original plain hard-delete once it was clear that erasing a forward cohort past its entry bar would let a losing OOS record be quietly curated away — replay/pending cohorts still hard-delete, forward cohorts at/past entry are now tombstoned (kept, hidden, counted on the scorecard with a required reason). **v1.0 hardening (Item 18, §12k) — two of three complete**: evidence backup (`backup.py`, rotated local snapshots, a `verify` check, a documented off-machine copy step) and schema versioning (`SCHEMA_VERSION`/`migrate_record()` for cohorts and both logs, migrate-and-persist rather than migrate-on-every-read) both shipped in v0.16.1. The third, docs completeness, turned out narrower than the item's own spec assumed — cohorts/replay/deletion/breadth already had substantial §12h–§12j prose, not "changelog-only" as originally written; what remained was this section, the README/§11 refreshes above, and the LITERATURE.md evidence numbers, which stay correctly deferred until the nifty500-vs-nse_full comparison run actually lands. **Link (2003) practitioner screens (item 19, §12l) complete**: full-book review translated into `stoch_k`/`stoch_d`/`adx_slope` engine fields, three new condition types (`threshold_cross`, `persistence`, `divergence` — the last reusing `sr.find_pivots` and joining the backtester's expensive/stride-grid set), and five practitioner-tagged presets, each explicitly gated on this codebase's own backtest/cohort evidence gauntlet before earning anything more than a "practitioner" label. Divergence — the item's own named risk — shipped intact, not weakened, with zero vectorizer-consistency mismatches against the real 500-symbol store. **Evidence protocol (T1, §12n) SIGNED 2026-07-25**: `EVIDENCE_PROTOCOL.md` locks the retirement rule and gives it real code support (`cohorts.scorecard()`'s `retirement` block, `presets.py`'s archived-status machinery). Signing (not reading first — ROADMAP SEQUENCING's own "sign-then-read" rule) resolved all four open decisions explicitly with Rohit: §2's retirement rule gained an asymmetric skew amendment (a new "watch" state for low-hit-rate-but-profitable presets, instead of retiring them alongside genuinely losing ones); §3's promotion rule and §4's review ritual signed as proposed — still deliberately uncoded (promotion) or lightweight-manual (review, now logged to a new `REVIEW_LOG.md`) rather than built ahead of need. **Pairs discovery engine (item 21, §12o) complete**: `screener/pairs.py`, a deliberately separate sector-restricted statistical-arbitrage screening engine (not a DSL contortion) — same-sector, liquidity-gated, F&O-short-leg-constrained candidate pairs; both distance (GGR 2006) and cointegration (Engle-Granger) ranking computed from one shared formation table; half-life, convergence diagnostic, and a frozen-at-formation live z-score screen that flags unexecutable divergence directions (UNTRADEABLE-THIS-SIDE) rather than dropping them. CLI, webapp, and a pairstrader CSV hand-off (proposed schema, not yet cross-repo-agreed) all shipped; a pairs-specific screen log gives the same replay discipline as the single-symbol log. One real bug — `pairs export` skipping the ranking/filter step entirely — was caught only by live verification against the real store, not the unit suite, and fixed before shipping. **Perf gate missed, not silently claimed**: the locked spec's <60s formation / <2s live-refresh targets measured 110s / 2.3-2.6s against the real store; root cause profiled to `adfuller`'s inherent automatic lag-search cost, not an implementation inefficiency, and a statistically-neutral parallelization fix deferred as its own follow-up rather than rushed or worked around with a statistically riskier shortcut. **That follow-up (v0.20.2) shipped**: a `ProcessPoolExecutor` across the embarrassingly-parallel per-pair loop, correctness-verified by a parallel/serial equivalence test, real and consistent but not conclusively sufficient — 176.87s→116.28s (~1.5×) measured back-to-back on a machine visibly contended by another concurrent process at the time (load average 14-24 on 4 cores), honestly reported rather than either hidden or re-run indefinitely chasing a clean number that wasn't this session's to force.

## 14. Changelog

0.1 — Data layer (Nifty 500, yfinance 5y, Parquet), daily indicator engine, 8-condition DSL with validation and English echo, LLM parser with canonical vocabulary, CLI, 16 synthetic tests.
0.20.2 — Pairs formation parallelization (ROADMAP Item 21 follow-up, §12o): the `ProcessPoolExecutor` fix deferred at v0.20.0 ships. `form_pairs()` extracts `_form_one_pair()`, a pure per-pair function with no shared mutable state, called in a plain loop below `PARALLEL_MIN_CANDIDATES` (200) candidates or dispatched across a process pool above it (`min(os.cpu_count(), 8)` workers by default, `--workers` on the CLI); `executor.map` preserves input order so parallel and serial output are row-for-row identical. A free win rode along: liquidity is now checked once per symbol before the candidate loop instead of once per pair. **Honestly measured, not oversold**: back-to-back on the real store, 176.87s serial → 116.28s parallel (~1.5×, consistent) — but this session's own machine showed load averages of 14-24 (another concurrent process, likely a separate session) while measuring, so the 60s target was not conclusively hit under those conditions; Amdahl's-law expectation on an uncontended 4-core run is up to ~2.5×, untested, not claimed. 2 new tests (`TestParallelFormation` — parallel/serial equivalence, pool untouched below threshold), marked `perf` and excluded from the default run: pool startup measured in the multi-minute range on this machine's own documented iCloud-eviction slowdowns. 439 tests total, 437 in the default run.
0.20.1 — Evidence protocol signed (ROADMAP T1, §12n, EVIDENCE_PROTOCOL.md): the DRAFT shipped in v0.19.0 is now SIGNED, decided *before* the first scorecard read of its lifetime per ROADMAP SEQUENCING's "sign-then-read" instruction — reading first would have converted every [LOCKED] label to fiction. Four explicit decisions put to Rohit, none resolved unilaterally: §1 pre-registration stays a personal discipline; §2's retirement rule gains an asymmetric skew amendment — mean excess < 0 retires outright, but hit rate < 45% alone (mean ≥ 0) now moves to a new "watch" state rather than retiring, since a few big winners carrying many small losers is a payoff-shape mismatch, not a demonstrated failure, and retiring on hit rate alone would selection-bias the surviving preset library away from legitimate low-hit-rate/big-edge filters; §3's promotion rule signed as originally proposed, plus a new open-limitations addition (any future `promotion_verdict()` must attach data-quality/sample-size/regime-coverage caveats, never a bare `promote: true`); §4's weekly review cadence signed as proposed. `cohorts._retirement_verdict()` updated for the asymmetric logic (code impact — the only one of the four decisions requiring a change); CLI and webapp needed zero display changes, both already print the verdict string generically. New `REVIEW_LOG.md` for the weekly ritual, first entry logged same-day. 1 new test (`tests/test_cohorts.py`, a purpose-built skewed-payoff fixture — the existing mixed-universe fixture couldn't produce a mean-positive/hit-rate-low scenario, since its majority group's pull on the baseline made the minority group's excess *smaller* in magnitude, the opposite of what triggering "watch" requires).
0.20.0 — Pairs discovery engine (ROADMAP Item 21, §12o, LITERATURE.md §11): `screener/pairs.py` — a separate sector-restricted statistical-arbitrage screening engine (formation, live z-score screening, evidence, cache), deliberately not folded into the single-symbol DSL. Same-sector candidate pairs, liquidity-gated both legs, a short-leg-in-F&O constraint (new `universe.fetch_fno_eligible()` fetcher against NSE's F&O-eligible-underlyings list); both distance (GGR 2006, SSD) and cointegration (Engle-Granger, ADF p<0.05) ranking computed per pair from one shared formation table, not two separate pipelines; per-pair hedge ratio, OU half-life (5-40 bar tradability band), and a convergence diagnostic (screening-quality only — no P&L, no costs, that's pairstrader's job per the explicit division-of-labour architecture). Live screen flags a mathematically-implied-but-unexecutable direction as UNTRADEABLE-THIS-SIDE rather than dropping it. CLI (`pairs form`/`screen`/`export`), webapp (`/api/pairs`, `/api/pairs/screen`, `/api/pairs/spread`, a pairs UI panel reusing the existing sparkline renderer), and a CSV export for the pairstrader repo (`PAIRSTRADER_CSV_COLUMNS` — this implementation's own proposed schema, not yet agreed cross-repo). A separate `data/pairs_screen_log.jsonl` gives pair screens the same append-only replay discipline as `screen_log.jsonl`. A `require_fno` toggle (`pairs form --no-fno-constraint`) matches the locked spec's "constraint toggleable but ON by default" line. One real bug caught by live verification, not the unit suite: `pairs export` originally skipped `rank_pairs()` and exported signals for every unranked candidate pair (1,100 rows) instead of the vetted subset `pairs screen` uses (20-74 depending on when checked) — fixed by adding a `--method` argument and calling `rank_pairs()` before `screen_pairs()`, matching `screen`'s own path. **Perf gate missed, measured and documented rather than silently claimed**: cold formation 110s vs a <60s target, live refresh 2.3-2.6s vs <2s, both profiled to `adfuller`'s automatic lag search (inherent cost, not an inefficiency) — a statistically-neutral parallelization fix is identified but deliberately deferred as its own follow-up, the same P1/P2 split Item 20 already established. 28 new tests. 436 tests. Live-verified against the real 500-symbol nifty500 store: 7,303 candidate pairs, 1,354 passing the cointegration gate, 74 live signals at the default entry threshold.
0.19.0 — Evidence protocol, T1 (ROADMAP post-1.0 track, §12n) — DRAFT, needs sign-off: `EVIDENCE_PROTOCOL.md` (new) codifies a filter's lifecycle — pre-registration (points at the existing `--hypothesis` flag), a retirement rule **[LOCKED]** decided before results exist (≥6 forward cohorts AND ≥90 days → retire if 20-bar OOS mean excess < 0 OR hit rate < 45%; the 20-bar horizon is this session's own judgment call, flagged for sign-off), a promotion rule **[PROPOSAL, deliberately not coded]**, and a weekly review ritual **[PROPOSAL]**. Code support scoped to the retirement rule only: `cohorts.scorecard()` gained a `retirement` block computed automatically on every call (diagnostic only — nothing archives a preset automatically; a human hand-edits the dict literal per the doc); `presets.py` gained `STATUS_ACTIVE`/`STATUS_ARCHIVED`, `active_presets()` (excludes archived from discovery, `get()` still resolves any id), and import-time validation of a `retirement_record` on any archived preset (same fail-fast posture as `dsl.validate()`). Surfaced in the CLI `scorecard` command and the webapp cohorts→scorecard view. Caught and documented a terminology collision before it caused confusion: "archived" already informally meant a completed (`STATUS_COMPLETED`) cohort elsewhere in the docs — `presets.STATUS_ARCHIVED` is a different, formal status, called out explicitly in the new doc. 13 new tests. 408 tests. Live-verified against the real 500-symbol store.
0.18.0 — Indicator-panel cache, P1 (ROADMAP Item 20, §12m): `screener/panel_store.py` — the `INDICATOR_STORE` cache declared since v0.1 and never implemented, finally built. `indicators.build_panels()` (17.7s measured on 500 symbols) used to be recomputed on every one of 7 CLI call sites and every webapp cold start; now a per-universe long-format parquet snapshot plus a JSON sidecar (schema version + the price store's own mtime, the invalidation key) makes a cache-validity check one `os.stat()` call, and a hit never reads `prices.parquet` at all. Write-through on `backfill`/`update`; every CLI call site and `webapp._load_state()` route through one `load_or_build()`/`_panels()` path; `data_ingest.assert_fresh_panels()` lets the cache-hit path skip the raw-prices staleness check too. Two real bugs caught before shipping, both in tests, not the implementation: a first-draft cache fixture that would have written synthetic data into the real local price store (the exact `PRICE_STORE`-bound-at-import-time gotcha `_force_demo_mode` already exists for), and a pre-existing `TestStaleServerFix` test that — only after P1 gave `_load_state()` a real disk-write side effect for the first time — would have overwritten the real indicator cache with an empty one. 12 new tests (`tests/test_panel_store.py`) plus a P5 performance-regression harness (`tests/perf_bench.py`, `pytest -m perf`, excluded from the default run). 395 tests. Live-verified against the real 500-symbol store: cache hit 10-24× faster than a cold rebuild, zero mismatches across all 500 symbols' cached-vs-freshly-built panels.
0.17.0 — Link (2003) practitioner screens (ROADMAP Item 19, §12l, LITERATURE.md §10): full-book review of Marcel Link's *High Probability Trading* translated into `stoch_k`/`stoch_d` (fixed slow 14-3-3 stochastic) and `adx_slope` engine fields; three new condition types — `threshold_cross` (field crosses a constant level within a window, catching the turn), `persistence` (every bar in a window satisfies a comparison — an oscillator pinned at an extreme reads as trend confirmation, not reversal), `divergence` (two confirmed fractal pivots via the existing `sr.find_pivots`, strict price/oscillator inequalities on both legs, reusing no new pivot machinery) — vectorized cheap for the first two, expensive-set stride-grid for divergence (the same cost profile as `near_support`); five practitioner-tagged presets (`link_high_probability_pullback`, `link_oscillator_timed_entry`, `link_trend_breakout`, `link_persistent_strength`, `link_bullish_divergence`); an explicit skip list (diagonal trendlines, Fibonacci levels, price targets, multi-timeframe — already shipped) recorded with reasons rather than silently dropped; parser vocabulary with a hard refusal rule on bare "divergence" (never guess bullish vs. bearish); 5 new golden fixtures (29 total). 29 new tests. 383 tests. Live-verified against the real 500-symbol store: all five presets ran cleanly, vectorizer-consistency held with zero mismatches on all three new condition types (100/100, 100/100, 60/60), and a real-data backtest of `link_persistent_strength` found 2,902 historical events.
0.16.1 — Evidence backup + schema versioning (ROADMAP Item 18, v1.0 hardening, §12k): `screener/backup.py` — versioned local snapshots of cohort/screen/allocation/backtest logs, watchlist, and saved presets (deliberately excludes regenerable prices/universe data) into `data/backups/<ts>/`, rotated to the 30 most recent; `verify_latest_backup()` checks existence and per-file JSONL parseability, wired into `verify` as a 14th check (WARN if missing, FAIL if corrupted) via a `backup_info` param passed in from `cli.py` rather than computed inside `verify_store()`'s pure-function boundary. `SCHEMA_VERSION`/`migrate_record()` added to `cohorts.py` (mode/as_of) and `webapp.py`'s screen and backtest logs (universe field), replacing scattered inline `.setdefault()` defaulting with one migration function per store, consistently applied at every read site that consumes the field; `cohorts._load_all()` now persists a migrated record back to disk instead of silently re-migrating it in memory on every future read (a real gap caught while writing tests, before shipping). New CLI command `backup`; nightly cron documented as `update && verify && backup` plus a manual off-machine sync step. 21 new tests. 354 tests.
0.16.0 — Market breadth regime fields (ROADMAP §C, §12j, LITERATURE.md §9): `pct_above_200dma`/`pct_at_20d_high` computed from the universe itself (no external data feed) via `cross_section.compute_breadth()` (as-of scalar) and `backtest.compute_breadth_series()` (vectorized, whole-calendar, exact — not stride-approximated, since it's cheap to compute exactly); a new `breadth` DSL condition ("market breadth positive" → pct_above_200dma ≥ 50) wired through screening, evidence, and the backtester at all five `_cross_sectional_context()` call sites. Shipped as a standalone gap-fill, deliberately decoupled from the nse_full-vs-nifty500 preset backtest comparison it was originally paired with — that comparison stays blocked on pre-registered hypotheses (writing the prediction down before running the analysis is the point of pre-registering). 11 new tests, 1 new golden fixture. 334 tests.
0.15.0 — Cohort replay & performance engine (v0.15 item 17, §12i): `screener/cohort_perf.py` — a cohort can be created as of any historical date (`as_of`, resolved leniently to the trading day at-or-before it, validated to leave ≥1 later bar) instead of only "starting now" (replay mode, `mode` derived server-side, never a caller-settable field); every cohort — replay or forward — gets a full performance panel over an arbitrary window (`end_date`, clamped to the latest bar, non-trading days resolved to the prior one): cumulative return gross/net, excess vs. the same-entry-date universe baseline (`backtest.daily_baseline_returns()`, a new day-by-day sibling of item 16's `compute_baseline()`) and vs. Nifty, annualised vol, max drawdown with peak/trough dates (cohort-level and per-symbol), hit rates, weighted contributors, and an equity curve indexed to 100 at entry; Sharpe reported only ≥60 bars. Integrity wall: replay cohorts are in-sample by construction and walled out of the OOS scorecard into their own labelled block (`cohorts._aggregate_scorecard_horizons()`, factored out and reused for both). `POST /api/cohorts` gained `as_of`; new `GET /api/cohorts/{id}/performance?end=...`; CLI `cohort create --as-of`, `cohort perf <id> [--end]`; the UI's track buttons thread the screen's own as-of date through automatically, and the Cohorts detail view gained a REPLAY badge, an equity-curve chart, the metrics panel, a contributors table, and an evaluate-to date control. One real bug caught via live Playwright testing (not unit tests): a slower, now-stale in-flight performance fetch could silently overwrite a newer one — fixed by discarding a response if UI state moved on while it was in flight. Two gaps caught on post-implementation spec re-review before shipping (per-symbol max drawdown/contribution were missing; the survivorship note was defined but never wired to any surface) — both closed, both covered by new tests. 33 new tests (21 core + 8 API + 4 follow-up). 313 tests.
0.15.2 — Two-tier cohort deletion with a survivorship guard: revises 0.15.1's plain hard-delete once it was clear that erasing a forward cohort past its entry bar would let a losing OOS record be quietly curated away — the exact bias this tracker exists to prevent. Replay and pending cohorts still hard-delete (no evidence value at stake); forward cohorts at/past entry now require a `reason` and are tombstoned instead (`status="deleted"`, record kept, hidden from every view, inert on refresh, counted with reasons on the per-spec scorecard via `deleted_forward_summary()`). `DELETE /api/cohorts/{id}?reason=...` (400 if a required reason is missing), CLI `--reason`, UI branches confirm-vs-prompt by the cohort's own mode/status. 4 new tests. 323 tests.
0.15.1 — Cohort deletion (post-ship gap-fill, not in the original locked spec, which never addressed removing a mis-tracked or test cohort): `cohorts.delete_cohort()`, `DELETE /api/cohorts/{id}` (`{"removed": bool}`, the same contract the watchlist/user-preset delete endpoints already use), `cohort delete <id>` on the CLI, and a "delete cohort" button in the UI detail view — the only one of the app's three deletable-entity surfaces that confirms first, since a cohort's tracked history isn't re-creatable the way a saved screen or watchlist tag is. 6 new tests. 319 tests.
0.14.0 — Cohort tracker (v0.14 item 16, §12h): `screener/cohorts.py` — walk-forward out-of-sample tracking, freezing a cohort of matches (or a sized allocation) at signal time and following it forward at the exact same horizons/baseline/entry convention as the item-14 backtester (`backtest.compute_baseline()` shared, not reimplemented); dates frozen not prices (adjustment-invariance verified by a halved-series test); 5/20/60-bar milestones freeze permanently on first reach, a separate live "current" view never does; stale/delisted symbols flagged and carried forward, never dropped — the specific bias a forward tracker exists to avoid; a per-spec scorecard aggregates OOS cohorts against the matching IS backtest (joined on spec_hash *and* universe), suppressing below 20 tracked names. `POST /api/cohorts`, `GET /api/cohorts[?spec_hash]`, `GET /api/cohorts/{id}`, `GET /api/scorecard/{spec_hash}`; a "📈 track these matches"/"📈 track this portfolio" button pair, a Cohorts UI panel (active list, per-symbol detail with click-to-chart entry markers, scorecard view); `cohort create/list/show` and `scorecard` CLI commands. Two real bugs caught and fixed along the way: `tests/test_evaluator.py` had been unconditionally writing every `/api/screen` test call into the real `data/screen_log.jsonl` (no isolation fixture covered most of its ~17 call sites) — closed with one new autouse fixture patching all six of `webapp.py`'s log/store path constants to a per-test tmp path; and the CLI's own `screen` command never logged at all, silently breaking `cohort create --from-last-screen` for CLI-only use — fixed by routing it through the same `webapp._log_run()` the web UI uses. A `data/*/*.jsonl` gitignore gap (per-universe cohort stores were untracked-but-not-ignored) closed alongside. Cohorts seeded from all four named presets on both `nifty500` and `nse_full`. 30 new tests (22 core + 8 API). 283 tests.
0.13.1 — Phase-A follow-ups batch (v0.13 item 15, §12g): third universe registered — `nse_etf`, 36 curated broad domestic equity-index ETFs (NIFTYBEES, BANKBEES, etc.), *not* auto-fetched-and-classified — NSE's `eq_etfseclist.csv` `Underlying` column mixes fund names into what should be index names for a large share of its ~330 rows, checked live before deciding a curated list was the right v1 scope; real backfill run (36 symbols, 35,905 rows, under a minute); ₹0.1cr liquidity gate (ETF unit turnover runs lower than growth-stock turnover). Sector-data-gap warning (`evaluator.sector_data_gap_warning`): a `sector`/`sector_rank` screen against a universe with no industry data (nse_full, nse_etf) now warns loudly in the response/CLI output instead of silently returning zero matches — wired into `/api/screen`, `/api/backtest`, and both CLI commands, live-verified against the real nse_full store. Preset `universes` tags: computed from each preset's own spec at import time (uses `sector`/`sector_rank`? tag `["nifty500"]` only; else every universe) rather than hand-maintained, with the UI preset dropdown filtering itself on every universe switch, live-verified via Playwright. 16 new tests. 252 tests.
0.13.0 — Universe registry, nse_full onboarded (v0.13 item 15 Phase A, §12g): second universe registered — `nse_full`, all 2,047 NSE EQ-series symbols, real yfinance backfill (2,065,698 rows, 2021-07-12 → 2026-07-10, ~15 min live) reusing the existing pipeline rather than a new bulk-historical mechanism; `liquidity_gate_cr` and `config.liquidity_gate_cr(universe_id)` (nse_full ₹2cr vs. nifty500 ₹0.5cr, the latter still honouring its `config_local.toml` override); per-universe symbol-fetch dispatch (`universe.py`'s `_FETCHERS`) for NSE's raw equity-listing format (no sector/industry data, handled via existing NaN-graceful code, not a new field); hard memory gate measured and passed (782 MB peak RSS with both universes' panels resident vs. a 4 GB target — no on-demand/LRU rearchitecture needed); a webapp header universe selector (`GET /api/universes`, `POST /api/universe`, a single process-wide active universe — this is a local single-user tool, not multi-tenant). One bug caught via live testing and fixed before shipping: the backtest survivorship caveat was hardcoded to nifty500's wording regardless of the active universe — `backtest_spec()` gained a `survivorship_note` parameter, threaded from the registry. 11 new tests. 236 tests.
0.12.1 — Universe registry-lite foundation (v0.13 item 15 Phase A, §12g): `screener/universes.py` — a registry holding one universe, `nifty500`, with a deliberately minimal schema (`id`/`name`/`benchmark_ticker`/`survivorship_note` — no liquidity-gate/sector fields yet, nothing to differ against with a single universe); per-universe storage `data/{universe_id}/{prices.parquet,universe.csv,benchmark.parquet}`, migrated from the old flat `data/` layout via an idempotent one-time move (`config._migrate_legacy_nifty500_layout()`), verified against the real dev-machine 500-symbol store; `--universe` threaded through `backfill`/`update`/`verify`/`screen`/`backtest` (argparse `choices` validation); the webapp's state cache changed from a single dict to one keyed by `universe_id`; screen-log entries gained a `universe` field, defaulted to `nifty500` on read for pre-existing entries. Scoped by explicit decision to land the refactor alone with zero behaviour change — `nse_full`/`nse_etf` onboarding, the memory gate, and a webapp universe selector are a deliberate follow-up, not built this pass. 13 new tests. 225 tests.
0.12.0 — Screen backtester (v0.12 item 14, §12f): `screener/backtest.py` — event-study engine for any DSL spec (cooldown-deduped events, entry at open[t+1], same-date universe baseline, gross/net costs at 0.30% round trip, date-level block bootstrap, <30-event suppression, one-at-a-time sensitivity grid, unconditional survivorship caveat); a vectorized signal path for the cheap condition types with an `evaluate_symbol()`-equality acceptance test, and a `stride`-bar date-grid approximation for the expensive ones (near_support/near_resistance/breakout_resistance/bb_squeeze/rs_percentile/sector_rank/atr_pct_percentile) — measured against the real 500-symbol store and shipped at `stride=20` after `stride=5` (the original plan) proved to take 6-15 minutes per condition; `POST /api/backtest`, a "🧪 backtest" UI panel (per-horizon tables, excess-return histogram, event timeline, sensitivity table, survivorship banner, CSV export), and a `backtest` CLI command, all live-verified. Two bugs caught and fixed before shipping: a NaN-in-JSON 500 on the first live API call, and a pre-existing `cross_section.py` cache bug (`id(panels)`-only key vulnerable to GC id-reuse) that this item's own test suite exposed. Item 3 (bhavcopy migration) unparked per this item's spec note, still calendar-gated. 27 new tests. 212 tests.
0.11.0 — UI professional redesign, shipped in part (v0.11 item 11, §12e): monolith split (`web/index.html` → `index.html`+`app.css`+`app.js`, verified pixel-identical); a documented design-token system (spacing/type/radii/state, value-preserving — no forced visual change); an accessibility floor (keyboard-operable match cards/recent-rows/sector chips via a shared `onCardKey()` handler, chart-modal focus management + Escape-to-close + `role="dialog"`, WCAG AA contrast verified across the whole palette with no color changes needed); a reused toast component for previously-silent actions (watchlist, save/rename/delete, CSV export); an `@media print` report mode that redefines the token palette for a light print scheme; and a committed Playwright visual-regression suite (`web/visual/`, 6 baseline screenshots, a new `SCREENER_FORCE_DEMO` env var for deterministic baselines). The persistent-sidebar layout restructure is explicitly deferred, not attempted — judged the highest-risk remaining piece given everything else shipped this cycle. 1 new test. 183 tests.
0.10.0 — Portfolio allocation engine (v0.10 item 10, §12d): `allocate.py` — fixed-fractional risk sizing (Van Tharp/Turtle-style, 2×ATR stops), inverse-volatility weights, and an always-shown 1/N baseline for comparison; per-position, sector, and (fixed after being caught via live testing) aggregate-capital caps; NaN-ATR/insufficient-history names excluded with a stated reason, never sized blind; `POST /api/allocate` logging to a new `data/allocation_log.jsonl` (spec hash + params + table); an "Allocate" UI panel on the results view with a risk-preset selector, method toggle, baseline comparison table, excluded-reasons list, the not-investment-advice disclaimer, and CSV export. 21 new tests. 182 tests.
0.9.0 — Evidence-based strategy presets (v0.9 item 9, §12c): `LITERATURE.md` (8 price/volume anomaly families with citations, India evidence, honest caveats) written before any preset that implements it; `evidence` schema (`basis`/`sources`/`finding`/`caveat`) added to all 26 presets (19 existing annotated retroactively, "practitioner"/"mixed" used honestly rather than inventing citations); new indicators `mom_12_1` (Jegadeesh-Titman skip-month momentum), `roc_126`/`roc_252`, `sma_150`+slopes for every SMA period; new cross-sectional `atr_pct_percentile` condition and `rs_percentile`'s `basis` parameter (`"return"` vs `"mom_12_1"`); 7 new presets (`momentum_12_1_leaders`, `near_52w_high_ghw`, `tsmom_regime`, `ma_timing_highvol`, `volume_momentum`, `lowvol_defensive`, `minervini_stage2`), each run against the live 500-symbol store to confirm sane match counts; web UI's preset panel now shows a basis tag + finding + caveat before running. 4 new golden fixtures (19 → 23). 20 new tests. 157 tests.
0.8.0 — UI depth (v0.7 item 5, §12b), completing the v0.7 track: screen diff (`dsl.spec_hash`, shared canonicalisation with the golden harness — new/dropped-since-last-run with re-explained failing conditions); full candlestick chart modal (`/api/chart`, 250 bars, hand-rolled SVG, drag-to-zoom, zero external libs); watchlist with signal-decay tracking (`/api/watchlist` — re-evaluates the tagged spec against *today's* data, not a static bookmark); saved custom screens (`data/user_presets.json`, validated identically to built-ins, merged into the same preset dropdown); multi-screen dashboard (`/api/screen_batch`, built on a new `_run_screen()` extraction — the morning view); results-table ergonomics (client-side sort, sector filter chips, sticky header). All six driven live against the real server with a temporary Playwright harness. 22 new tests. 137 tests.
0.7.0 — Robustness hardening (v0.7 item 6, §12a): P0 stale-server fix (webapp now detects and reloads a fresh store instead of screening yesterday's data forever); per-match data-quality flags (jump/thin-history/stale), live-verified against a genuine thin-history Nifty 500 name; `config_local.toml` overrides with a logged, footer-shown config hash (SR constants moved into `config.py` so overrides take effect); parser retry-on-malformed-JSON + `parse_failures.jsonl` backlog + optional "assumptions" list; `/api/health`; screen-log rotation at 5k lines; manual golden-harness CI workflow. Demo universe grown to 11 stocks (3 new data-quality exemplars). All new UI surfaces (badge, footer hash, assumptions) driven live via a temporary Playwright harness, not just unit-tested. 23 new tests. 115 tests.
0.6.3 — Test suite made hermetic: `tests/conftest.py` forces `webapp` demo mode for the whole session via an autouse fixture (`mock.patch.object` on `config.PRICE_STORE` + clearing `webapp._state`), regardless of whether the local machine has already run `backfill`. Previously 3 web/evidence tests silently assumed "no price store" (true in CI, not on a dev machine with real data) and failed locally; now the whole suite passes identically everywhere, and — since it no longer loads the real 500-symbol store for these tests — runs in ~12s instead of ~90-150s. 92 tests, all green.
0.6.2 — ROADMAP Item 4 (small backlog) cleared: `gap` DSL condition + parser vocabulary + golden fixture; 2 new presets (`weekly_squeeze`, `gap_up_followthrough` — 19 total); CLI `screen --as-of` flag; `verify` screen-log JSONL integrity check; web UI — CSV export, near-miss hide/show toggle, match-count cap (100) with an explanatory note, and a "recent screens" panel that replays any logged run with one click (cache-invalidates itself after every new run, caught and fixed during live browser testing). All UI changes driven and screenshotted against the live server via a temporary Playwright harness. 8 new tests. 91 tests.
0.6.1 — Data layer v2 groundwork (ROADMAP Item 3, pre-cutover): `bhavcopy.py` — NSE `sec_bhavdata_full` ingestion (OHLCV + delivery %, unadjusted), corporate-actions fetch + regex-based split/bonus adjustment-factor pipeline (dividends excluded by design), side-by-side store (`data/bhavcopy_prices.parquet`, not read by any screen yet); `verify.check_cross_source` folded into `python -m screener.cli verify`; new `bhavcopy-update` CLI command. Validated against live NSE data: one day's bhavcopy matched all 500 yfinance closes to ~1e-6%; cross-source check on the first week of real side-by-side data found only the already-documented dividend-adjustment divergence. 19 new tests. 83 tests.
0.6 — Sector filters & cross-sectional relative strength: `sector`, `rs_percentile`, `sector_rank` conditions; `cross_section.py` pre-pass (RS percentile, equal-weight sector momentum, NaN-safe ranking, look-ahead-safe as-of); 3 new presets (sector-leader pullback, RS-leader near high, lagging-sector bounce); parser vocabulary + 4 new golden fixtures (14 → 18, incl. a sector-refusal case). 64 tests.
0.5 — As-of date picker with as-of-correct metrics and spark windows, evidence sparklines (spec-referenced series + evidence levels on a 60-bar inline chart), append-only screen log (JSONL + /api/log + CLI `log`). 50 tests.
0.4 — Pattern conditions (candle: inside_bar/nr7/engulfing×2/hammer/shooting_star; tight_range, bb_squeeze, flat_base) with exact documented formulas, explainers, parser vocabulary; 14-screen preset library with grouped web-UI dropdown, /api/presets, CLI presets/--preset; 2 new golden fixtures. 47 tests.
0.3.2 — `verify --jumps` diagnostic (lists smell-test bars with split-ratio classification hints) and `refetch SYMBOL` remedy command. 37 tests.
0.3.1 — `verify` command automating the §10 checklist (verify.py, 3 tests), Python≥3.10 guards on entry points, README first-run checklist and troubleshooting. 36 tests.
0.3 — Web UI: FastAPI backend + single-page evidence-trail frontend, explain.py observability layer, near-miss reporting, synthetic demo mode, 33 tests.
0.2 — Swing-pivot S/R (`near_support`, `near_resistance`, `breakout_resistance`), weekly timeframe on 5 condition types, `rel_strength` vs Nifty with benchmark ingestion, golden-query suite (12 fixtures, offline + live harness), 27 tests total, this document.
